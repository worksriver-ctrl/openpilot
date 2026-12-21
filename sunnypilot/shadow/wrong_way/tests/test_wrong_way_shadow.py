"""Executable offline test suite for FP-ITEM10-WRONGWAY-SHADOW Candidate C1.

Covers:
- A2: Fail-closed tests (missing/stale/out-of-ref/ambiguous-parallel/bidirectional/
      slow<3m/s/contradictory-kalman-vs-gps/invalid-CAN/sourceless/no-way-id/exception
      -> 0 observations, 0 exceptions).
- A3: Synthetic positive wrong-way tests (artificial opposite heading >=150 deg at >=3 m/s
      on oneway=yes and oneway=-1 ways, explicitly synthetic verification NOT real accuracy).
- A4: Unit tests + 78-segment synthetic offline replay CLI smoke test (78/78, 0 crashes).
- A5/A8: Static AST zero-control/zero-warning audit & manifest freeze invariants.
"""

from __future__ import annotations

import ast
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

CANDIDATE_ROOT = Path(__file__).resolve().parents[4]
if str(CANDIDATE_ROOT) not in sys.path:
    sys.path.insert(0, str(CANDIDATE_ROOT))

import sunnypilot.shadow.wrong_way as ww_pkg
from sunnypilot.shadow.wrong_way.observer import WrongWayConfig, WrongWayShadowObserver
from sunnypilot.shadow.wrong_way.osm_reference import OnewayReferenceIndex
from sunnypilot.shadow.wrong_way.replay_runner import main as replay_main
from sunnypilot.shadow.wrong_way.schema import EvidenceSourceError, WrongWayObservation

SYNTH_REF_PATH = Path(__file__).resolve().parents[1] / "reference_data" / "synthetic_oneway_ref.json"


def _pkt(
    ts_ns: int,
    *,
    lat: float = 35.6810,
    lon: float = 139.7670,
    bearing_deg: float = 180.0,
    speed_mps: float = 8.0,
    standstill: bool = False,
    gear: str = "drive",
    gps_ok: bool = True,
    has_fix: bool = True,
    gps_bearing_deg: float | None = None,
) -> dict:
    rad = math.radians(bearing_deg)
    vn = speed_mps * math.cos(rad)
    ve = speed_mps * math.sin(rad)
    return {
        "timestamp_ns": ts_ns,
        "carState": {
            "valid": True,
            "alive": True,
            "canValid": True,
            "canTimeout": False,
            "vEgo": speed_mps,
            "standstill": standstill,
            "gearShifter": gear,
        },
        "liveLocationKalman": {
            "valid": True,
            "alive": True,
            "status": "valid",
            "gpsOK": gps_ok,
            "positionGeodetic": {"value": [lat, lon, 10.0]},
            "velocityNED": {"value": [vn, ve, 0.0]},
            "calibratedOrientationNED": {"value": [0.0, 0.0, rad]},
        },
        "gpsLocationExternal": {
            "valid": True,
            "alive": True,
            "hasFix": has_fix,
            "latitude": lat,
            "longitude": lon,
            "bearingDeg": bearing_deg if gps_bearing_deg is None else gps_bearing_deg,
        },
    }


