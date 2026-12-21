"""Item 17, Linux, Python 3.11+. Run from a disposable 802cfde + STEP 4-S tree.
No stock hardware modules imported. Real pinned SubMaster, FrequencyTracker,
MovingAverage, manager implementation, mici handlers and local datagram protocol.
Set FP17_NATIVE_LOCAL=1 to require Linux kernel datagrams instead of the mock.
The clock, publisher input, Params storage, rendering and Sunnylink are fakes.
"""
from __future__ import annotations

import ast
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import struct
import sys
import threading
import time
import types
import unittest
from types import SimpleNamespace as O
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[4]
MANAGER = ROOT / 'sunnypilot/sunnylink/backups/manager.py'
UI = ROOT / 'selfdrive/ui/sunnypilot/mici/layouts/sunnylink.py'
PROC = ROOT / 'system/manager/process_config.py'
NS = 10**9
RESTORE, CREATE = 'BackupManager_RestoreVersion', 'BackupManager_CreateBackup'
PIN = {'common/utils.py': '024ec4d612373e93e9c58c7ca3784f8053c9922ebdfaf296f4febef6a463f365',
       'sunnypilot/sunnylink/utils.py': '843eb4d96c96f68b681ec7826b55fdb4a36e25a53ea9126f27905e0ef9453cda',
       'cereal/services.py': '83d3217e7f52a748846e4c17f4f2b6d81d14725151a196acdf6281273420dd39',
       'cereal/messaging/__init__.py': 'd7da3f183590d6f17bfcbdc9c70260dc34eb0c86fc18827eb76d66fd6602e2e5',
       'sunnypilot/sunnylink/athena/sunnylinkd.py': '73ed94741950bc3276d81be4c54d32a2f9c960d32ed4dfa3b60f9bf43e0ec1b5'}


def pinned(path):
  raw = (ROOT / path).read_bytes()
  if hashlib.sha256(raw).hexdigest() != PIN[path]:
    raise RuntimeError(f'Wrong pinned fixture: {path}')
  return raw


def select(source, names, env):
  body = [n for n in ast.parse(source).body if getattr(n, 'name', None) in names]
  if {n.name for n in body} != set(names):
    raise RuntimeError('Missing fixture')
  exec(compile(ast.Module(body=body, type_ignores=[]), '<fixture>', 'exec'), env)


class Clock:
  now = 60 * NS

  def monotonic_ns(self):
    return self.now

  def monotonic(self):
    return self.now / NS

  strftime, gmtime = staticmethod(time.strftime), staticmethod(time.gmtime)


class Bus:
  def __init__(self, clock):
    self.frames = {}
    self.status = []
    def blank(service):
      return O(as_reader=lambda: O(**{service: O()}))

    env = dict(time=clock, os=O(getenv=lambda name, default: default),
               Poller=lambda: self, sub_sock=lambda name, **kw: name,
               new_message=blank, recv_one_or_none=self.frames.pop)
    exec(compile(pinned('cereal/services.py'), 'services.py', 'exec'), env)
    select(pinned('common/utils.py'), ['MovingAverage'], env)
    select(pinned('cereal/messaging/__init__.py'), ['FrequencyTracker', 'SubMaster'], env)
    self.receiver = env['SubMaster']

  def poll(self, timeout):
    if timeout != 0:
      raise ValueError('unbounded poll')
    return list(self.frames)

  def send(self, name, msg):
    self.status.append(copy.deepcopy(msg.backupManagerSP))


class Params:
  def __init__(self):
    self.store = {'SunnylinkEnabled': True, 'SunnylinkDongleId': 'offline',
                  'IsOnroad': True, 'IsOffroad': False}
    self.stuck = set()
    self.trace = []

  def get(self, name):
    return self.store.get(name)

  def get_bool(self, name):
    return self.get(name) is True

  def remove(self, name):
    self.trace.append(name)
    if name not in self.stuck:
      self.store.pop(name, None)

  def get_type(self, key):
    return "BOOL"

  def all_keys(self, flag):
    return [b'ShowTurnSignals', b'Mads', b'ExperimentalMode']


class Info(O):
  def to_dict(self):
    return {}


class Button:
  def set_enabled(self, b):
    self.enabled = b

  def set_value(self, v):
    self.value = v


