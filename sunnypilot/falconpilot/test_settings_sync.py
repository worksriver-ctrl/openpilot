"""設定同期の反例テスト（机上のみ）。python3 test_settings_sync.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from settings_daemon import apply_with_io, should_apply, validate, _MISSING
from settings_chime import chime_kind, format_request, parse_request, should_chime

def fake_io(initial, fail_keys=()):
  store = dict(initial)
  def read(k):
    return store.get(k, _MISSING)
  def write(k, v):
    if k in fail_keys:
      return False
    store[k] = v
    return store[k] == v
  return store, read, write

def main():
  # 1 走行中ゲート
  assert should_apply(onroad=True) is False
  assert should_apply(onroad=False) is True
  # 2 部分適用ロールバック: 2件目失敗で1件目が旧値に戻る
  store, read, write = fake_io(
    {"curveSpeedOffsetKph": -5, "turnSpeedKph": 20, "speedLimitLink": True},
    fail_keys={"turnSpeedKph"})
  assert apply_with_io({"curveSpeedOffsetKph": -3, "turnSpeedKph": 15,
                        "speedLimitLink": False}, read, write) is None
  assert store == {"curveSpeedOffsetKph": -5, "turnSpeedKph": 20,
                   "speedLimitLink": True}, store
  # 3 正常系＋反転キー
  store, read, write = fake_io({"noVideoUpload": True, "curveSpeedOffsetKph": -5})
  rb = apply_with_io({"noVideoUpload": True, "curveSpeedOffsetKph": -3}, read, write)
  assert rb == {"noVideoUpload": True, "curveSpeedOffsetKph": -3}
  assert store["noVideoUpload"] is False  # OnroadUploads=False
  # 4 旧値が読めないキーは書込み前に中止（部分適用なし）
  store, read, write = fake_io({"curveSpeedOffsetKph": -5})
  assert apply_with_io({"curveSpeedOffsetKph": -3, "turnSpeedKph": 15},
                       read, write) is None
  assert store == {"curveSpeedOffsetKph": -5}
  # 5 異常値は全体不適用
  store, read, write = fake_io({"curveSpeedOffsetKph": -5})
  assert apply_with_io({"curveSpeedOffsetKph": 5}, read, write) is None
  assert store == {"curveSpeedOffsetKph": -5}
  # 6 失敗音の区別（旧形式は成功音として互換）
  assert chime_kind(format_request(7, now=100, kind="fail")) == "fail"
  assert chime_kind(format_request(7, now=100)) == "ok"
  assert chime_kind("7 100") == "ok"
  assert chime_kind("7 100 bogus") is None
  assert parse_request(format_request(7, now=100, kind="fail")) == (7, 100)
  assert should_chime(None, format_request(7, now=100, kind="fail"), now=105)
  assert not should_chime(None, format_request(7, now=100, kind="fail"), now=200)
  # 7 信号ログのみ有効化でブレーキ側は有効にならない（制動漏れなし）
  store, read, write = fake_io(
    {"trafficLightLog": False, "trafficLightStop": False})
  rb = apply_with_io({"trafficLightLog": True}, read, write)
  assert rb == {"trafficLightLog": True}
  assert store == {"trafficLightLog": True, "trafficLightStop": False}, store
  # 8 旧desiredの trafficLightStop:true は強制OFF（ログと独立）
  assert validate({"trafficLightStop": True}) == {"trafficLightStop": False}
  assert validate({"trafficLightLog": True, "trafficLightStop": True}) == {
    "trafficLightLog": True, "trafficLightStop": False}
  store, read, write = fake_io(
    {"trafficLightLog": False, "trafficLightStop": True})
  rb = apply_with_io({"trafficLightLog": True, "trafficLightStop": True},
                     read, write)
  assert rb == {"trafficLightLog": True, "trafficLightStop": False}
  assert store == {"trafficLightLog": True, "trafficLightStop": False}, store
  # 9 信号ログ既定OFF相当: 空・異常値は適用しない
  assert validate({}) is None
  assert validate({"trafficLightLog": 1}) is None
  print("test_settings_sync: 9/9 PASS")

if __name__ == "__main__":
  main()
