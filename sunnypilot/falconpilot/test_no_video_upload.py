"""Counterexample tests: no video upload while OnroadUploads is off (desk only).

Run directly: python3 test_no_video_upload.py
Counterexample before the fix: neither automatic uploader referenced
OnroadUploads, so parked with a network connection qcamera.ts was queued
after qlog. Proves now:
- parked/off (False), missing (None) and unreadable values skip qcamera.ts
  and every other video file, including crash/boot style names;
- log files (qlog/qlog.zst/rlog) are never skipped, so logs still upload;
- explicit OnroadUploads=True is the only way video may upload;
- both uploaders (comma + sunnylink) wire the guard into the queue listing
  and into upload() itself.
"""
from __future__ import annotations

import importlib.util
import pathlib


def _load(name):
  spec = importlib.util.spec_from_file_location(
    name, pathlib.Path(__file__).with_name(name + ".py"))
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


up = _load("upload_policy")

VIDEO = ["qcamera.ts", "fcamera.hevc", "ecamera.hevc", "dcamera.hevc",
         "clip.mp4", "QCamera.TS", "crash/qcamera.ts"]
LOGS = ["qlog", "qlog.zst", "rlog", "rlog.zst", "bootlog.zst"]


def test_parked_off_skips_qcamera():
  # Parked + network + OnroadUploads=0: qcamera must not be queued.
  assert up.should_skip_upload("qcamera.ts", False) is True


def test_all_video_skipped_when_off_or_unknown():
  for name in VIDEO:
    for value in (False, None, 0, "0", ""):
      assert up.should_skip_upload(name, value) is True, (name, value)


def test_logs_still_upload():
  for name in LOGS:
    for value in (False, None, True):
      assert up.should_skip_upload(name, value) is False, (name, value)


def test_explicit_on_allows_video():
  for name in VIDEO:
    assert up.should_skip_upload(name, True) is False, name
  assert up.video_upload_allowed(True) is True
  assert up.video_upload_allowed(1) is False  # only explicit True


def test_queue_simulation_parked():
  # Segment contents as the uploader sees them, parked on Wi-Fi.
  names = ["qlog", "qcamera.ts", "rlog", "fcamera.hevc"]
  queued = [n for n in names if not up.should_skip_upload(n, False)]
  assert queued == ["qlog", "rlog"], queued


def test_both_uploaders_wired():
  root = pathlib.Path(__file__).resolve().parents[2]
  for rel in ("system/loggerd/uploader.py", "sunnypilot/sunnylink/uploader.py"):
    src = (root / rel).read_text()
    assert "from openpilot.sunnypilot.falconpilot.upload_policy import should_skip_upload" in src, rel
    assert "onroad_uploads = self._onroad_uploads()" in src, rel
    assert "if should_skip_upload(name, onroad_uploads):" in src, rel
    assert "if should_skip_upload(name, self._onroad_uploads()):" in src, rel
    assert 'self.params.get_bool("OnroadUploads")' in src, rel


if __name__ == "__main__":
  tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_")]
  for name, fn in tests:
    fn()
    print(f"PASS {name}")
  print(f"{len(tests)}/{len(tests)} PASS")
