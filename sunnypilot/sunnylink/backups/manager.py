"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""

import base64
import json
import math
import os
import secrets
import socket
import struct
import threading
import time
from enum import Enum
from typing import Any

import requests

from openpilot.common.git import get_branch
from openpilot.common.params import Params, ParamKeyFlag, ParamKeyType
from openpilot.common.realtime import DT_CTRL
from openpilot.common.swaglog import cloudlog
from openpilot.system.version import get_version

from cereal import messaging, custom
from openpilot.sunnypilot.sunnylink.api import SunnylinkApi
from openpilot.sunnypilot.sunnylink.backups.utils import decrypt_compressed_data, encrypt_compressed_data, SnakeCaseEncoder
from openpilot.sunnypilot.sunnylink.utils import get_param_as_byte, save_param_from_base64_encoded_string, sunnylink_ready


class ParkGateDeny(Exception):
  pass


# Retain the exact STEP 2-D predicate. The live reader requires all health fields.
def _field(obj, *names):
  for name in names:
    if isinstance(obj, dict) and name in obj:
      return obj[name]
    if obj is not None and not isinstance(obj, dict) and hasattr(obj, name):
      return getattr(obj, name)
  return None


def _fresh(obj):
  if _field(obj, "valid") is not True:
    return False
  for name in ("alive", "freq_ok", "seen"):
    v = _field(obj, name)
    if v is not None and v is not True:
      return False
  return True


def _eligible(evidence) -> bool:
  """One predicate shared by receipt and apply (11.8.2): gear=park,
  standstill, speed strictly 0, assistance off, fresh, no contradiction.
  Missing/stale/invalid/unknown -> False (fail-closed)."""
  try:
    car, selfdrive = evidence
  except Exception:
    return False
  if car is None or selfdrive is None or not _fresh(car) or not _fresh(selfdrive):
    return False
  gear = _field(car, "gearShifter", "gear")
  gear_name = str(getattr(gear, "name", gear)).split(".")[-1].lower()
  if gear_name != "park":
    return False
  if _field(car, "standstill") is not True:
    return False
  speed = _field(car, "vEgo", "speed")
  if isinstance(speed, bool) or not isinstance(speed, (int, float)):
    return False
  if math.isnan(speed) or math.isinf(speed) or speed != 0:
    return False
  if _field(selfdrive, "enabled", "engaged") is not False:
    return False
  return True


class OperationType(Enum):
  BACKUP = "backup"
  RESTORE = "restore"


# The 1 Hz backup loop is not a receiver clock. One sampler owns SubMaster;
# decisions only read a lock-protected, expiring interval of eligibility.
_FAST = ('carState', 'selfdriveState', 'selfdriveStateSP', 'carControl')
_SLOW = ('deviceState', 'managerState')
_NS = 1_000_000_000
_FAST_LIMIT = round(10 * DT_CTRL * _NS)
_SESSION_LIMIT = _NS  # two nominal device/manager publications
_MAX_SKEW = 30_000_000
_CLICK_TTL = _NS      # confirmation to claim, independent of sample age
_TRIGGERS = ('BackupManager_CreateBackup', 'BackupManager_RestoreVersion')
_BACKUP, _RESTORE = OperationType.BACKUP, OperationType.RESTORE


def _pid(sm, name):
  found = [p.pid for p in sm['managerState'].processes
           if p.name == name and p.running is True and p.shouldBeRunning is True]
  if len(found) != 1 or type(found[0]) is not int or found[0] <= 0:
    raise ParkGateDeny('process_identity')
  return found[0]


def _deadline(sm, name, now, limit):
  if sm.simulation is not False or not all(getattr(sm, k)[name] is True for k in ('seen', 'valid', 'alive', 'freq_ok')):
    raise ParkGateDeny('stream_health')
  rx, stamp = sm.recv_time[name], sm.logMonoTime[name]
  if type(rx) is not float or not math.isfinite(rx) or type(stamp) is not int:
    raise ParkGateDeny('clock_type')
  receipt = round(rx * _NS)
  if not 0 < stamp <= receipt <= now < stamp + limit:
    raise ParkGateDeny('expired')
  return stamp + limit


def _inactive(state):
  return state.enabled is False and state.active is False and str(state.state) == 'disabled'


