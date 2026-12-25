"""Counterexample tests: traffic-light log-only separation.

Desk only.  Run directly: python3 test_traffic_light_log_only.py
Proves:
- log ON + stop OFF never emits a brake cap, even on confirmed red
  with a trustworthy stop line (the exact input that brakes when
  stop is ON), while the shadow records would-have-braked.
- stop ON keeps the original behaviour (red x3 frames -> cap,
  green releases, gas releases).
- both OFF: no cap, no log record.
- log writer throttles (state change + 1 s) and fails silent.
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import tempfile

_spec = importlib.util.spec_from_file_location(
  "falcon_traffic_light", pathlib.Path(__file__).with_name("traffic_light.py"))
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
TrafficLightGate = _mod.TrafficLightGate
TrafficLightLogWriter = _mod.TrafficLightLogWriter

RED = dict(color="red", color_confidence=0.85, stop_line_distance_m=30.0,
           stop_line_confidence=0.85, detection_age_s=0.1, v_ego_ms=10.0)
GREEN = dict(RED, color="green")


def run(gate, det, frames, **kw):
  out = None
  for i in range(frames):
    out = gate.update(now=float(i) * 0.1, timestamp=1000.0 + i * 0.1,
                      **det, **kw)
    yield out


def test_log_only_never_brakes():
  gate = TrafficLightGate()
  outs = list(run(gate, RED, 30, log_enabled=True, stop_enabled=False,
                  gas_pressed=True, long_enabled=False))
  assert all(o["v_cap_ms"] is None for o in outs), outs
  # Shadow did see a would-have-braked event worth logging.
  assert any(o["shadow_v_cap_ms"] is not None for o in outs), outs
  assert outs[-1]["shadow_state"] in ("approaching", "holding"), outs[-1]
  rec = outs[-1]["log_record"]
  assert rec["log_enabled"] is True and rec["stop_enabled"] is False
  assert rec["gas_pressed"] is True and rec["long_enabled"] is False
  assert rec["shadow_v_cap_ms"] is not None


def test_log_only_approach_to_line_never_brakes():
  gate = TrafficLightGate()
  for i, dist in enumerate([60.0, 40.0, 25.0, 15.0, 8.0, 4.0, 2.0, 1.6, 1.5]):
    out = gate.update(now=i * 0.5, timestamp=2000.0 + i * 0.5,
                      log_enabled=True, stop_enabled=False,
                      **dict(RED, stop_line_distance_m=dist))
    assert out["v_cap_ms"] is None, (dist, out)


def test_stop_on_keeps_original_behaviour():
  gate = TrafficLightGate()
  outs = list(run(gate, RED, 2, log_enabled=False, stop_enabled=True))
  assert all(o["v_cap_ms"] is None for o in outs)  # red x2: not confirmed
  out = gate.update(now=1.0, log_enabled=False, stop_enabled=True, **RED)
  assert out["v_cap_ms"] is not None  # red x3: confirmed, cap appears
  assert out["log_record"] is None  # log OFF: nothing recorded
  out = gate.update(now=1.1, log_enabled=False, stop_enabled=True, **GREEN)
  assert out["v_cap_ms"] is None  # green releases
  list(run(gate, RED, 3, log_enabled=False, stop_enabled=True))
  out = gate.update(now=2.0, log_enabled=False, stop_enabled=True,
                    gas_pressed=True, **RED)
  assert out["v_cap_ms"] is None  # driver gas releases


def test_both_off_and_toggle_flip():
  gate = TrafficLightGate()
  outs = list(run(gate, RED, 10, log_enabled=False, stop_enabled=False))
  assert all(o["v_cap_ms"] is None and o["log_record"] is None
             and o["shadow_v_cap_ms"] is None for o in outs)
  # Confirm red in shadow, then flip stop OFF->ON is a new real
  # confirmation; flipping back OFF must drop the cap immediately.
  gate = TrafficLightGate()
  list(run(gate, RED, 5, log_enabled=True, stop_enabled=True))
  out = gate.update(now=5.0, log_enabled=True, stop_enabled=False, **RED)
  assert out["v_cap_ms"] is None, out


def test_both_on_logs_and_brakes():
  gate = TrafficLightGate()
  outs = list(run(gate, RED, 5, log_enabled=True, stop_enabled=True))
  assert outs[-1]["v_cap_ms"] is not None
  assert outs[-1]["log_record"]["stop_enabled"] is True


def test_log_writer_throttle_and_fail_silent():
  with tempfile.TemporaryDirectory() as d:
    path = str(pathlib.Path(d) / "sub" / "traffic.jsonl")
    w = TrafficLightLogWriter(path=path, min_interval_s=1.0)
    rec = {"shadow_state": "idle", "shadow_v_cap_ms": None}
    assert w.write(rec, now=0.0)
    assert not w.write(rec, now=0.5)          # throttled
    assert w.write(dict(rec, shadow_state="approaching"), now=0.6)  # change
    assert w.write(rec, now=2.0)              # interval elapsed
    lines = pathlib.Path(path).read_text().strip().splitlines()
    assert len(lines) == 3 and json.loads(lines[1])["shadow_state"] == "approaching"
    assert not w.write(None, now=3.0)
  bad = TrafficLightLogWriter(path="/proc/definitely/not/writable/x.jsonl")
  assert not bad.write({"shadow_state": "idle"}, now=0.0)  # fail-silent


if __name__ == "__main__":
  test_log_only_never_brakes()
  test_log_only_approach_to_line_never_brakes()
  test_stop_on_keeps_original_behaviour()
  test_both_off_and_toggle_flip()
  test_both_on_logs_and_brakes()
  test_log_writer_throttle_and_fail_silent()
  print("ALL PASS (6/6) DESK only, unverified on device")
