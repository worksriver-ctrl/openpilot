"""FalconPilot 設定同期デーモン: アプリ設定を本体へ反映し読み戻す。

許可キーだけ・型/範囲検証・異常時は適用しない（fail-closed）。
サーバー desired をポーリングし、Param/フォールバックへ書いて
読み戻した値を readback として返す。秘密鍵はプロセス内のみ。
"""
from __future__ import annotations
import json, time, urllib.error, urllib.request

AUD_SETTINGS = "falcon-pilot-settings"
BASE = "https://us-central1-falcon-pilot-926e7.cloudfunctions.net"
POLL_S = 5.0

# key -> (kind, min, max, param名)  param名 None は FalconApp_<key>
ALLOWED = {
  "curveSpeedOffsetKph": ("int", -10, 0, "FalconCurveSpeedOffsetKph"),
  "residentialSpeedKph": ("int", 20, 40, "FalconResidentialSpeedKph"),
  "speedLimitLink": ("bool", None, None, "FalconSpeedLimitLinkEnabled"),
  "turnSpeedKph": ("int", 5, 20, "FalconTurnSpeedKph"),
  "sccVision": ("bool", None, None, "SmartCruiseControlVision"),
  "sccMap": ("bool", None, None, "SmartCruiseControlMap"),
  "laneKeep": ("bool", None, None, None),
  "laneChangeAssist": ("bool", None, None, None),
  "laneChangeSpeed": ("int", 0, 10, None),
  "laneCenterOffset": ("int", -5, 5, None),
  "steeringWarning": ("bool", None, None, None),
  "experimentalMode": ("bool", None, None, "ExperimentalMode"),
  "trafficLightStop": ("bool", None, None, "FalconTrafficLightStopEnabled"),
  "trafficLightLog": ("bool", None, None, "FalconTrafficLightLogEnabled"),
  "trafficLightSound": ("bool", None, None, None),
  "stopSign": ("bool", None, None, None),
  "narrowRoadWarning": ("bool", None, None, None),
  "hazardDetection": ("bool", None, None, None),
  "hillHold": ("bool", None, None, None),
  "japaneseUi": ("bool", None, None, None),
  "noVideoUpload": ("bool", None, None, "OnroadUploads"),  # 反転: True=上げない
  "logOnlyPhone": ("bool", None, None, None),
  "deviceLink": ("bool", None, None, "FalconPilotPairingEnabled"),
  "tailscale": ("bool", None, None, "FalconTailscaleEnabled"),
  "greenLightNotice": ("bool", None, None, None),
  "leadChime": ("bool", None, None, "FalconLeadChimeEnabled"),
  "lawsonWifi": ("bool", None, None, "FalconLawsonWifiEnabled"),
  "voiceStop": ("bool", None, None, "FalconVoiceStopEnabled"),
  "voiceTurn": ("bool", None, None, "FalconVoiceTurnEnabled"),
  "voiceSpeedUp": ("bool", None, None, "FalconVoiceSpeedUpEnabled"),
  "voiceLaneChange": ("bool", None, None, "FalconVoiceLaneChangeEnabled"),
  "voiceLead": ("bool", None, None, "FalconVoiceLeadEnabled"),
  "voiceResidential": ("bool", None, None, "FalconVoiceResidentialEnabled"),
}
INVERTED = {"noVideoUpload"}

def validate(values):
  if not isinstance(values, dict) or not values:
    return None
  out = {}
  for k, v in values.items():
    spec = ALLOWED.get(k)
    if spec is None:
      continue  # 未知キーは無視（旧版ロールバックで同期全停止しない）
    if spec[0] == "bool":
      if not isinstance(v, bool):
        return None
    elif not isinstance(v, int) or isinstance(v, bool) or v < spec[1] or v > spec[2]:
      return None
    out[k] = v
  # 信号ブレーキは設定同期から有効化できない（ログ専用検証期間）。
  # 旧desiredに trafficLightStop:true が残っていても強制OFFで適用し、
  # 読み戻しもOFFで返す。ログ（trafficLightLog）とは独立。
  if out.get("trafficLightStop") is True:
    out["trafficLightStop"] = False
  return out

def param_name(key):
  return ALLOWED[key][3] or f"FalconApp_{key}"

def language_code_for(japanese_ui):
  """アプリ「日本語表示」→ 本体 LanguageSetting のコード。"""
  return "ja" if japanese_ui else "en"

def japanese_ui_from_code(code):
  """LanguageSetting の保存値 → アプリ表示。ja 以外は英語表示扱い。"""
  if isinstance(code, bytes):
    code = code.decode("utf-8", "ignore")
  return str(code or "").removeprefix("main_") == "ja"

def is_onroad(params):
  """走行中判定。読めない場合は走行中とみなす（fail-closedで保留）。"""
  try:
    return bool(params.get_bool("IsOnroad"))
  except Exception:
    return True

def should_apply(onroad):
  """走行中は適用しない。停車後に次回ポーリングで適用される。"""
  return not onroad

_MISSING = object()