def _observation(sm, now):
  expiry = min(_deadline(sm, k, now, _SESSION_LIMIT) for k in _SLOW)
  if _pid(sm, 'backup_manager') != os.getpid():
    raise ParkGateDeny('worker_identity')
  ui_pid = _pid(sm, 'ui')
  started = sm['deviceState'].started
  if started is False:
    origin = sm['deviceState'].startedMonoTime
    if type(origin) is not int or origin != 0:
      raise ParkGateDeny('forced_offroad')
    if any(p.name in ('card', 'selfdrived', 'controlsd') and p.running is not False
           for p in sm['managerState'].processes) or any(sm.updated[k] for k in _FAST):
      raise ParkGateDeny('onroad_conflict')
    # Never interpret absence of car messages as evidence of Park.
    return (_BACKUP, ui_pid), expiry
  if started is not True:
    raise ParkGateDeny('started')
  expiry = min(expiry, *(_deadline(sm, k, now, _FAST_LIMIT) for k in _FAST))
  if abs(sm.logMonoTime['carState'] - sm.logMonoTime['selfdriveState']) > _MAX_SKEW:
    raise ParkGateDeny('skew')
  cs, ss, sp, cc = (sm[k] for k in _FAST)
  if not (cs.canValid is True and cs.canTimeout is False and cs.parkingBrake is True
          and str(cs.gearShifter) == 'park' and _inactive(ss)
          and sp._has('mads') is True and _inactive(sp.mads)
          and cc.enabled is False and cc.latActive is False and cc.longActive is False):
    raise ParkGateDeny('vehicle')
  car = dict(gearShifter=str(cs.gearShifter), standstill=cs.standstill, vEgo=cs.vEgo, valid=True)
  if not _eligible((car, dict(enabled=ss.enabled, valid=True))):
    raise ParkGateDeny('park')
  session = sm['deviceState'].startedMonoTime
  if type(session) is not int or not 0 < session <= now:
    raise ParkGateDeny('session')
  return (_RESTORE, ui_pid, session, _pid(sm, 'card'), _pid(sm, 'selfdrived'), _pid(sm, 'controlsd')), expiry


class _Monitor:
  """A new generation follows every observed loss, process change or gap."""

  def __init__(self, ready):
    self.ready = ready
    self.lock = threading.Lock()
    self.deadline = self.last = 0
    self.identity = self.lease = None
    self.stamps = {}
    self.refill = set()

  def _reset(self):
    self.identity = self.lease = None
    self.refill.clear()
    self.deadline = 0

  def snapshot(self):
    with self.lock:
      if not self.last <= time.monotonic_ns() < self.deadline:
        self._reset()
      return self.lease

  def pump(self, sm):
    with self.lock:
      try:
        sm.update(0)
        now = time.monotonic_ns()
        identity, expiry = _observation(sm, now)
        if not self.ready(identity[0]):
          raise ParkGateDeny('not_ready')
        services = _SLOW + (_FAST if identity[0] is _RESTORE else ())
        if identity != self.identity or now >= self.deadline or now < self.last:
          self._reset()
          self.refill.update(services)
          self.barrier = now
        for k in services:
          stamp = sm.logMonoTime[k]
          if sm.updated[k]:
            if stamp <= self.stamps.get(k, 0):
              raise ParkGateDeny('nonmonotonic')
            self.stamps[k] = stamp
            if stamp > self.barrier:
              self.refill.discard(k)
        # Never re-arm using the cached frame that caused a reset.
        if not self.refill and self.lease is None:
          self.lease = (identity[0], identity[1], object())
        self.identity, self.last, self.deadline = identity, now, min(expiry, now + _FAST_LIMIT)
      except Exception:
        self._reset()

  def run(self, stop):
    try:
      sm = messaging.SubMaster(list(_FAST + _SLOW), frequency=1.0 / DT_CTRL)
      while not stop.is_set():
        start = time.monotonic()
        self.pump(sm)
        stop.wait(max(0.0, DT_CTRL - (time.monotonic() - start)))
    finally:
      with self.lock:
        self._reset()