class LocalDatagrams:
  """Explicit kernel substitute for hosts without local sockets. No network."""
  def __init__(self):
    self.sockets = {}
    self.pid = os.getpid()

  def __getattr__(self, name):
    return getattr(socket, name)

  def socket(self, family, kind):
    if family != socket.AF_UNIX or kind != socket.SOCK_DGRAM:
      raise AssertionError('Unexpected socket')
    owner = self

    class Endpoint:
      address = None
      blocking = True
      credentials = False

      def __init__(self):
        self.queue = []

      def setblocking(self, value):
        self.blocking = value

      def setsockopt(self, level, option, value):
        self.credentials = (level, option, value) == (socket.SOL_SOCKET, socket.SO_PASSCRED, 1)

      def bind(self, addr):
        if not addr.startswith(b'\0') or addr in owner.sockets:
          raise OSError('bind')
        owner.sockets[addr] = self
        self.address = addr

      def sendto(self, data, addr):
        if self.blocking or addr not in owner.sockets:
          raise OSError('no listener')
        owner.sockets[addr].queue.append(data)
        return len(data)

      def recvmsg(self, n, control_size):
        if self.blocking or not self.credentials:
          raise AssertionError('Socket setup')
        if not self.queue:
          raise BlockingIOError()
        data = self.queue.pop(0)
        cred = struct.pack('3i', owner.pid, os.getuid(), os.getgid())
        aux = [(socket.SOL_SOCKET, socket.SCM_CREDENTIALS, cred)]
        return data[:n], aux, socket.MSG_TRUNC if len(data)>n else 0, None

      def recv(self, n, flags):
        if not self.queue:
          raise BlockingIOError()
        return self.queue[0][:n]

      def close(self):
        if self.address is not None:
          owner.sockets.pop(self.address, None)

      def __enter__(self):
        return self

      def __exit__(self, *args):
        self.close()

    return Endpoint()


NATIVE = os.environ.get('FP17_NATIVE_LOCAL') == '1'


