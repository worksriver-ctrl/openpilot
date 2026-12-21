"""Executable offline test suite for FP-ITEM11-BICYCLE-SHADOW Candidate C1.

Covers:
- A3: Fail-closed tests (missing/None/stale/non-monotonic/contradictory/NaN/
      duplicate radarTrackId flagging/forbidden 'bicycle' naming/exception).
- A4: Unit tests (sustained >=0.5s vs <0.5s transient, distance buckets <20m/<10m/<5m,
      A2 raw-vs-sustained sample & episode reconciliation, 78-segment synthetic smoke).
- A5/A8: Static AST zero-control audit & manifest freeze invariants.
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

import sunnypilot.shadow.low_speed_close_lead as p_pkg
from sunnypilot.shadow.low_speed_close_lead.observer import (
    LowSpeedCloseLeadProxyObserver,
    ProxyConfig,
)
from sunnypilot.shadow.low_speed_close_lead.replay_runner import main as replay_main
from sunnypilot.shadow.low_speed_close_lead.schema import (
    EvidenceSourceError,
    ProxyEpisodeObservation,
)


def _pkt(
    ts_ns: int,
    *,
    l1: dict | None = None,
    l2: dict | None = None,
    v_ego: float = 5.0,
    standstill: bool = False,
) -> dict:
    return {
        "timestamp_ns": ts_ns,
        "carState": {
            "valid": True,
            "alive": True,
            "canValid": True,
            "canTimeout": False,
            "vEgo": v_ego,
            "standstill": standstill,
        },
        "radarState": {
            "valid": True,
            "alive": True,
            "leadOne": l1 or {"status": False},
            "leadTwo": l2 or {"status": False},
        },
    }


def _lead(dRel: float = 12.0, vLead: float = 2.5, prob: float = 0.85, track: int | None = 42, status: bool = True) -> dict:
    return {"status": status, "dRel": dRel, "vLead": vLead, "modelProb": prob, "radarTrackId": track}


class TestA3FailClosed(unittest.TestCase):
    def test_a3_01_missing_none_and_bad_timestamps(self):
        obs = LowSpeedCloseLeadProxyObserver()
        for bad in (None, "x", [], {}, {"timestamp_ns": None}, {"timestamp_ns": True}, {"timestamp_ns": 0}):
            self.assertEqual(obs.process_frame(bad), [])
        self.assertEqual(obs.flush(), [])
        self.assertEqual(obs.counters.exceptions_caught, 0)

    def test_a3_02_non_monotonic_timestamp_and_contradictory_lead_fail_closed(self):
        obs = LowSpeedCloseLeadProxyObserver()
        obs.process_frame(_pkt(2_000_000_000, l1=_lead()))
        # Non-monotonic flushes <0.5s episode (0 emitted)
        self.assertEqual(obs.process_frame(_pkt(1_500_000_000, l1=_lead())), [])
        # status=True with None dRel / NaN vLead -> contradictory, 0 emitted
        self.assertEqual(obs.process_frame(_pkt(3_000_000_000, l1={"status": True, "dRel": None, "vLead": 1.0})), [])
        self.assertEqual(obs.process_frame(_pkt(3_200_000_000, l1={"status": True, "dRel": 5.0, "vLead": float("nan")})), [])
        # Contradictory carState standstill=True with vEgo=6.0
        self.assertEqual(obs.process_frame(_pkt(4_000_000_000, l1=_lead(), v_ego=6.0, standstill=True)), [])
        self.assertEqual(obs.flush(), [])

    def test_a3_03_duplicate_radar_track_id_across_slots_explicitly_flagged(self):
        obs = LowSpeedCloseLeadProxyObserver()
        # Same radarTrackId=77 in both leadOne and leadTwo for 0.6s
        obs.process_frame(_pkt(1_000_000_000, l1=_lead(dRel=8.0, track=77), l2=_lead(dRel=8.2, track=77)))
        obs.process_frame(_pkt(1_600_000_000, l1=_lead(dRel=7.8, track=77), l2=_lead(dRel=8.0, track=77)))
        out = obs.flush()
        self.assertEqual(len(out), 2)
        self.assertEqual(obs.counters.duplicate_track_frames, 2)
        for rec in out:
            self.assertTrue(rec.duplicate_track_across_slots)

    def test_a3_04_schema_forbids_bicycle_naming_sourceless_or_control(self):
        with self.assertRaises(EvidenceSourceError):
            ProxyEpisodeObservation(
                timestamp_ns=10, slot="leadOne", dRel=5.0, vLead=2.0, vEgo=4.0, modelProb=0.8,
                radarTrackId=1, evidence_sources=("radarState:leadOne",), applied_thresholds={"a": 1},
                duration_s=0.6, start_vEgo=4.0, min_vLead=2.0, max_vLead=2.0, min_dRel=5.0,
                kind="bicycleDetected",
            )
        with self.assertRaises(EvidenceSourceError):
            ProxyEpisodeObservation(
                timestamp_ns=10, slot="leadOne", dRel=5.0, vLead=2.0, vEgo=4.0, modelProb=0.8,
                radarTrackId=1, evidence_sources=(), applied_thresholds={"a": 1},
                duration_s=0.6, start_vEgo=4.0, min_vLead=2.0, max_vLead=2.0, min_dRel=5.0,
            )
        with self.assertRaises(EvidenceSourceError):
            ProxyEpisodeObservation(
                timestamp_ns=10, slot="leadOne", dRel=5.0, vLead=2.0, vEgo=4.0, modelProb=0.8,
                radarTrackId=1, evidence_sources=("radarState:leadOne",), applied_thresholds={"a": 1},
                duration_s=0.6, start_vEgo=4.0, min_vLead=2.0, max_vLead=2.0, min_dRel=5.0,
                control_intervention=True,
            )

    def test_a3_05_internal_exception_caught_fail_closed(self):
        obs = LowSpeedCloseLeadProxyObserver()
        with patch("sunnypilot.shadow.low_speed_close_lead.observer._validate_lead", side_effect=RuntimeError("boom")):
            self.assertEqual(obs.process_frame(_pkt(1_000_000_000, l1=_lead())), [])
        self.assertEqual(obs.counters.exceptions_caught, 1)


class TestA4UnitAndReplay(unittest.TestCase):
    def test_a4_01_sustained_0p5s_emits_and_transient_below_0p5s_suppressed(self):
        obs = LowSpeedCloseLeadProxyObserver(segment_id="s0")
        # Transient 0.3s episode -> raw_episodes=1, sustained=0
        obs.process_frame(_pkt(1_000_000_000, l1=_lead(dRel=15.0, vLead=2.0)))
        obs.process_frame(_pkt(1_300_000_000, l1=_lead(dRel=14.0, vLead=2.1)))
        self.assertEqual(obs.process_frame(_pkt(1_500_000_000)), [])
        self.assertEqual(obs.counters.raw_episodes_leadOne, 1)
        self.assertEqual(obs.counters.sustained_episodes_leadOne, 0)

        # Sustained 0.6s episode dropping below 5m -> emits with <20m, <10m, <5m all True
        obs.process_frame(_pkt(2_000_000_000, l1=_lead(dRel=9.0, vLead=3.0), v_ego=7.0))
        obs.process_frame(_pkt(2_300_000_000, l1=_lead(dRel=6.0, vLead=2.0), v_ego=6.0))
        obs.process_frame(_pkt(2_600_000_000, l1=_lead(dRel=4.2, vLead=1.5), v_ego=5.0))
        emitted = obs.process_frame(_pkt(2_800_000_000))
        self.assertEqual(len(emitted), 1)
        rec = emitted[0]
        self.assertEqual(rec.kind, "lowSpeedCloseLeadProxy")
        self.assertEqual(rec.slot, "leadOne")
        self.assertTrue(rec.under_20m and rec.under_10m and rec.under_5m)
        self.assertAlmostEqual(rec.start_vEgo, 7.0)
        self.assertAlmostEqual(rec.min_vLead, 1.5)
        self.assertAlmostEqual(rec.max_vLead, 3.0)
        self.assertAlmostEqual(rec.min_dRel, 4.2)
        self.assertEqual(rec.accuracy_status, "UNVERIFIED")
        self.assertFalse(rec.control_intervention)

    def test_a4_02_boundary_thresholds_vlead_4p17_and_drel_20m(self):
        obs = LowSpeedCloseLeadProxyObserver()
        # vLead >= 4.17 or dRel >= 20.0 MUST NOT match
        obs.process_frame(_pkt(1_000_000_000, l1=_lead(dRel=10.0, vLead=4.17)))
        obs.process_frame(_pkt(1_600_000_000, l1=_lead(dRel=20.0, vLead=2.0)))
        self.assertEqual(obs.flush(), [])
        self.assertEqual(obs.counters.raw_matching_samples_leadOne, 0)

    def test_a4_03_synthetic_78_segment_replay_cli_smoke(self):
        with tempfile.TemporaryDirectory() as td:
            in_dir = Path(td) / "segs"
            out_dir = Path(td) / "out"
            in_dir.mkdir()
            for i in range(78):
                p = in_dir / f"seg_{i:02d}.jsonl"
                if i < 5:
                    p.write_text(
                        json.dumps(_pkt(1_000_000_000, l1=_lead(dRel=8.0, vLead=2.0, track=10), l2=_lead(dRel=15.0, vLead=3.0, track=20))) + "\n"
                        + json.dumps(_pkt(1_600_000_000, l1=_lead(dRel=4.5, vLead=1.8, track=10), l2=_lead(dRel=14.0, vLead=3.1, track=20))) + "\n",
                        encoding="utf-8",
                    )
                elif i == 5:
                    p.write_text("{bad_json\n", encoding="utf-8")
                else:
                    p.write_text(json.dumps(_pkt(1_000_000_000, l1=_lead(dRel=35.0, vLead=15.0))) + "\n", encoding="utf-8")
            rc = replay_main(["--input", str(in_dir), "--output-dir", str(out_dir)])
            self.assertEqual(rc, 0)
            s = json.loads((out_dir / "replay_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(s["segments_completed"], 78)
            self.assertEqual(s["segments_crashed"], 0)
            self.assertEqual(s["observations_without_evidence"], 0)
            self.assertEqual(s["observations_claiming_bicycle"], 0)
            self.assertEqual(s["counts_by_slot"]["leadOne"]["total_sustained_ge_0p5s"], 5)
            self.assertEqual(s["counts_by_slot"]["leadOne"]["under_5m"], 5)
            self.assertEqual(s["counts_by_slot"]["leadTwo"]["total_sustained_ge_0p5s"], 5)
            self.assertEqual(s["counts_by_slot"]["leadTwo"]["under_10m"], 0)
            self.assertEqual(s["accuracy_status"], "UNVERIFIED")
            self.assertFalse(s["control_intervention"])


class TestA5ZeroControlAudit(unittest.TestCase):
    FORBIDDEN = ("selfdrive.controls", "longitudinal_planner", "lateral_planner", "carcontrol", "pubmaster", "common.params")

    def test_a5_01_ast_zero_control_audit(self):
        self.assertTrue(p_pkg.OBSERVATION_ONLY)
        self.assertFalse(p_pkg.CONTROL_INTERVENTION)
        self.assertFalse(p_pkg.CLAIMS_BICYCLE_DETECTION)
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
                    self.assertNotEqual(node.attr, "shouldStop")

    def test_a5_02_manifest_freeze_flags(self):
        pkg_root = Path(__file__).resolve().parents[5]
        mpath = pkg_root / "manifest.json"
        if not mpath.is_file():
            self.skipTest("manifest.json not yet written")
        m = json.loads(mpath.read_text(encoding="utf-8"))
        self.assertFalse(m["installation_authorized"])
        self.assertFalse(m["deployment_accepted"])
        self.assertEqual(m["control_files_modified"], 0)
        self.assertEqual(m["stock_files_modified"], 0)
        self.assertEqual(m["accuracy_status"], "UNVERIFIED")
        self.assertFalse(m["claims_bicycle_detection"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