class _Offer:
  """One volatile Linux-local mailbox, exclusively for the current mici UI.
  Closing it before dispatch drops its backlog. No generic command/payload,
  durable trigger, network endpoint or additional Params key is introduced.
  """

  def __init__(self, lease):
    self.lease = lease
    self.ticket = secrets.token_hex(16)
    self.since = time.monotonic_ns()
    self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
      self.sock.setblocking(False)
      self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
      self.sock.bind(b'\0fp17.' + self.ticket.encode('ascii'))
    except BaseException:
      self.sock.close()
      raise

  def receive(self):
    # One complete datagram, a matching UI process and no competing request.
    try:
      data, aux, flags, _ = self.sock.recvmsg(96, socket.CMSG_SPACE(struct.calcsize('3i')))
    except BlockingIOError:
      return None
    try:
      self.sock.recv(1, socket.MSG_PEEK)
      return False
    except BlockingIOError:
      pass
    if flags or len(aux) != 1 or aux[0][:2] != (socket.SOL_SOCKET, socket.SCM_CREDENTIALS):
      return False
    pid, uid, _ = struct.unpack('3i', aux[0][2])
    if pid != self.lease[1] or uid != os.getuid():
      return False
    prefix = f'{self.ticket}:{self.lease[0].value}:'.encode('ascii')
    if not data.startswith(prefix) or not data[len(prefix):].isdigit():
      return False
    issued = int(data[len(prefix):])
    now = time.monotonic_ns()
    return issued + _CLICK_TTL if self.since <= issued <= now < issued + _CLICK_TTL else 0