class Fixture:
  def __init__(self):
    self.clock, self.params = Clock(), Params()
    self.bus = Bus(self.clock)
    self.dialogs, self.calls, self.writes = [], [], []
    self.storage = {}
    self.no_store = False
    self.fail_write = False
    self.config = {name: base64.b64encode(value).decode() for name, value in
                   [('ShowTurnSignals', b'True'), ('Mads', b'False'), ('ExperimentalMode', b'False')]}
    self.during_fetch = self.during_write = self.during_token = lambda: None
    self.status = O(idle=0, inProgress=1, completed=2, failed=3)
    msg = O(PubMaster=lambda _: self.bus, SubMaster=self.bus.receiver,
            new_message=lambda *args, **kw: O(backupManagerSP=O(currentBackup=O())))
    self.custom = O(BackupManagerSP=O(Status=self.status, BackupInfo=Info, Version=O, MetadataEntry=O))
    mods = {}

    def mod(name, **attrs):
      for i in range(len(name.split('.'))):
        key = '.'.join(name.split('.')[:i+1])
        mods.setdefault(key, types.ModuleType(key))
      vars(mods[name]).update(attrs)

    mod('requests', Session=object)
    mod('openpilot.common.params', Params=lambda: self.params, ParamKeyFlag=O(BACKUP=1), ParamKeyType=O(BOOL='BOOL', BYTES='BYTES', INT='INT', FLOAT='FLOAT', JSON='JSON', STRING='STRING'))
    mod('openpilot.common.realtime', DT_CTRL=0.01)
    mod('openpilot.common.git', get_branch=lambda: 'release-mici')
    mod('openpilot.common.swaglog', cloudlog=O(warning=lambda *a: None))
    mod('openpilot.system.version', get_version=lambda: '1.0.0')
    mod('cereal', messaging=msg, custom=self.custom)
    mod('openpilot.sunnypilot.sunnylink.api', SunnylinkApi=lambda _: self)
    mod('openpilot.sunnypilot.sunnylink.backups.utils',
        decrypt_compressed_data=lambda data, aes: data,
        encrypt_compressed_data=lambda data, **kw: 'fixture', SnakeCaseEncoder=json.JSONEncoder)
    helpers = {'UNREGISTERED_SUNNYLINK_DONGLE_ID': 'UnregisteredDevice'}
    select(pinned('sunnypilot/sunnylink/utils.py'), ['sunnylink_ready', 'get_sunnylink_status'], helpers)
    mod('openpilot.sunnypilot.sunnylink.utils', sunnylink_ready=helpers['sunnylink_ready'],
        save_param_from_base64_encoded_string=self.write, get_param_as_byte=self.storage.get)
    self.m = types.ModuleType('fp17')
    with patch.dict(sys.modules, mods):
      exec(compile(MANAGER.read_bytes(), str(MANAGER), 'exec'), vars(self.m))
    self.m.time = self.clock
    self.m.socket = socket if NATIVE else LocalDatagrams()
    self.manager = self.m.BackupManagerSP()
    self.sm = self.bus.receiver(list(self.m._FAST + self.m._SLOW), frequency=100.)
    self.index = 0
    self.gear, self.speed, self.brake = 'park', 0.0, True
    self.started, self.moving, self.active = True, False, False
    self.paused = self.lat = self.timeout = False
    self.ui_pid = os.getpid()
    self.session = NS
    self.controls_pid = os.getpid()
    self.ui_state = O(sm=self.sm, params=self.params, is_onroad=lambda: self.started)
    self.build_ui()

  def build_ui(self):
    app = O(texture=lambda *a: None, push_widget=self.dialogs.append)
    env = dict(gui_app=app, ui_state=self.ui_state, time=self.clock, socket=self.m.socket, re=re, NavScroller=object,
               BigDialog=O, BigConfirmationDialog=lambda *a, **kw: O(**kw), custom=self.custom, tr=str)
    select(UI.read_bytes(), ['_backup_metadata', 'SunnylinkLayoutMici'], env)
    cls = env['SunnylinkLayoutMici']
    self.ui = object.__new__(cls)
    self.ui._pending = None
    self.ui._backup_btn, self.ui._restore_btn = Button(), Button()

  def get_token(self):
    self.during_token()
    return None

  def api_get(self, endpoint, **kw):
    method = kw.get('method', 'GET')
    self.calls.append(method)
    if method == 'GET':
      self.during_fetch()
    return O(json=lambda: dict(config=json.dumps(self.config), backup_metadata=[]))

  def write(self, key, encoded):
    self.writes.append(key)
    if self.fail_write:
      raise OSError('uncertain')
    if not self.no_store:
      self.storage[key] = base64.b64decode(encoded)
    self.during_write()

  def cycle(self, count=1, *, skip=(), bad=(), skew=0, mutate=None):
    for _ in range(count):
      self.clock.now += 10_000_000
      park = O(gearShifter=self.gear, standstill=not self.moving, vEgo=self.speed,
               parkingBrake=self.brake, canValid=True, canTimeout=self.timeout)
      ss = O(enabled=self.active, active=self.active, state='enabled' if self.active else 'disabled')
      sp = O(_has=lambda k: k == 'mads', mads=O(enabled=False, active=False, state='paused' if self.paused else 'disabled'))
      cc = O(enabled=False, latActive=self.lat, longActive=False)
      frames = {}
      if self.started:
        frames.update(carState=park, selfdriveState=ss, selfdriveStateSP=sp, carControl=cc)
      if self.index % 50 == 0:
        procs = [O(name=k, running=self.started or k in ('ui','backup_manager'), shouldBeRunning=True, pid=self.ui_pid if k=='ui' else self.controls_pid if k=='controlsd' else os.getpid())
                 for k in ['ui', 'card', 'selfdrived', 'controlsd', 'backup_manager']]
        frames.update(deviceState=O(started=self.started, startedMonoTime=self.session if self.started else 0), managerState=O(processes=procs))
      for name, body in frames.items():
        if name in skip:
          continue
        stamp = self.clock.now - 500_000 - (skew if name == 'selfdriveState' else 0)
        self.bus.frames[name] = O(which=lambda k=name: k, valid=name not in bad, logMonoTime=stamp, **{name:body})
      if mutate:
        mutate(self.bus.frames)
      self.manager.monitor.pump(self.sm)
      self.index += 1

  def offroad(self):
    self.started = False
    self.params.store.update(IsOnroad=False, IsOffroad=True)

  def step(self):
    before = len(self.bus.status)
    self.manager.step()
    if len(self.bus.status) > before:
      self.sm.data['backupManagerSP'] = self.bus.status[-1]
      self.sm.logMonoTime['backupManagerSP'] = self.clock.now
      for table in [self.sm.valid, self.sm.alive, self.sm.seen]:
        table['backupManagerSP'] = True

  def offer(self):
    self.cycle(120)
    self.step()
    if self.manager.offer is None:
      raise AssertionError('No eligible offer')
    return self.manager.offer.ticket

  def send(self, ticket, restore=True, issued=None, override=None):
    op = 'restore' if restore else 'backup'
    ts = self.clock.now if issued is None else issued
    data = override if override is not None else f'{ticket}:{op}:{ts}'.encode()
    with self.m.socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
      sock.setblocking(False)
      sock.sendto(data, b'\0fp17.' + ticket.encode())

  def confirm(self, restore=True):
    self.ui._handle_backup_restore_btn(restore)
    self.dialogs[-1].confirm_callback()
    if self.ui._pending is None:
      raise AssertionError('Confirmation not sent')

  def close(self):
    self.manager._close_offer()