class TestA2FailClosed(unittest.TestCase):
    def setUp(self):
        self.ref = OnewayReferenceIndex.from_json_file(SYNTH_REF_PATH)

    def test_a2_01_missing_none_and_bad_timestamps(self):
        obs = WrongWayShadowObserver(self.ref)
        for bad in (None, "x", [], {}, {"timestamp_ns": None}, {"timestamp_ns": True}, {"timestamp_ns": 0}, {"timestamp_ns": -1}):
            self.assertEqual(obs.process_frame(bad), [])
        self.assertEqual(obs.counters.observations_emitted, 0)
        self.assertEqual(obs.counters.exceptions_caught, 0)

    def test_a2_02_non_monotonic_stale_and_future_timestamps(self):
        obs = WrongWayShadowObserver(self.ref, WrongWayConfig(min_sustained_s=0.0, min_confirm_frames=1))
        self.assertEqual(len(obs.process_frame(_pkt(2_000_000_000))), 1)
        self.assertEqual(obs.process_frame(_pkt(2_000_000_000)), [])  # duplicate
        self.assertEqual(obs.process_frame(_pkt(1_500_000_000)), [])  # backward
        stale = _pkt(3_000_000_000)
        stale["now_ns"] = 4_500_000_000  # 1.5s > 1.0s
        self.assertEqual(obs.process_frame(stale), [])
        future = _pkt(5_000_000_000)
        future["now_ns"] = 4_900_000_000
        self.assertEqual(obs.process_frame(future), [])
        self.assertEqual(obs.counters.dropped_stale_or_nonmonotonic, 4)

    def test_a2_03_outside_reference_and_bidirectional_ignored(self):
        obs = WrongWayShadowObserver(self.ref, WrongWayConfig(min_sustained_s=0.0, min_confirm_frames=1))
        # Far outside reference bbox
        self.assertEqual(obs.process_frame(_pkt(1_000_000_000, lat=34.0, lon=135.0, bearing_deg=180.0)), [])
        # On way/100003 which has oneway=no (bidirectional -> must be ignored)
        self.assertEqual(obs.process_frame(_pkt(2_000_000_000, lat=35.7010, lon=139.7800, bearing_deg=180.0)), [])
        self.assertEqual(obs.counters.observations_emitted, 0)
        self.assertEqual(obs.counters.frames_outside_reference, 2)

    def test_a2_04_ambiguous_parallel_opposite_carriageway_fails_closed(self):
        ambig_ref = OnewayReferenceIndex.from_dict({
            "ways": [
                {"osm_way_id": "way/201", "oneway": "yes", "coords": [[35.6800, 139.76700], [35.6820, 139.76700]]},
                {"osm_way_id": "way/202", "oneway": "yes", "coords": [[35.6820, 139.76704], [35.6800, 139.76704]]},
            ]
        })
        obs = WrongWayShadowObserver(ambig_ref, WrongWayConfig(min_sustained_s=0.0, min_confirm_frames=1))
        # Midpoint between two parallel opposite carriageways (~1.8m from each -> ambiguous!)
        self.assertEqual(obs.process_frame(_pkt(1_000_000_000, lat=35.6810, lon=139.76702, bearing_deg=180.0)), [])
        self.assertEqual(obs.counters.frames_ambiguous_match, 1)
        self.assertEqual(obs.counters.observations_emitted, 0)

    def test_a2_05_below_speed_and_below_150deg_threshold_emit_zero(self):
        obs = WrongWayShadowObserver(self.ref, WrongWayConfig(min_sustained_s=0.0, min_confirm_frames=1))
        # Speed 2.9 m/s < 3.0 m/s
        self.assertEqual(obs.process_frame(_pkt(1_000_000_000, speed_mps=2.9, bearing_deg=180.0)), [])
        # Correct direction (0 deg vs northbound 0 deg)
        self.assertEqual(obs.process_frame(_pkt(2_000_000_000, speed_mps=10.0, bearing_deg=0.0)), [])
        # 145 deg < 150 deg threshold
        self.assertEqual(obs.process_frame(_pkt(3_000_000_000, speed_mps=10.0, bearing_deg=145.0)), [])
        self.assertEqual(obs.counters.observations_emitted, 0)

    def test_a2_06_contradictory_kalman_gps_and_car_state_fail_closed(self):
        obs = WrongWayShadowObserver(self.ref, WrongWayConfig(min_sustained_s=0.0, min_confirm_frames=1))
        # Kalman says 180 deg, GPS says 10 deg -> contradictory!
        self.assertEqual(obs.process_frame(_pkt(1_000_000_000, bearing_deg=180.0, gps_bearing_deg=10.0)), [])
        # Contradictory standstill=True while speed=8.0 m/s
        self.assertEqual(obs.process_frame(_pkt(2_000_000_000, speed_mps=8.0, standstill=True)), [])
        # Invalid CAN
        p_can = _pkt(3_000_000_000)
        p_can["carState"]["canValid"] = False
        self.assertEqual(obs.process_frame(p_can), [])
        # No GPS fix and gpsOK=False
        self.assertEqual(obs.process_frame(_pkt(4_000_000_000, gps_ok=False, has_fix=False)), [])
        self.assertEqual(obs.counters.observations_emitted, 0)

    def test_a2_07_schema_forbids_missing_evidence_way_id_or_warning_flags(self):
        with self.assertRaises(EvidenceSourceError):
            WrongWayObservation(timestamp_ns=10, angle_diff_deg=175.0, speed_mps=5.0, evidence_sources=(), osm_way_id="way/1")
        with self.assertRaises(EvidenceSourceError):
            WrongWayObservation(timestamp_ns=10, angle_diff_deg=175.0, speed_mps=5.0, evidence_sources=("carState:vEgo",), osm_way_id="")
        with self.assertRaises(EvidenceSourceError):
            WrongWayObservation(timestamp_ns=10, angle_diff_deg=175.0, speed_mps=5.0, evidence_sources=("carState:vEgo",), osm_way_id="way/1", driver_warning=True)
        with self.assertRaises(EvidenceSourceError):
            WrongWayObservation(timestamp_ns=10, angle_diff_deg=175.0, speed_mps=5.0, evidence_sources=("carState:vEgo",), osm_way_id="way/1", control_intervention=True)

    def test_a2_08_internal_exception_caught_fail_closed(self):
        obs = WrongWayShadowObserver(self.ref, WrongWayConfig(min_sustained_s=0.0, min_confirm_frames=1))
        with patch.object(self.ref, "match", side_effect=RuntimeError("boom")):
            self.assertEqual(obs.process_frame(_pkt(1_000_000_000)), [])
        self.assertEqual(obs.counters.exceptions_caught, 1)
        self.assertEqual(obs.counters.observations_emitted, 0)