class BackupManagerSP:
  def __init__(self):
    self.params = Params()
    self.device_id = self.params.get("SunnylinkDongleId")
    self.api = SunnylinkApi(self.device_id)
    self.pm = messaging.PubMaster(["backupManagerSP"])
    self._session = requests.Session()
    self.monitor = _Monitor(self._ready)
    self.offer = self.claim = None
    self.result_id = ''
    self.operation = None
    self.progress = 0.0
    self.last_error = ''
    self.backup_status = self.restore_status = custom.BackupManagerSP.Status.idle
    self._next_status = 0
    self.counts = {}

  def _discard_legacy(self):
    # Old writers can recreate these asynchronously. They are NEVER commands.
    # Read-back is mandatory since the Python wrapper drops remove errors.
    pending = [k for k in _TRIGGERS if self.params.get(k) is not None]
    for k in pending:
      self.params.remove(k)
    if any(self.params.get(k) is not None for k in _TRIGGERS):
      raise ParkGateDeny('legacy_remove_unverified')
    return bool(pending)

  def _ready(self, action) -> bool:
    if not self.device_id or not sunnylink_ready(self.params) or self.params.get('SunnylinkDongleId') != self.device_id:
      return False
    on, off = self.params.get('IsOnroad'), self.params.get('IsOffroad')
    return on is (action is _RESTORE) and off is (action is _BACKUP)

  def _live(self):
    lease = self.monitor.snapshot()
    if lease is None or not self._ready(lease[0]) or self.monitor.snapshot() is not lease:
      return None
    return lease

  def _require(self, op, stage):
    if (self.claim is None or self.claim[0] is not op or self._discard_legacy()
        or self._live() is not self.claim):
      raise ParkGateDeny('park_gate_denied_' + stage)

  def _close_offer(self):
    offer, self.offer = self.offer, None
    if offer is not None:
      offer.sock.close()

  def _report_status(self):
    msg = messaging.new_message('backupManagerSP', valid=True)
    state = msg.backupManagerSP
    state.backupStatus, state.restoreStatus = self.backup_status, self.restore_status
    state.backupProgress = self.progress if self.operation is _BACKUP else 0.
    state.restoreProgress = self.progress if self.operation is _RESTORE else 0.
    state.lastError = self.last_error
    # Existing local status schema. No backup data, raw evidence or parameter values.
    meta = {'fp17.offer': self.offer.ticket if self.offer else '',
            'fp17.action': self.offer.lease[0].value if self.offer else '',
            'fp17.result': self.result_id}
    meta.update({'fp17.' + k: str(v) for k, v in self.counts.items()})
    info = custom.BackupManagerSP.BackupInfo()
    info.backupMetadata = [custom.BackupManagerSP.MetadataEntry(key=k, value=v) for k, v in meta.items()]
    state.currentBackup = info
    self.pm.send('backupManagerSP', msg)
    self._next_status = time.monotonic_ns() + _NS

  def _progress(self, amount):
    self.progress = float(amount)
    self._report_status()

  def _collect_config_data(self) -> dict[str, Any]:
    """Collects configuration data to be backed up."""
    config_data = {}
    params_to_backup = [k.decode('utf-8') for k in self.params.all_keys(ParamKeyFlag.BACKUP)]
    for param in params_to_backup:
      value = get_param_as_byte(param)
      if value is not None:
        config_data[param] = base64.b64encode(value).decode('utf-8')
    return config_data

  def _get_metadata_value(self, metadata_list, key, default_value=None):
    return next((entry.get("value") for entry in metadata_list if entry.get("key") == key), default_value)

  def _get_current_version(self) -> custom.BackupManagerSP.Version:
    """Gets current sunnypilot version information."""
    version_obj = custom.BackupManagerSP.Version()
    version_str = get_version()

    version_parts = version_str.split('-')  # For when version is like "1.2.3-456"
    version_nums = version_parts[0].split('.')

    # Extract build number from hyphen format or as 4th version component
    build = 0
    if len(version_parts) > 1 and version_parts[1].isdigit():
      build = int(version_parts[1])
    elif len(version_nums) > 3 and version_nums[3].isdigit():
      build = int(version_nums[3])

    # Set version components with safer defaults
    version_obj.major = int(version_nums[0]) if len(version_nums) > 0 and version_nums[0].isdigit() else 0
    version_obj.minor = int(version_nums[1]) if len(version_nums) > 1 and version_nums[1].isdigit() else 0
    version_obj.patch = int(version_nums[2]) if len(version_nums) > 2 and version_nums[2].isdigit() else 0
    version_obj.build = build
    version_obj.branch = get_branch()

    return version_obj

  def create_backup(self):
    self._require(_BACKUP, 'collect')
    config = json.dumps(self._collect_config_data())
    self._progress(25)
    info = custom.BackupManagerSP.BackupInfo()
    info.deviceId = self.device_id
    info.config = encrypt_compressed_data(config, use_aes_256=True)
    info.isEncrypted = True
    info.createdAt = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    info.updatedAt = info.createdAt
    info.sunnypilotVersion = self._get_current_version()
    info.backupMetadata = [
      custom.BackupManagerSP.MetadataEntry(key="creator", value="BackupManagerSP"),
      custom.BackupManagerSP.MetadataEntry(key="all_values_encoded", value="True"),
      custom.BackupManagerSP.MetadataEntry(key="AES", value="256")
    ]
    payload = json.loads(json.dumps(info.to_dict(), cls=SnakeCaseEncoder))
    self._progress(75)
    self._require(_BACKUP, 'prepare_upload')
    token = self.api.get_token()
    self._require(_BACKUP, 'upload')
    if not self.api.api_get(f"backup/{self.device_id}", method='PUT', access_token=token,
                            json=payload, session=self._session):
      raise ParkGateDeny('upload_unconfirmed')
    self._require(_BACKUP, 'upload_completion')

  def restore_backup(self):
    self._require(_RESTORE, 'prepare_fetch')
    token = self.api.get_token()
    self._require(_RESTORE, 'pre_fetch')
    response = self.api.api_get(f"backup/{self.device_id}/?api-version=1", access_token=token, session=self._session)
    if not response:
      raise ParkGateDeny('fetch_failed')
    self._progress(25)
    data = response.json()
    aes = self._get_metadata_value(data.get("backup_metadata", []), "AES", "128") == "256"
    raw = decrypt_compressed_data(data["config"], aes)
    config = json.loads(raw, object_pairs_hook=_unique_keys)
    self._progress(75)
    self._require(_RESTORE, 'pre_apply')
    self._apply_config(config)

  def _apply_config(self, config_data):
    self._require(_RESTORE, 'apply')
    if not isinstance(config_data, dict) or not config_data:
      raise ParkGateDeny('empty_restore')
    keys = {name.decode().lower(): name.decode() for name in self.params.all_keys(ParamKeyFlag.BACKUP)}
    plan = []
    self.counts = dict(total=len(config_data), verified=0, unknown=0, skipped=0, remaining=len(config_data))
    for name, encoded in config_data.items():
      key = keys.get(name.lower())
      if key is None:
        self.counts['skipped'] += 1
        self.counts['remaining'] -= 1
        continue
      if not isinstance(encoded, str):
        raise ParkGateDeny('invalid_value')
      expected = _canonical_value(self.params.get_type(key), base64.b64decode(encoded, validate=True))
      plan.append((key, base64.b64encode(expected).decode('ascii'), expected))

    if not plan or self.counts['skipped']:
      raise ParkGateDeny('unsupported_keys')
    for key, encoded, expected in plan:
      # A blocking call already entered cannot be recalled. On error, classify
      # that key as unknown, never count it as verified or retry automatically.
      self._require(_RESTORE, 'write')
      self.counts['remaining'] -= 1
      self.counts['unknown'] += 1
      save_param_from_base64_encoded_string(key, encoded)
      if get_param_as_byte(key) != expected:
        raise ParkGateDeny('readback_mismatch')
      self.counts['unknown'] -= 1
      self.counts['verified'] += 1
    self._require(_RESTORE, 'completion')

  def _set_status(self, status):
    if self.operation is _RESTORE:
      self.restore_status = status
    else:
      self.backup_status = status

  def step(self):
    """One consumer. Sample acquisition runs independently of blocking API/storage calls."""
    try:
      legacy = self._discard_legacy()
      live = self._live()
    except Exception:
      self._close_offer()
      raise
    if self.offer and (legacy or self.offer.lease is not live):
      self._close_offer()
      self._report_status()
      return
    if not legacy and live and not self.offer:
      self.offer = _Offer(live)
      self._report_status()
    if self.offer is None or (deadline := self.offer.receive()) is None:
      if time.monotonic_ns() >= self._next_status:
        self._report_status()
      return

    offer = self.offer
    self._close_offer()  # consume before any fetch, upload or write, even on rejection
    self.operation, self.result_id = offer.lease[0], offer.ticket
    self.progress, self.last_error, self.counts = 0.0, '', {}
    self.restore_status = self.backup_status = custom.BackupManagerSP.Status.idle
    try:
      if not deadline:
        raise ParkGateDeny('expired_or_conflicting_request')
      self.claim = offer.lease
      self._require(self.operation, 'claim')
      if time.monotonic_ns() >= deadline:
        raise ParkGateDeny('expired_claim')
      self._set_status(custom.BackupManagerSP.Status.inProgress)
      self._report_status()
      if self.operation is _RESTORE:
        self.restore_backup()
      else:
        self.create_backup()
      self._set_status(custom.BackupManagerSP.Status.completed)
      self.progress = 100.0
    except Exception as exc:
      self.last_error = str(exc) if isinstance(exc, ParkGateDeny) else 'operation_unconfirmed'
      self._set_status(custom.BackupManagerSP.Status.failed)
      cloudlog.warning(f"BackupManager {self.operation.value}: {self.last_error}, counts={self.counts}")
    finally:
      self.claim = None
      self._report_status()

  def main_thread(self):
    stop = threading.Event()
    worker = threading.Thread(target=self.monitor.run, args=(stop,), daemon=True, name='backup-evidence')
    worker.start()
    try:
      while worker.is_alive():
        start = time.monotonic()
        try:
          self.step()
        except Exception:
          self._close_offer()
          cloudlog.warning('BackupManager not ready, request discarded')
          stop.wait(1.0)
        stop.wait(max(0., 0.05 - (time.monotonic() - start)))
    finally:
      self._close_offer()
      stop.set()
      worker.join(timeout=1)


