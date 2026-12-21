"""Executable offline test suite for FP-ITEM12-LEADALERT-SHADOW Candidate C1.

Covers:
- A3: Fail-closed tests (missing/None/stale-gap/non-monotonic/contradictory/NaN/
      schema/exception -> 0 observations, 0 exceptions).
- A4: Required unit tests explicitly mandated by Assignment §4:
      (1) 1 approach = 1 firing (no re-fire during same approach)
      (2) Re-arm conditions (status=False >= 1.0s OR standstill=True; NOT < 1.0s)
      (3) Transient < 0.4s condition MUST NOT fire
      plus sensitivity variants (dRel<=30m, vEgo>=20km/h) & 78-segment synthetic smoke.
- A5/A8: Static AST audit proving 0 changes/imports to controls, soundd, AudibleAlert,
      alertSound, EVENTS/EVENTS_SP, or Params, and manifest freeze flags.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

CANDIDATE_ROOT = Path(__file__).resolve().parents[4]
if str(CANDIDATE_ROOT) not in sys.path:
    sys.path.insert(0, str(CANDIDATE_ROOT))

import sunnypilot.shadow.stopped_lead_alert as la_pkg
from sunnypilot.shadow.stopped_lead_alert.detector import (
    PRIMARY_CONFIG,
    SENSITIVITY_DREL_30M_CONFIG,
    SENSITIVITY_VEGO_20KPH_CONFIG,
    StoppedLeadShadowDetector,
)
from sunnypilot.shadow.stopped_lead_alert.replay_runner import main as replay_main
from sunnypilot.shadow.stopped_lead_alert.schema import EvidenceSourceError, StoppedLeadEpisode


def _pkt(
    ts_s: float,
    *,
    status: bool = True,
    dRel: float = 25.0,
    vLead: float = 0.1,
    vRel: float = -6.0,
    vEgo: float = 6.1,
    standstill: bool = False,
    prob: float = 0.9,
) -> dict:
    return {
        "timestamp_ns": int(round(ts_s * 1e9)),
        "carState": {
            "valid": True,
            "alive": True,
            "canValid": True,
            "canTimeout": False,
            "vEgo": vEgo,
            "standstill": standstill,
        },
        "radarState": {
            "valid": True,
            "alive": True,
            "leadOne": (
                {"status": False}
                if not status
                else {"status": True, "dRel": dRel, "vLead": vLead, "vRel": vRel, "modelProb": prob}
            ),
        },
    }


class TestA3FailClosed(unittest.TestCase):
    def test_a3_01_missing_none_and_bad_timestamps(self):
        det = StoppedLeadShadowDetector()
        for bad in (None, "x", [], {}, {"timestamp_ns": None}, {"timestamp_ns": True}, {"timestamp_ns": 0}):
            self.assertEqual(det.process_frame(bad), [])
        self.assertEqual(det.flush(), [])
        self.assertEqual(det.counters.exceptions_caught, 0)

    def test_a3_02_non_monotonic_and_stale_reception_gap_fail_closed(self):
        det = StoppedLeadShadowDetector()
        det.process_frame(_pkt(1.0))
        self.assertEqual(det.process_frame(_pkt(0.5)), [])  # backward -> dropped
        # 2.0s reception gap > 1.5s staleness ceiling -> dropped, resets sustain timer
        self.assertEqual(det.process_frame(_pkt(3.0)), [])
        self.assertEqual(det.flush(), [])
        self.assertEqual(det.counters.dropped_stale_or_nonmonotonic, 2)

    def test_a3_03_contradictory_car_and_radar_inputs_emit_zero(self):
        det = StoppedLeadShadowDetector()
        p_nan = _pkt(1.0)
        p_nan["radarState"]["leadOne"]["dRel"] = None
        p_bad_car = _pkt(1.2, vEgo=8.0, standstill=True)
        p_bad_can = _pkt(1.4)
        p_bad_can["carState"]["canValid"] = False
        for p in (p_nan, p_bad_car, p_bad_can):
            self.assertEqual(det.process_frame(p), [])
        self.assertEqual(det.flush(), [])

    def test_a3_04_schema_forbids_sourceless_sound_or_control_records(self):
        with self.assertRaises(EvidenceSourceError):
            StoppedLeadEpisode(
                timestamp_ns=10, start_dRel=20.0, start_vLead=0.0, start_vEgo=5.0, start_vRel=-5.0,
                start_modelProb=0.9, duration_s=1.0, end_reason="ego_stopped", evidence_sources=(),
            )
        with self.assertRaises(EvidenceSourceError):
            StoppedLeadEpisode(
                timestamp_ns=10, start_dRel=20.0, start_vLead=0.0, start_vEgo=5.0, start_vRel=-5.0,
                start_modelProb=0.9, duration_s=1.0, end_reason="ego_stopped",
                evidence_sources=("radarState:leadOne",), audible_alert_emitted=True,
            )
        with self.assertRaises(EvidenceSourceError):
            StoppedLeadEpisode(
                timestamp_ns=10, start_dRel=20.0, start_vLead=0.0, start_vEgo=5.0, start_vRel=-5.0,
                start_modelProb=0.9, duration_s=1.0, end_reason="unknown_reason",
                evidence_sources=("radarState:leadOne",),
            )

    def test_a3_05_internal_exception_caught_fail_closed(self):
        det = StoppedLeadShadowDetector()
        with patch("sunnypilot.shadow.stopped_lead_alert.detector._validate_inputs", side_effect=RuntimeError("boom")):
            self.assertEqual(det.process_frame(_pkt(1.0)), [])
        self.assertEqual(det.counters.exceptions_caught, 1)


class TestA4RequiredUnitTestsAndReplay(unittest.TestCase):
    """Explicitly satisfies A4 mandatory cases: <0.4s transient, 1-approach-1-firing, and re-arm rules."""

    def test_a4_01_transient_below_0p4s_must_not_fire(self):
        """A4 mandatory case: condition lasting < 0.4s MUST NOT fire."""
        det = StoppedLeadShadowDetector(PRIMARY_CONFIG, segment_id="t_short")
        for t in (1.0, 1.1, 1.2, 1.35):  # span = 0.35s < 0.4s
            self.assertEqual(det.process_frame(_pkt(t)), [])
        # Condition clears at 1.40s
        self.assertEqual(det.process_frame(_pkt(1.40, vRel=-0.2)), [])
        self.assertEqual(det.flush(), [])
        self.assertEqual(det.counters.episodes_emitted, 0)
        self.assertTrue(det.armed)

    def test_a4_02_one_approach_one_firing_no_refire_without_rearm(self):
        """A4 mandatory case: 1 approach fires exactly 1 episode even across >2.0s clear without standstill/lead-lost>=1s."""
        det = StoppedLeadShadowDetector(PRIMARY_CONFIG, segment_id="t_once")
        # Approach starts at t=1.0, fires at t=1.4 (>=0.4s)
        for t in (1.0, 1.2, 1.4, 1.6, 1.8):
            det.process_frame(_pkt(t))
        self.assertFalse(det.armed)
        # Condition clears (e.g. driver slows gently so vRel = -0.5) for 2.5s -> episode closes with condition_cleared,
        # BUT leadOne is still present and ego has NOT reached standstill -> MUST stay DISARMED!
        out = []
        for t in (2.0, 3.0, 4.0, 4.5):
            out.extend(det.process_frame(_pkt(t, vRel=-0.5, vEgo=3.5)))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].end_reason, "condition_cleared")
        self.assertFalse(det.armed)

        # Brief lead loss of only 0.5s (< 1.0s) MUST NOT re-arm!
        det.process_frame(_pkt(5.0, status=False))
        det.process_frame(_pkt(5.5, status=False))
        self.assertFalse(det.armed)

        # Condition resumes on same approach -> MUST NOT fire a second episode!
        for t in (5.6, 5.8, 6.0, 6.2):
            det.process_frame(_pkt(t))
        self.assertEqual(det.flush(), [])
        self.assertEqual(det.counters.episodes_emitted, 1)

    def test_a4_03_rearm_on_lead_lost_ge_1s_and_on_standstill(self):
        """A4 mandatory case: re-arms ONLY after status=False >= 1.0s OR standstill=True."""
        det = StoppedLeadShadowDetector(PRIMARY_CONFIG, segment_id="t_rearm")
        # Episode 1 fires and ends when ego stops (standstill=True -> re-arms!)
        for t in (1.0, 1.4, 1.8):
            det.process_frame(_pkt(t))
        ep1 = det.process_frame(_pkt(2.2, vEgo=0.0, standstill=True, vRel=0.0))
        self.assertEqual(len(ep1), 1)
        self.assertEqual(ep1[0].end_reason, "ego_stopped")
        self.assertTrue(ep1[0].ego_stopped_within_15s)
        self.assertTrue(det.armed)
        self.assertEqual(det.counters.rearms_by_standstill, 1)

        # Episode 2 fires, then lead is lost for >= 1.0s -> closes with lead_lost & re-arms!
        for t in (3.0, 3.4, 3.8):
            det.process_frame(_pkt(t))
        det.process_frame(_pkt(4.0, status=False))
        det.process_frame(_pkt(4.5, status=False))
        ep2 = det.process_frame(_pkt(5.0, status=False))
        self.assertEqual(len(ep2), 1)
        self.assertEqual(ep2[0].end_reason, "lead_lost")
        self.assertTrue(det.armed)
        self.assertEqual(det.counters.rearms_by_lead_lost, 1)

        # Episode 3 now allowed to fire cleanly on new approach
        for t in (6.0, 6.4):
            det.process_frame(_pkt(t))
        ep3 = det.flush("segment_end")
        self.assertEqual(len(ep3), 1)
        self.assertEqual(ep3[0].end_reason, "segment_end")
        self.assertEqual(det.counters.episodes_emitted, 3)

    def test_a4_04_sensitivity_variants_and_78_segment_replay_cli_smoke(self):
        """Verify primary vs dRel<=30m vs vEgo>=20km/h sensitivity counts in 78-segment synthetic replay."""
        with tempfile.TemporaryDirectory() as td:
            in_dir = Path(td) / "segs"
            out_dir = Path(td) / "out"
            in_dir.mkdir()
            for i in range(78):
                p = in_dir / f"seg_{i:02d}.jsonl"
                if i == 0:
                    # dRel=40m (>30m), vEgo=4.0m/s (<20km/h) -> primary ONLY
                    p.write_text("\n".join(json.dumps(_pkt(t, dRel=40.0, vEgo=4.0, vRel=-4.0)) for t in (1.0, 1.2, 1.5)) + "\n")
                elif i == 1:
                    # dRel=20m (<=30m), vEgo=7.0m/s (>=20km/h) -> ALL THREE variants
                    p.write_text("\n".join(json.dumps(_pkt(t, dRel=20.0, vEgo=7.0, vRel=-7.0)) for t in (1.0, 1.2, 1.5)) + "\n")
                elif i == 2:
                    p.write_text("{malformed\n")
                else:
                    p.write_text(json.dumps(_pkt(1.0, status=False)) + "\n")
            rc = replay_main(["--input", str(in_dir), "--output-dir", str(out_dir)])
            self.assertEqual(rc, 0)
            s = json.loads((out_dir / "replay_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(s["segments_completed"], 78)
            self.assertEqual(s["segments_crashed"], 0)
            self.assertEqual(s["episodes_primary"], 2)
            self.assertEqual(s["episodes_sensitivity_dRel_le_30m"], 1)
            self.assertEqual(s["episodes_sensitivity_vEgo_ge_20kph"], 1)
            self.assertEqual(s["observations_without_evidence"], 0)
            self.assertFalse(s["audible_alert_emitted"])
            self.assertFalse(s["control_intervention"])


class TestA5ZeroControlAndSoundAudit(unittest.TestCase):
    FORBIDDEN = (
        "selfdrive.controls", "longitudinal_planner", "lateral_planner", "carcontrol",
        "pubmaster", "common.params", "soundd", "audiblealert", "events_sp", "events",
    )

    def test_a5_01_ast_zero_control_sound_events_params_audit(self):
        self.assertTrue(la_pkg.OBSERVATION_ONLY)
        self.assertFalse(la_pkg.CONTROL_INTERVENTION)
        self.assertFalse(la_pkg.AUDIBLE_ALERT_OUTPUT)
        pkg_dir = Path(__file__).resolve().parents[1]
        for py_file in sorted(pkg_dir.glob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        for bad in self.FORBIDDEN:
                            self.assertNotIn(bad, a.name.lower())
                elif isinstance(node, ast.ImportFrom):
                    for bad in self.FORBIDDEN:
                        self.assertNotIn(bad, (node.module or "").lower())
                elif isinstance(node, ast.Attribute):
                    self.assertNotIn(node.attr, ("alertSound", "AudibleAlert", "shouldStop"))

    def test_a5_02_manifest_freeze_flags(self):
        pkg_root = Path(__file__).resolve().parents[5]
        mpath = pkg_root / "manifest.json"
        if not mpath.is_file():
            self.skipTest("manifest.json not yet written")
        m = json.loads(mpath.read_text(encoding="utf-8"))
        self.assertFalse(m["installation_authorized"])
        self.assertFalse(m["deployment_accepted"])
        self.assertEqual(m["control_files_modified"], 0)
        self.assertEqual(m["sound_or_event_files_modified"], 0)
        self.assertEqual(m["param_files_modified"], 0)
        self.assertEqual(m["stock_files_modified"], 0)
        self.assertEqual(m["accuracy_status"], "UNVERIFIED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