class Contract(unittest.TestCase):
  def setUp(self):
    self.f = Fixture()
    self.addCleanup(self.f.close)

  def empty(self):
    self.assertEqual((self.f.calls, self.f.writes), ([], []))

  # Updated FP-TASK-40 outcomes, plus stricter write-boundary semantics.
  def test_01_H2_drive_denied(self):
    f = self.f
    f.gear = 'drive'
    f.cycle(80)
    f.step()
    self.assertIsNone(f.manager.offer)
    self.empty()

  def test_02_H6_startup_pending_discard_both(self):
    f = self.f
    f.params.store.update({CREATE: True, RESTORE: '3'})
    f.manager = f.m.BackupManagerSP()
    f.step()
    self.assertIsNone(f.params.get(RESTORE))
    self.assertIsNone(f.params.get(CREATE))
    f.offer()
    self.empty()

  def test_03_H7_eligible_mici_restore(self):
    f = self.f
    f.offer()
    f.confirm()
    f.step()
    self.assertEqual(f.calls, ['GET'])
    self.assertEqual(f.writes, ['ShowTurnSignals', 'Mads', 'ExperimentalMode'])
    self.assertEqual(f.manager.counts, dict(total=3, verified=3, unknown=0, skipped=0, remaining=0))
    f.ui.handle_backup_restore_progress()
    self.assertEqual(f.dialogs[-1].title, 'settings restored')

  def test_04_invalid_or_missing_inputs(self):
    f = self.f
    f.cycle(110)
    for name in f.m._FAST:
      f.cycle(bad=[name])
      self.assertIsNone(f.manager.monitor.snapshot())
      f.cycle(60)
      self.assertIsNotNone(f.manager.monitor.snapshot())
    for key, val in [('speed', True), ('speed', float('nan')), ('speed', float('inf')), ('speed', .00001),
                     ('moving', True), ('active', True), ('paused', True), ('lat', True), ('brake', False),
                     ('timeout', True), ('gear', 'unknown'), ('gear', 'neutral'), ('gear', 'reverse')]:
      old = getattr(f, key)
      setattr(f, key, val)
      f.cycle()
      self.assertIsNone(f.manager.monitor.snapshot(), key)
      setattr(f, key, old)
    f.cycle(mutate=lambda frames: delattr(frames['carState'].carState, 'vEgo'))
    self.assertIsNone(f.manager.monitor.snapshot())

  def test_05_receiver_exception_revokes(self):
    f = self.f
    f.offer()
    with patch.object(f.sm, 'update', side_effect=RuntimeError('down')):
      f.manager.monitor.pump(f.sm)
    self.assertIsNone(f.manager.monitor.snapshot())
    self.empty()

  def test_06_H3_download_loss_then_park(self):
    f = self.f
    f.offer()
    f.confirm()
    def lost():
      f.gear = 'drive'
      f.cycle()
      f.gear = 'park'
      f.cycle()
    f.during_fetch = lost
    f.step()
    self.assertEqual(f.calls, ['GET'])
    self.assertEqual(f.writes, [])
    self.assertEqual(f.manager.last_error, 'park_gate_denied_pre_apply')

  def test_07_H2_park_drive_park_no_resurrection(self):
    f = self.f
    t = f.offer()
    f.send(t)
    f.gear = 'drive'
    f.cycle()
    f.gear = 'park'
    f.cycle(60)
    f.step()
    f.step()
    self.assertNotEqual(f.manager.offer.ticket, t)
    with self.assertRaises(OSError):
      f.send(t)
    self.empty()

  def test_08_fresh_manual_retry(self):
    self.test_07_H2_park_drive_park_no_resurrection()
    self.f.confirm()
    self.f.step()
    self.assertEqual(self.f.calls, ['GET'])

  def test_09_direct_apply_always_requires_claim(self):
    f = self.f
    f.offer()
    with self.assertRaises(f.m.ParkGateDeny):
      f.manager._apply_config(f.config)
    self.empty()

  def test_10_H4_flip_during_first_write_is_partial(self):
    f = self.f
    f.offer()
    f.confirm()
    def flip():
      f.gear = 'drive'
      f.cycle()
    f.during_write = flip
    f.step()
    self.assertEqual(f.writes, ['ShowTurnSignals'])
    self.assertEqual(f.manager.restore_status, f.status.failed)
    self.assertEqual(f.manager.counts, dict(total=3, verified=1, unknown=0, skipped=0, remaining=2))
    f.ui.handle_backup_restore_progress()
    self.assertEqual(f.dialogs[-1].title, 'result unconfirmed')

  def test_11_frozen_predicate_parity(self):
    ref = pinned('sunnypilot/sunnylink/athena/sunnylinkd.py')
    names = {'_field','_fresh','_eligible'}
    def signatures(source):
      return {node.name: ast.dump(node) for node in ast.parse(source).body if getattr(node,'name',None) in names}
    self.assertEqual(set(signatures(ref)), names)
    self.assertEqual(signatures(MANAGER.read_bytes()), signatures(ref))


  def test_H1_real_tracker_cold_warm_and_expiry(self):
    f = self.f
    for i in range(101):
      f.cycle()
      if i == 0:
        self.assertFalse(any(f.sm.freq_ok.values()))
      if i < 100:
        self.assertIsNone(f.manager.monitor.snapshot())
      f.step()
    self.assertTrue(f.sm.all_checks())
    self.assertIsNotNone(f.manager.offer)
    f.clock.now += 100_000_000
    self.assertIsNone(f.manager.monitor.snapshot())
    f.step()
    self.assertIsNone(f.manager.offer)
    self.empty()

  def test_H1_stalled_source_even_when_cache_alive(self):
    f = self.f
    t = f.offer()
    f.send(t)
    f.cycle(11, skip=['selfdriveState'])
    f.cycle(100)
    f.step()
    self.empty()

  def test_H1_gap_and_repeated_stamp(self):
    f = self.f
    t = f.offer()
    f.send(t)
    prev = f.sm.logMonoTime['carState']
    f.cycle(mutate=lambda frames: setattr(frames['carState'], 'logMonoTime', prev))
    f.cycle(skip=list(f.m._FAST))
    self.assertIsNone(f.manager.monitor.snapshot())
    f.step()
    self.empty()

  def test_H1_false_valid_and_simulation(self):
    f = self.f
    f.offer()
    f.sm.simulation = True
    f.cycle()
    self.assertIsNone(f.manager.monitor.snapshot())
    self.empty()

  def test_H1_future_stamp(self):
    f = self.f
    f.offer()
    f.cycle(mutate=lambda frames: setattr(frames['carState'], 'logMonoTime', f.clock.now + 1))
    self.assertIsNone(f.manager.monitor.snapshot())

  def test_H1_skew_boundary(self):
    f = self.f
    f.cycle(120, skew=30_000_000)
    self.assertIsNotNone(f.manager.monitor.snapshot())
    f.cycle(skew=30_000_001)
    self.assertIsNone(f.manager.monitor.snapshot())

  def test_H1_gap_and_new_sample_same_tick(self):
    f = self.f
    t = f.offer()
    f.send(t)
    f.clock.now += 101_000_000
    f.cycle()
    f.step()
    self.empty()

  def test_H2_legacy_writes_after_rejection_never_dispatch(self):
    f = self.f
    f.offroad()
    f.offer()
    for key, value in [(RESTORE,'latest'), (CREATE,True), (RESTORE,'3'), (RESTORE,'bad@expired'), (CREATE,True)]:
      f.params.store[key] = value
      f.step()
      self.assertNotIn(key, f.params.store)
      f.step()
    self.empty()

  def test_H3_claim_revoked_before_fetch(self):
    f = self.f
    f.offer()
    f.confirm()
    def change():
      f.active = True
      f.cycle()
    f.during_token = change
    f.step()
    self.empty()

  def test_H3_link_drop_during_fetch(self):
    f = self.f
    f.offer()
    f.confirm()
    def change():
      f.params.store['SunnylinkEnabled'] = False
      f.cycle()
      f.params.store['SunnylinkEnabled'] = True
      f.cycle(120)
    f.during_fetch = change
    f.step()
    self.assertEqual(f.calls, ['GET'])
    self.assertEqual(f.writes, [])
    self.assertEqual(f.manager.restore_status, f.status.failed)

  def test_H3_session_or_process_restart_while_parked(self):
    for field in ['session','controls_pid','ui_pid']:
      with self.subTest(field=field):
        f = Fixture()
        self.addCleanup(f.close)
        f.offer()
        f.confirm()
        def change():
          setattr(f, field, getattr(f, field) + 1)
          f.cycle(120)
        f.during_fetch = change
        f.step()
        self.assertEqual(f.calls, ['GET'])
        self.assertEqual(f.writes, [])

  def test_H3_threaded_download_interruption(self):
    f = self.f
    f.offer()
    f.confirm()
    start, done = threading.Event(), threading.Event()
    def download():
      start.set()
      if not done.wait(3):
        raise RuntimeError('test barrier')
    def pump():
      if start.wait(3):
        f.moving = True
        f.cycle()
        done.set()
    f.during_fetch = download
    t = threading.Thread(target=pump)
    t.start()
    f.step()
    t.join(4)
    self.assertTrue(done.is_set())
    self.assertEqual(f.calls, ['GET'])
    self.assertEqual(f.writes, [])

  def test_H4_silent_write_failure_no_retry(self):
    f = self.f
    f.offer()
    f.confirm()
    f.no_store = True
    f.step()
    f.step()
    self.assertEqual(f.writes, ['ShowTurnSignals'])
    self.assertEqual(f.manager.counts['unknown'], 1)
    self.assertEqual(f.manager.counts['verified'], 0)
    self.assertEqual(f.manager.restore_status, f.status.failed)

  def test_H4_write_exception_unknown(self):
    f = self.f
    f.offer()
    f.confirm()
    f.fail_write = True
    f.step()
    self.assertEqual(f.manager.counts['unknown'], 1)
    self.assertEqual(f.manager.counts['remaining'], 2)
    self.assertEqual(f.manager.restore_status, f.status.failed)

  def test_H4_prevalidate_malformed_second_bool(self):
    f = self.f
    f.config['Mads'] = base64.b64encode(b'maybe').decode()
    f.offer()
    f.confirm()
    f.step()
    self.assertEqual(f.writes, [])
    self.assertEqual(f.manager.restore_status, f.status.failed)

  def test_H4_bool_legacy_valid_1(self):
    f = self.f
    f.config['ShowTurnSignals'] = 'MQ=='
    f.offer()
    f.confirm()
    f.step()
    self.assertEqual(f.storage.get('ShowTurnSignals'), b'True')
    self.assertEqual(f.manager.restore_status, f.status.completed)

  def test_H4_duplicate_case_or_unknown_keys(self):
    for key in ['MADS', 'NotBackup']:
      with self.subTest(key=key):
        f = Fixture()
        self.addCleanup(f.close)
        f.config[key] = 'MA=='
        f.offer()
        f.confirm()
        f.step()
        self.assertEqual(f.manager.restore_status, f.status.failed)
        self.assertEqual(f.writes, [])

  def test_H5_offroad_manual_backup(self):
    f = self.f
    f.offroad()
    f.offer()
    f.confirm(False)
    f.step()
    self.assertEqual((f.calls, f.writes), (['PUT'], []))
    self.assertEqual(f.manager.backup_status, f.status.completed)
    f.ui.handle_backup_restore_progress()
    self.assertEqual(f.dialogs[-1].title, 'settings backed up')

  def test_H5_no_backup_upload_onroad_even_parked(self):
    f = self.f
    t = f.offer()
    self.assertIsNone(f.ui._action_offer(False))
    f.send(t, False)
    f.step()
    self.empty()

  def test_H5_offroad_to_onroad_before_put(self):
    f = self.f
    f.offroad()
    f.offer()
    f.confirm(False)
    def flip():
      f.started = True
      f.params.store.update(IsOffroad=False, IsOnroad=True)
      f.cycle(60)
    f.during_token = flip
    f.step()
    self.empty()
    self.assertEqual(f.manager.backup_status, f.status.failed)

  def test_H5_passive_receiver_no_requests(self):
    f = self.f
    for _ in range(60):
      f.cycle(10)
      f.step()
    self.empty()

  def test_H5_offroad_has_no_restore(self):
    f = self.f
    f.offroad()
    t = f.offer()
    self.assertIsNone(f.ui._action_offer(True))
    f.send(t)
    f.step()
    self.empty()

  def test_H6_old_ticket_after_restart_rejected(self):
    f = self.f
    old = f.offer()
    f.send(old)
    f.close()
    f.manager = f.m.BackupManagerSP()
    new = f.offer()
    self.assertNotEqual(old, new)
    f.send(new, override=f'{old}:restore:{f.clock.now}'.encode())
    f.step()
    self.empty()

  def test_H6_crash_after_claim_no_restart_resume(self):
    f = self.f
    old = f.offer()
    f.send(old)
    def crash():
      raise SystemExit()
    f.during_token = crash
    with self.assertRaises(SystemExit):
      f.step()
    f.manager = f.m.BackupManagerSP()
    new = f.offer()
    self.assertNotEqual(old, new)
    self.empty()

  def test_H7_slide_rechecks_current_state(self):
    f = self.f
    f.offer()
    f.ui._handle_backup_restore_btn(True)
    f.gear = 'drive'
    f.cycle()
    f.dialogs[-1].confirm_callback()
    self.assertIsNone(f.ui._pending)
    self.assertEqual(f.dialogs[-1].title, 'result unconfirmed')
    f.step()
    self.empty()

  def test_H7_stale_confirmation_after_transition(self):
    f = self.f
    f.offer()
    f.ui._handle_backup_restore_btn(True)
    f.gear = 'drive'
    f.cycle()
    f.step()
    f.gear = 'park'
    f.cycle(120)
    f.step()
    f.dialogs[-1].confirm_callback()
    self.assertIsNone(f.ui._pending)
    self.empty()

  def test_H7_stale_ui_completion_does_not_report_success(self):
    f = self.f
    f.offer()
    f.confirm()
    f.step()
    f.clock.now += 31*NS
    f.sm.logMonoTime['backupManagerSP'] = f.clock.now
    f.ui.handle_backup_restore_progress()
    self.assertEqual(f.dialogs[-1].title, 'result unconfirmed')

  def test_H7_manager_pid_mismatch(self):
    f = self.f
    f.ui_pid += 1
    t = f.offer()
    f.send(t)
    f.step()
    self.empty()

  def test_task58_conflicting_requests_discard_both(self):
    f = self.f
    t = f.offer()
    f.send(t)
    f.send(t, False)
    f.step()
    f.step()
    self.empty()

  def test_task58_legacy_conflicts_discard_both(self):
    f = self.f
    t = f.offer()
    f.send(t)
    f.params.store.update({CREATE:True, RESTORE:'latest'})
    f.step()
    f.step()
    self.empty()
    self.assertIsNone(f.params.get(CREATE))
    self.assertIsNone(f.params.get(RESTORE))

  def test_task58_unconfirmed_remove(self):
    f = self.f
    t = f.offer()
    f.send(t)
    f.params.store[CREATE] = True
    f.params.stuck.add(CREATE)
    with self.assertRaises(f.m.ParkGateDeny):
      f.step()
    self.empty()

  def test_task58_replayed_old_ticket_after_success(self):
    f = self.f
    t = f.offer()
    f.send(t)
    f.step()
    f.step()
    f.send(f.manager.offer.ticket, override=f'{t}:restore:{f.clock.now}'.encode())
    f.step()
    self.assertEqual(f.calls, ['GET'])
    self.assertEqual(len(f.writes), 3)

  def test_task58_ttl_exact_boundary(self):
    f = self.f
    t = f.offer()
    f.send(t)
    f.cycle(100)
    f.step()
    self.empty()

  def test_task58_malformed_and_future_packet(self):
    f = self.f
    for case in [b'', b'x'*200, b'bad', None]:
      t = f.offer()
      f.send(t, issued=f.clock.now+1, override=case)
      f.step()
      self.empty()

  def test_task58_busy_closed_to_second_request(self):
    f = self.f
    t = f.offer()
    f.send(t)
    closed = []
    def second():
      try:
        f.send(t)
      except OSError:
        closed.append(True)
      f.params.store[CREATE] = True
    f.during_fetch = second
    f.step()
    f.step()
    self.assertEqual(closed, [True])
    self.assertEqual((f.calls, f.writes), (['GET'], []))

  def test_schedule_only_sunnylink_ready(self):
    procs = ast.parse(PROC.read_bytes())
    chosen = {}
    for n in ast.walk(procs):
      if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id=='PythonProcess'
          and isinstance(n.args[0], ast.Constant)):
        chosen[n.args[0].value] = ast.unparse(n.args[2])
    self.assertEqual(chosen['backup_manager'], 'sunnylink_ready_shim')
    self.assertEqual(chosen['card'], 'only_onroad')
    self.assertEqual(chosen['selfdrived'], 'only_onroad')

  def test_write_timing_probe(self):
    f = self.f
    original, calls = f.manager._require, []
    def mark(op, stage):
      original(op, stage)
      if stage == 'write':
        calls.append(time.perf_counter_ns())
    f.manager._require = mark
    original_write, elapsed = f.m.save_param_from_base64_encoded_string, []
    def measure(key, value):
      elapsed.append(time.perf_counter_ns() - calls[-1])
      original_write(key, value)
    f.m.save_param_from_base64_encoded_string = measure
    f.offer()
    f.confirm()
    f.step()
    self.assertEqual(len(elapsed), 3)
    self.assertTrue(all(dt >= 0 for dt in elapsed))
    print('Decision return to mock write entry, ns:', elapsed, 'nonzero risk, no device bound')



  def test_receiver_run_uses_pinned_tracker_and_resets(self):
    f = self.f
    real = f.m.messaging.SubMaster
    seen = []
    def construct(services, frequency):
      sm = real(services, frequency=frequency)
      self.assertEqual(sm.update_freq, 100)
      seen.append(sm)
      return sm

    event = threading.Event()
    polls = []
    def advance(delay):
      polls.append(delay)
      if len(polls) == 3:
        event.set()
    with patch.object(f.m.messaging, 'SubMaster', construct), patch.object(event, 'wait', advance):
      f.manager.monitor.run(event)
    self.assertEqual(len(seen), 1)
    self.assertEqual(seen[0].frame, 2)
    self.assertTrue(all(0 <= dt <= .01 for dt in polls))
    self.assertIsNone(f.manager.monitor.snapshot())

  def test_main_thread_lifecycle(self):
    f = self.f
    f.params.store.update({CREATE: True, RESTORE: 'latest'})
    started = threading.Event()
    def halt():
      started.wait(2)
      f.manager._discard_legacy()
      raise KeyboardInterrupt()
    run = f.manager.monitor.pump
    def signal(sm):
      run(sm)
      started.set()
    with patch.object(f.manager.monitor, 'pump', signal), patch.object(f.manager, 'step', halt):
      with self.assertRaises(KeyboardInterrupt):
        f.manager.main_thread()
    self.assertTrue(started.is_set())
    self.assertIsNone(f.manager.monitor.snapshot())
    self.assertIsNone(f.manager.offer)
    self.empty()

  def test_session_refill_needs_new_frames(self):
    f = self.f
    f.offer()
    f.controls_pid += 1
    f.cycle(30)
    f.cycle(skip=f.m._FAST)  # first slow update bearing the new identity
    self.assertIsNone(f.manager.monitor.snapshot())
    f.cycle(70, skip=f.m._FAST)
    self.assertIsNone(f.manager.monitor.snapshot())
    f.step()
    self.empty()

  def test_legacy_remove_cannot_revive_after_error(self):
    f = self.f
    t = f.offer()
    f.send(t)
    f.params.store[RESTORE] = '3'
    f.params.stuck.add(RESTORE)
    with self.assertRaises(f.m.ParkGateDeny):
      f.step()
    f.params.stuck.clear()
    f.params.store.pop(RESTORE)
    f.step()
    self.empty()

  def test_claim_timeout_during_param_read(self):
    f = self.f
    t = f.offer()
    f.send(t)
    f.cycle(99)
    original = f.manager._require
    def slow(op, stage):
      original(op, stage)
      if stage == 'claim':
        f.cycle()
    f.manager._require = slow
    f.step()
    self.empty()

  def test_offroad_with_live_control_process_denies(self):
    f = self.f
    f.offroad()
    def conflict(frames):
      if 'managerState' in frames:
        processes = frames['managerState'].managerState.processes
        next(p for p in processes if p.name == 'controlsd').running = True
    f.cycle(120, mutate=conflict)
    self.assertIsNone(f.manager.monitor.snapshot())
    self.empty()

  def test_H5_forced_offroad_during_ignition(self):
    f = self.f
    f.offroad()
    for i in range(125):
      def ignition(frames):
        if 'deviceState' in frames:
          frames['deviceState'].deviceState.startedMonoTime = NS
      f.cycle(mutate=ignition)
    self.assertIsNone(f.manager.monitor.snapshot())

  def test_H5_simultaneous_started_and_offroad(self):
    f = self.f
    f.params.store['IsOffroad'] = True
    f.cycle(120)
    f.step()
    self.assertIsNone(f.manager.offer)
    self.empty()

  def test_H4_lost_after_last_write_no_full_success(self):
    f = self.f
    f.offer()
    f.confirm()
    def on_last():
      if len(f.writes) == 3:
        f.cycle(bad=('carControl',))
    f.during_write = on_last
    f.step()
    self.assertEqual(len(f.writes), 3)
    self.assertEqual(f.manager.restore_status, f.status.failed)
    self.assertEqual(f.manager.counts['verified'], 3)

  def test_no_misleading_success_for_prior_result(self):
    f = self.f
    f.offer()
    f.confirm()
    f.step()
    f.ui.handle_backup_restore_progress()
    f.cycle()
    f.step()
    f.confirm()
    f.ui.handle_backup_restore_progress()
    self.assertIsNotNone(f.ui._pending)
    self.assertEqual(f.calls, ['GET'])

  def test_bad_metadata_denies(self):
    f = self.f
    f.offer()
    f.sm['backupManagerSP'].currentBackup.backupMetadata = []
    self.assertIsNone(f.ui._action_offer(True))
    self.empty()

  def test_H4_no_duplicate_case_keys_or_bad_shape(self):
    f = self.f
    with self.assertRaises(f.m.ParkGateDeny):
      json.loads('{"Mads":"a","Mads":"b"}', object_pairs_hook=f.m._unique_keys)
    for kind, data in [('INT',b'no'), ('FLOAT',b'nan'), ('BOOL',b''), ('JSON',b'false'), ('TIME',b'x')]:
      with self.assertRaises((ValueError, f.m.ParkGateDeny)):
        f.m._canonical_value(kind, data)

  def test_H2_prerequisite_lost_at_claim(self):
    f = self.f
    t = f.offer()
    f.send(t)
    f.params.store['SunnylinkEnabled'] = False
    f.step()
    f.params.store['SunnylinkEnabled'] = True
    f.step()
    self.empty()

  def test_H4_oversized_request_to_old_offer(self):
    f = self.f
    t = f.offer()
    f.send(t, override=b'0'*257)
    f.step()
    f.step()
    with self.assertRaises(OSError):
      f.send(t)
    self.empty()

  def test_H3_publisher_never_warms_offroad_as_park(self):
    f = self.f
    f.cycle(120, skip=f.m._FAST)
    f.step()
    self.assertIsNone(f.manager.offer)
    self.empty()

  def test_H5_no_onroad_create_after_turning_offroad(self):
    f = self.f
    t = f.offer()
    f.send(t, False)
    f.offroad()
    f.cycle(120)
    f.step()
    f.step()
    self.empty()

  def test_loss_no_auto_repeat_after_worker_completion(self):
    f = self.f
    t = f.offer()
    f.send(t)
    f.step()
    for _ in range(6):
      f.cycle(50)
      f.step()
    self.assertEqual(f.calls, ['GET'])
    self.assertEqual(len(f.writes), 3)



if __name__ == '__main__':
  print('Transport:', 'native Linux AF_UNIX' if NATIVE else 'simulated Linux datagrams')
  unittest.main(verbosity=2)