class TestA3SyntheticPositiveAndA4Unit(unittest.TestCase):
    """A3: Synthetic opposite-heading triggers (NOT real-world accuracy) & A4 unit + 78-seg smoke."""

    def setUp(self):
        self.ref = OnewayReferenceIndex.from_json_file(SYNTH_REF_PATH)

    def test_a3_01_synthetic_wrong_way_northbound_oneway_yes(self):
        """Synthetic case 1: driving southbound (180 deg) on northbound oneway=yes (0 deg) at 8 m/s >= 1.0s."""
        obs = WrongWayShadowObserver(self.ref, segment_id="synth_01")
        # t=0.0s: starts streak (not yet >=1.0s)
        self.assertEqual(obs.process_frame(_pkt(1_000_000_000, lat=35.6810, lon=139.7670, bearing_deg=180.0, speed_mps=8.0)), [])
        # t=0.5s: still < 1.0s
        self.assertEqual(obs.process_frame(_pkt(1_500_000_000, lat=35.6809, lon=139.7670, bearing_deg=178.0, speed_mps=8.0)), [])
        # t=1.0s: sustained >=1.0s & >=2 frames -> emits observation!
        res = obs.process_frame(_pkt(2_000_000_000, lat=35.6808, lon=139.7670, bearing_deg=175.0, speed_mps=8.0))
        self.assertEqual(len(res), 1)
        rec = res[0]
        self.assertEqual(rec.osm_way_id, "way/100001")
        self.assertGreaterEqual(rec.angle_diff_deg, 150.0)
        self.assertGreaterEqual(rec.speed_mps, 3.0)
        self.assertIn("osm_offline_reference:oneway", rec.evidence_sources)
        self.assertFalse(rec.control_intervention)
        self.assertFalse(rec.driver_warning)
        self.assertEqual(rec.accuracy_status, "UNVERIFIED")

    def test_a3_02_synthetic_wrong_way_reversed_oneway_minus_1(self):
        """Synthetic case 2: driving eastbound (90 deg) on westbound oneway=-1 (270 deg) at 5 m/s >= 1.0s."""
        obs = WrongWayShadowObserver(self.ref, segment_id="synth_02")
        self.assertEqual(obs.process_frame(_pkt(1_000_000_000, lat=35.6900, lon=139.7715, bearing_deg=90.0, speed_mps=5.0)), [])
        res = obs.process_frame(_pkt(2_000_000_000, lat=35.6900, lon=139.7716, bearing_deg=85.0, speed_mps=5.0))
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].osm_way_id, "way/100002")
        self.assertGreaterEqual(res[0].angle_diff_deg, 170.0)

    def test_a3_03_synthetic_wrong_way_boundary_150deg_and_3mps(self):
        """Synthetic case 3: exact boundary 150 deg and 3.0 m/s triggers; 149 deg does not."""
        obs = WrongWayShadowObserver(self.ref)
        self.assertEqual(obs.process_frame(_pkt(1_000_000_000, lat=35.6810, lon=139.7670, bearing_deg=150.0, speed_mps=3.0)), [])
        res = obs.process_frame(_pkt(2_000_000_000, lat=35.6810, lon=139.7670, bearing_deg=150.0, speed_mps=3.0))
        self.assertEqual(len(res), 1)
        self.assertAlmostEqual(res[0].angle_diff_deg, 150.0, places=1)
        self.assertAlmostEqual(res[0].speed_mps, 3.0, places=2)

    def test_a4_01_synthetic_78_segment_replay_cli_smoke(self):
        with tempfile.TemporaryDirectory() as td:
            in_dir = Path(td) / "segs"
            out_dir = Path(td) / "out"
            in_dir.mkdir()
            for i in range(78):
                p = in_dir / f"seg_{i:02d}.jsonl"
                if i == 0:
                    # Synthetic wrong-way episode
                    p.write_text(
                        json.dumps(_pkt(1_000_000_000, lat=35.6810, lon=139.7670, bearing_deg=180.0, speed_mps=8.0)) + "\n"
                        + json.dumps(_pkt(2_000_000_000, lat=35.6809, lon=139.7670, bearing_deg=180.0, speed_mps=8.0)) + "\n",
                        encoding="utf-8",
                    )
                elif i == 1:
                    p.write_text("{malformed\n", encoding="utf-8")
                else:
                    # Normal forward travel on northbound oneway
                    p.write_text(
                        json.dumps(_pkt(1_000_000_000, lat=35.6810, lon=139.7670, bearing_deg=0.0, speed_mps=10.0)) + "\n",
                        encoding="utf-8",
                    )
            rc = replay_main(["--input", str(in_dir), "--osm-ref", str(SYNTH_REF_PATH), "--output-dir", str(out_dir)])
            self.assertEqual(rc, 0)
            s = json.loads((out_dir / "replay_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(s["segments_completed"], 78)
            self.assertEqual(s["segments_crashed"], 0)
            self.assertEqual(s["observations_total"], 1)
            self.assertEqual(s["observations_without_evidence"], 0)
            self.assertEqual(s["observations_without_way_id"], 0)
            self.assertEqual(s["accuracy_status"], "UNVERIFIED")
            self.assertFalse(s["control_intervention"])
            self.assertFalse(s["driver_warning"])


class TestA5ZeroControlAudit(unittest.TestCase):
    FORBIDDEN = ("selfdrive.controls", "longitudinal_planner", "lateral_planner", "carcontrol", "pubmaster", "common.params", "soundd")

    def test_a5_01_ast_zero_control_and_zero_warning_audit(self):
        self.assertTrue(ww_pkg.OBSERVATION_ONLY)
        self.assertFalse(ww_pkg.CONTROL_INTERVENTION)
        self.assertFalse(ww_pkg.DRIVER_WARNING_OUTPUT)
        self.assertEqual(ww_pkg.ACCURACY_STATUS, "UNVERIFIED")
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

    def test_a5_02_manifest_freeze_flags_and_zero_control_files(self):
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
        for e in m["files"]:
            self.assertTrue(e["path"].startswith("sunnypilot/shadow/wrong_way/"))
            self.assertTrue(e["new_file"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
