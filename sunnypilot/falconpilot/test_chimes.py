"""Counterexample tests: settings chime + lead chime (desk only).

Run directly: python3 test_chimes.py
Proves:
- settings chime fires only for a fresh, new revision; stale/broken/
  duplicate requests never chime (fail-closed).
- lead chime fires once per stopped-lead episode after 0.5 s stable,
  respects the 15 s cooldown, and never fires when disabled, moving,
  out of lane, too far, or with non-finite inputs.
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


sc = _load("settings_chime")
lc = _load("lead_chime")

LEAD = dict(enabled=True, status=True, d_rel_m=20.0, y_rel_m=0.3,
            v_lead_ms=0.0, v_ego_ms=5.0)


def test_settings_chime_fresh_new_revision():
  req = sc.format_request(7, now=1000)
  assert sc.should_chime(None, req, now=1000) is True
  assert sc.should_chime(6, req, now=1005) is True
  assert sc.should_chime(7, req, now=1005) is False  # duplicate


def test_settings_chime_fail_closed():
  req = sc.format_request(7, now=1000)
  assert sc.should_chime(None, req, now=1011) is False  # stale >10s
  assert sc.should_chime(None, req, now=999) is False   # future
  for bad in (None, "", "garbage", "7", "x y", "7.5 1000"):
    assert sc.should_chime(None, bad, now=1000) is False, bad


def test_lead_chime_once_per_episode():
  chime = lc.LeadChime()
  results = [chime.update(t / 10, **LEAD) for t in range(0, 51)]
  assert results.count(True) == 1, results
  assert results.index(True) >= 5  # not before 0.5 s stable


def test_lead_chime_never_when_invalid():
  for override in (dict(enabled=False), dict(status=False),
                   dict(d_rel_m=61.0), dict(d_rel_m=1.0),
                   dict(y_rel_m=2.5), dict(v_lead_ms=6.0),
                   dict(v_ego_ms=30.0), dict(v_ego_ms=-1.0), dict(d_rel_m=float("nan")),
                   dict(v_lead_ms=float("inf"))):
    chime = lc.LeadChime()
    kw = dict(LEAD, **override)
    assert not any(chime.update(t / 10, **kw) for t in range(30)), override


def test_lead_chime_cooldown_and_rearm():
  chime = lc.LeadChime()
  fired = [t for t in range(0, 101)
           if chime.update(t / 10, **LEAD)]
  assert len(fired) == 1  # same episode (0-10 s), no repeat
  # Lead disappears 3 s (rearm), returns at 13 s, inside the 15 s
  # cooldown from the 0.5 s chime: held, then fires late once the
  # cooldown expires while the lead is still present (not silenced).
  for t in range(101, 131):
    chime.update(t / 10, **dict(LEAD, status=False))
  assert not any(chime.update(t / 10, **LEAD) for t in range(131, 155))
  assert any(chime.update(t / 10, **LEAD) for t in range(155, 181))
  # After cooldown and a fresh absence, it can fire again.
  for t in range(181, 211):
    chime.update(t / 10, **dict(LEAD, status=False))
  # 遅延発火（約15.5秒）からのクールダウン明けに再発火する。
  assert any(chime.update(t / 10, **LEAD) for t in range(211, 321))


def test_lead_chime_stopped_ego_signal_wait():
  # 自車停止中（信号待ち）に現れた前車でも1回鳴る。
  chime = lc.LeadChime()
  kw = dict(LEAD, v_ego_ms=0.0)
  results = [chime.update(t / 20, **kw) for t in range(200)]
  assert results.count(True) == 1, results


def test_lead_chime_flicker_tolerated():
  # 0.4秒周期のちらつきでも安定扱いで1回鳴る。
  chime = lc.LeadChime()
  n = 0
  for t in range(200):
    n += chime.update(t / 20, **dict(LEAD, status=(t % 8) < 4))
  assert n == 1, n
  # 長い途切れ（1秒周期）では鳴らない。
  chime = lc.LeadChime()
  n = 0
  for t in range(400):
    n += chime.update(t / 20, **dict(LEAD, status=(t % 20) < 4))
  assert n == 0, n


def test_lead_chime_sparse_samples_no_fire():
  chime = lc.LeadChime()
  assert chime.update(0.0, **LEAD) is False
  assert chime.update(10.0, **LEAD) is False


if __name__ == "__main__":
  tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
  for test in tests:
    test()
    print(f"PASS {test.__name__}")
  print(f"{len(tests)}/{len(tests)} PASS")