def apply_with_io(values, read, write):
  """read(key)->保存値 or _MISSING、write(key,保存値)->読み戻し一致bool。

  途中で失敗したら書込み済みキーを旧値へロールバックし None を返す。
  部分適用状態を残さない。旧値が無いキーはロールバック不能として
  その旨を記録できないため、書込み前に全旧値を読む（読めなければ中止）。
  """
  values = validate(values)
  if values is None:
    return None
  stored = {k: ((not v) if k in INVERTED else v) for k, v in values.items()}
  old = {}
  for key in stored:
    try:
      old[key] = read(key)
    except Exception:
      return None
    # 未設定キーは初回書込みを許可（ロールバック対象外）
  written = []
  for key, v in stored.items():
    try:
      ok = bool(write(key, v))
    except Exception:
      ok = False
    if not ok:
      for done in reversed(written):
        if old[done] is _MISSING:
          continue
        try:
          write(done, old[done])
        except Exception:
          pass
      return None
    written.append(key)
  return dict(values)

def apply_settings(params, values):
  """書いて読み戻す。失敗時はロールバックして None。"""
  from openpilot.sunnypilot.falconpilot.falconpilot_pairing.state import (
    get_bool, get_int, _read_fallback, _write_fallback)
  def read(key):
    if key == "japaneseUi":
      # LanguageSetting（文字列）へ配線。未設定は英語表示として扱い、
      # 旧値不明で全体を中止しない（既定 ja のParamだが保存値優先）。
      try:
        return japanese_ui_from_code(params.get("LanguageSetting"))
      except Exception:
        return False
    name = param_name(key)
    if ALLOWED[key][0] == "bool":
      v = get_bool(params, name, default=None)
      return _MISSING if v is None else v
    v = get_int(params, name, default=None)
    return _MISSING if v is None else v
  def write(key, stored):
    if key == "japaneseUi":
      # フォールバック書込みでは言語は変わらないため、成功扱いにしない。
      # 読み戻し一致まで確認して初めて成功。反映はUI再起動後。
      code = language_code_for(stored)
      try:
        params.put("LanguageSetting", code, block=True)
        return japanese_ui_from_code(params.get("LanguageSetting")) is stored
      except Exception:
        return False
    name = param_name(key)
    ok = False
    try:
      if isinstance(stored, bool):
        params.put_bool(name, stored, block=True)
        ok = get_bool(params, name, default=not stored) is stored
      else:
        params.put(name, str(stored), block=True)
        ok = get_int(params, name, default=stored + 999) == stored
    except Exception:
      ok = False
    text = ("1" if stored else "0") if isinstance(stored, bool) else str(stored)
    # Param成功時もフォールバックを最新値へ揃える。params再生成/リセット後に
    # 古いフォールバック値や既定値へ無言で戻らないようにするため。
    fallback_ok = _write_fallback(params, name, text) and _read_fallback(params, name) == text
    return ok or fallback_ok
  return apply_with_io(values, read, write)

class _NoRedirect(urllib.request.HTTPRedirectHandler):
  def redirect_request(self, *a):
    return None

def _post(path, body, token):
  req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
    headers={"Content-Type": "application/json",
             "Authorization": f"Bearer {token}"}, method="POST")
  opener = urllib.request.build_opener(_NoRedirect)
  try:
    with opener.open(req, timeout=10) as r:
      return r.status, json.loads(r.read(65536) or b"{}")
  except urllib.error.HTTPError as e:
    return e.code, {}

def main():
  from openpilot.common.params import Params
  from openpilot.common.api.base import BaseApi
  from openpilot.sunnypilot.falconpilot.falconpilot_pairing.wiring import make_signer
  params = Params()
  last_revision = -1
  last_failed_revision = None
  while True:
    try:
      device_id = params.get("SunnylinkDongleId")
      alg, private_pem, _ = BaseApi.get_key_pair()
      signer = make_signer(alg, private_pem)
      if not device_id or signer is None:
        time.sleep(POLL_S); continue
      now = int(time.time())
      claims = {"iss": f"falconpilot-device:{device_id}", "sub": device_id,
                "aud": AUD_SETTINGS, "iat": now, "exp": now + 120}
      status, data = _post("/deviceSettingsPoll", {"deviceId": device_id}, signer(claims))
      if status == 200 and data.get("ok") is True:
        revision = data.get("revision")
        desired = data.get("desired") or {}
        if isinstance(revision, int) and revision != last_revision and desired:
          if not should_apply(is_onroad(params)):
            # 走行中は保留。停車後のポーリングで適用される。
            # 保留は revision ごとに1回だけ低い音で知らせる。
            if last_failed_revision != revision and last_revision != -1:
              from openpilot.sunnypilot.falconpilot.settings_chime import request_chime
              request_chime(params, revision, kind="fail")
              last_failed_revision = revision
            time.sleep(POLL_S); continue
          readback = apply_settings(params, desired)
          if readback is None and last_failed_revision != revision and last_revision != -1:
            # 適用失敗は revision ごとに1回だけ低い音で知らせる（再試行は継続）
            from openpilot.sunnypilot.falconpilot.settings_chime import request_chime
            request_chime(params, revision, kind="fail")
            last_failed_revision = revision
          if readback is not None and readback == validate(desired):
            now = int(time.time())
            claims = {**claims, "iat": now, "exp": now + 120}
            s2, _ = _post("/deviceSettingsReadback",
              {"deviceId": device_id, "revision": revision, "readback": readback},
              signer(claims))
            if s2 == 200:
              if last_revision != -1:
                # アプリで変更され本体へ反映できた合図に音を鳴らす。
                # 起動直後の初回同期では鳴らさない。
                from openpilot.sunnypilot.falconpilot.settings_chime import request_chime
                request_chime(params, revision)
              last_revision = revision
    except Exception:
      pass  # 異常時は止める（適用しない・再試行のみ）
    time.sleep(POLL_S)

if __name__ == "__main__":
  main()