def _canonical_value(kind, value):
  # Stock serialization is canonical. Never let garbage BOOL data become False.
  if kind == ParamKeyType.BYTES:
    return value
  text = value.decode('utf-8')
  if kind == ParamKeyType.BOOL:
    if text not in ('True', 'False', '1', '0'):
      raise ParkGateDeny('invalid_bool')
    return b'True' if text in ('True', '1') else b'False'
  if kind == ParamKeyType.INT:
    return str(int(text)).encode()
  if kind == ParamKeyType.FLOAT:
    number = float(text)
    if not math.isfinite(number):
      raise ParkGateDeny('invalid_float')
    return str(number).encode()
  if kind == ParamKeyType.JSON:
    parsed = json.loads(text, object_pairs_hook=_unique_keys)
    if not isinstance(parsed, (list, dict)):
      raise ParkGateDeny('invalid_json')
    return json.dumps(parsed, allow_nan=False).encode()
  if kind == ParamKeyType.STRING and text:
    return value
  raise ParkGateDeny('unsupported_type')


def _unique_keys(pairs):
  result, names = {}, set()
  for key, value in pairs:
    if key.lower() in names:
      raise ParkGateDeny('duplicate_key')
    names.add(key.lower())
    result[key] = value
  return result


def main():
  BackupManagerSP().main_thread()


if __name__ == "__main__":
  main()
