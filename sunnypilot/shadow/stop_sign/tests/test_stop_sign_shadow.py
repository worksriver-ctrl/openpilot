"""Executable acceptance test suite for FP-ITEM9-STOPSIGN-SHADOW Candidate C1.

Covers:
- A2: Fail-closed tests (missing/corrupt/stale/non-monotonic/contradictory/glare/
      blackout/crosswalk/non-triangle/exception-injection -> 0 observations, 0 crashes).
- A3: Unit, visual (inverted red triangle & white stop line), OSM context,
      visual+OSM fusion, temporal confirmation, JSONL serialization, and
      78-segment synthetic offline replay CLI smoke test (78/78, 0 crashes).
- A4/A7: Static zero-control-file audit & manifest freeze invariants
         (installation_authorized=False, deployment_accepted=False,
          control_files_modified=0, accuracy_status="UNVERIFIED").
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

# Allow standalone execution from package or repo root without installing openpilot
CANDIDATE_ROOT = Path(__file__).resolve().parents[4]
if str(CANDIDATE_ROOT) not in sys.path:
    sys.path.insert(0, str(CANDIDATE_ROOT))

import sunnypilot.shadow.stop_sign as shadow_pkg
from sunnypilot.shadow.stop_sign.observer import ShadowConfig, StopSignShadowObserver
from sunnypilot.shadow.stop_sign.replay_runner import main as replay_main
from sunnypilot.shadow.stop_sign.replay_runner import replay_batch
from sunnypilot.shadow.stop_sign.schema import (
    EvidenceSourceError,
    ObservationRecord,
    write_observations_jsonl,
)
from sunnypilot.shadow.stop_sign.visual_detectors import (
    detect_stop_line_visual,
    detect_stop_sign_visual,
)


def _blank_road_rgb(w: int = 160, h: int = 120, bg=(95, 100, 105)) -> bytearray:
    """Create a neutral-gray daytime road frame (neither blackout nor glare)."""
    buf = bytearray(w * h * 3)
    r0, g0, b0 = bg
    for i in range(0, w * h * 3, 3):
        buf[i] = r0
        buf[i + 1] = g0
        buf[i + 2] = b0
    return buf


def _set_px(buf: bytearray, w: int, h: int, x: int, y: int, rgb: tuple[int, int, int]) -> None:
    if 0 <= x < w and 0 <= y < h:
        off = (y * w + x) * 3
        buf[off] = rgb[0]
        buf[off + 1] = rgb[1]
        buf[off + 2] = rgb[2]


def _make_inverted_red_triangle_frame(
    w: int = 160,
    h: int = 120,
    *,
    cx: int = 36,
    top_y: int = 24,
    height: int = 26,
    half_base: int = 15,
    color=(220, 28, 28),
    add_white_text: bool = True,
    bg=(95, 100, 105),
) -> dict:
    """Render a synthetic Japanese inverted-triangle stop sign ('止まれ')."""
    buf = _blank_road_rgb(w, h, bg=bg)
    for dy in range(height):
        frac = 1.0 - (dy / max(1.0, float(height - 1)))
        hw = max(0, int(round(half_base * frac)))
        y = top_y + dy
        for x in range(cx - hw, cx + hw + 1):
            _set_px(buf, w, h, x, y, color)
    if add_white_text:
        # Small white interior legend bars in upper-middle region
        for dy in range(5, 10):
            for dx in range(-4, 5, 2):
                _set_px(buf, w, h, cx + dx, top_y + dy, (240, 240, 240))
    return {"width": w, "height": h, "rgb_bytes": bytes(buf), "camera": "roadCameraState"}


def _make_upright_red_triangle_frame(w: int = 160, h: int = 120) -> dict:
    """Render an upright (non-stop-sign) red triangle — MUST be rejected."""
    buf = _blank_road_rgb(w, h)
    cx, top_y, height, half_base = 36, 24, 26, 15
    for dy in range(height):
        frac = dy / max(1.0, float(height - 1))
        hw = max(0, int(round(half_base * frac)))
        for x in range(cx - hw, cx + hw + 1):
            _set_px(buf, w, h, x, top_y + dy, (220, 28, 28))
    return {"width": w, "height": h, "rgb_bytes": bytes(buf), "camera": "roadCameraState"}


def _make_red_rectangle_frame(w: int = 160, h: int = 120) -> dict:
    """Render a rectangular red brake/tail-light or signboard — MUST be rejected."""
    buf = _blank_road_rgb(w, h)
    for y in range(28, 48):
        for x in range(30, 56):
            _set_px(buf, w, h, x, y, (225, 25, 25))
    return {"width": w, "height": h, "rgb_bytes": bytes(buf), "camera": "roadCameraState"}


def _make_stop_line_frame(
    w: int = 160,
    h: int = 120,
    *,
    y_start: int = 86,
    thickness: int = 5,
    x_start: int = 38,
    x_end: int = 122,
    asphalt=(62, 65, 70),
    paint=(235, 236, 238),
) -> dict:
    buf = _blank_road_rgb(w, h, bg=asphalt)
    for y in range(y_start, y_start + thickness):
        for x in range(x_start, x_end):
            _set_px(buf, w, h, x, y, paint)
    return {"width": w, "height": h, "rgb_bytes": bytes(buf), "camera": "roadCameraState"}


def _make_zebra_crosswalk_frame(w: int = 160, h: int = 120) -> dict:
    """Render repeating bright/dark crosswalk zebra bars — MUST be suppressed."""
    buf = _blank_road_rgb(w, h, bg=(62, 65, 70))
    for y in range(84, 92):
        for x in range(34, 126):
            if ((x - 34) // 6) % 2 == 0:
                _set_px(buf, w, h, x, y, (235, 236, 238))
    return {"width": w, "height": h, "rgb_bytes": bytes(buf), "camera": "roadCameraState"}


def _valid_model_v2() -> dict:
    return {
        "valid": True,
        "alive": True,
        "laneLineProbs": [0.1, 0.85, 0.88, 0.1],
        "laneLines": [
            {"y": [-5.0]},
            {"y": [-1.7]},
            {"y": [1.7]},
            {"y": [5.0]},
        ],
    }


def _valid_car_state(v_ego: float = 6.0, standstill: bool = False, gear: str = "drive") -> dict:
    return {
        "valid": True,
        "alive": True,
        "canValid": True,
        "canTimeout": False,
        "vEgo": v_ego,
        "standstill": standstill,
        "gearShifter": gear,
    }


def _valid_osm_stop(dist: float = 25.0, heading_diff: float | None = 5.0, confirmed: bool | None = True) -> dict:
    return {
        "valid": True,
        "alive": True,
        "dataValid": True,
        "osmStopNodes": [
            {
                "highway": "stop",
                "distance_m": dist,
                "heading_diff_deg": heading_diff,
                "direction_confirmed": confirmed,
                "node_id": 90012345,
            }
        ],
    }


class TestA2FailClosed(unittest.TestCase):
    """A2: Missing, corrupt, stale, or contradictory inputs MUST emit 0 observations & 0 exceptions."""

    def test_a2_01_missing_none_and_non_dict_packets(self):
        obs = StopSignShadowObserver()
        for bad in (None, "", 123, [], {}, {"timestamp_ns": None}, {"timestamp_ns": True}, {"timestamp_ns": 0}, {"timestamp_ns": -5}):
            self.assertEqual(obs.process_frame(bad), [])
        self.assertEqual(obs.counters.observations_emitted, 0)
        self.assertEqual(obs.counters.exceptions_caught, 0)

    def test_a2_02_non_monotonic_and_duplicate_timestamps_fail_closed(self):
        obs = StopSignShadowObserver(ShadowConfig(min_visual_confirm_frames=1))
        frame = _make_inverted_red_triangle_frame()
        good1 = obs.process_frame({"timestamp_ns": 2_000_000_000, "camera_frame": frame, "carState": _valid_car_state()})
        self.assertEqual(len(good1), 1)
        # Duplicate timestamp and backward timestamp MUST emit 0
        self.assertEqual(obs.process_frame({"timestamp_ns": 2_000_000_000, "camera_frame": frame, "carState": _valid_car_state()}), [])
        self.assertEqual(obs.process_frame({"timestamp_ns": 1_500_000_000, "camera_frame": frame, "carState": _valid_car_state()}), [])
        self.assertEqual(obs.counters.dropped_stale_or_nonmonotonic, 2)
        self.assertEqual(obs.counters.exceptions_caught, 0)

    def test_a2_03_stale_and_future_now_ns_fail_closed(self):
        obs = StopSignShadowObserver(ShadowConfig(max_frame_age_ns=500_000_000, min_visual_confirm_frames=1))
        frame = _make_inverted_red_triangle_frame()
        # Age 600ms > 500ms -> stale
        self.assertEqual(
            obs.process_frame({
                "timestamp_ns": 1_000_000_000,
                "now_ns": 1_600_000_000,
                "camera_frame": frame,
                "carState": _valid_car_state(),
            }),
            [],
        )
        # Future timestamp (now_ns < timestamp_ns) -> contradictory clock
        self.assertEqual(
            obs.process_frame({
                "timestamp_ns": 2_000_000_000,
                "now_ns": 1_900_000_000,
                "camera_frame": frame,
                "carState": _valid_car_state(),
            }),
            [],
        )
        self.assertEqual(obs.counters.observations_emitted, 0)
        self.assertEqual(obs.counters.dropped_stale_or_nonmonotonic, 2)

    def test_a2_04_invalid_or_dead_stream_flags_fail_closed(self):
        obs = StopSignShadowObserver(ShadowConfig(min_visual_confirm_frames=1))
        frame = _make_inverted_red_triangle_frame()
        ts = 1_000_000_000
        for pkt in (
            {"timestamp_ns": ts + 10, "valid": False, "camera_frame": frame},
            {"timestamp_ns": ts + 20, "alive": False, "camera_frame": frame},
            {"timestamp_ns": ts + 30, "camera_frame": frame, "modelV2": {"valid": False}},
            {"timestamp_ns": ts + 40, "camera_frame": frame, "modelV2": {"alive": False}},
            {"timestamp_ns": ts + 50, "liveMapDataSP": {**_valid_osm_stop(), "valid": False}, "carState": _valid_car_state()},
            {"timestamp_ns": ts + 60, "liveMapDataSP": {**_valid_osm_stop(), "dataValid": False}, "carState": _valid_car_state()},
        ):
            self.assertEqual(obs.process_frame(pkt), [])
        self.assertEqual(obs.counters.observations_emitted, 0)

    def test_a2_05_contradictory_car_state_blocks_all_observations(self):
        obs = StopSignShadowObserver(ShadowConfig(min_visual_confirm_frames=1))
        frame = _make_inverted_red_triangle_frame()
        bad_cars = [
            {**_valid_car_state(v_ego=5.0, standstill=True)},   # standstill=True while moving
            {**_valid_car_state(v_ego=3.0, gear="park")},      # park while moving
            {**_valid_car_state(v_ego=2.0, gear="reverse")},   # reverse while forward speed
            {**_valid_car_state(), "canValid": False},
            {**_valid_car_state(), "canTimeout": True},
            {**_valid_car_state(), "vEgo": float("nan")},
            {**_valid_car_state(), "vEgo": float("inf")},
            {**_valid_car_state(), "standstill": 1},           # non-bool flag
            "not_a_dict",
        ]
        for idx, cs in enumerate(bad_cars, start=1):
            self.assertEqual(
                obs.process_frame({
                    "timestamp_ns": idx * 100_000_000,
                    "camera_frame": frame,
                    "liveMapDataSP": _valid_osm_stop(),
                    "carState": cs,
                }),
                [],
            )
        self.assertEqual(obs.counters.observations_emitted, 0)
        self.assertEqual(obs.counters.dropped_contradictory, len(bad_cars))

    def test_a2_06_contradictory_model_v2_lanes_block_stop_line(self):
        obs = StopSignShadowObserver(ShadowConfig(min_visual_confirm_frames=1))
        line_frame = _make_stop_line_frame()
        bad_models = [
            {"valid": True, "laneLineProbs": [0.1, 0.9, 0.9, 0.1], "laneLines": [{"y": [-5.0]}, {"y": [2.0]}, {"y": [-2.0]}, {"y": [5.0]}]},  # inverted
            {"valid": True, "laneLineProbs": [0.1, 0.9, 0.9, 0.1], "laneLines": [{"y": [-5.0]}, {"y": [0.0]}, {"y": [0.3]}, {"y": [5.0]}]},  # collapsed <1.2m
            {"valid": True, "laneLineProbs": [0.1, float("nan"), 0.9, 0.1], "laneLines": [{"y": [-5.0]}, {"y": [-1.7]}, {"y": [1.7]}, {"y": [5.0]}]},
            {"valid": True, "laneLineProbs": "corrupt", "laneLines": []},
        ]
        for idx, mv2 in enumerate(bad_models, start=1):
            self.assertEqual(
                obs.process_frame({"timestamp_ns": idx * 100_000_000, "camera_frame": line_frame, "modelV2": mv2}),
                [],
            )
        self.assertEqual(obs.counters.observations_emitted, 0)

    def test_a2_07_corrupt_glare_and_blackout_frames_fail_closed(self):
        obs = StopSignShadowObserver(ShadowConfig(min_visual_confirm_frames=1))
        glare = {"width": 160, "height": 120, "rgb_bytes": bytes([252, 252, 252]) * (160 * 120)}
        blackout = {"width": 160, "height": 120, "rgb_bytes": bytes([3, 3, 3]) * (160 * 120)}
        corrupt = {"width": 160, "height": 120, "rgb_bytes": b"\x00\x01\x02"}  # truncated
        tiny = {"width": 4, "height": 4, "rgb_bytes": bytes(4 * 4 * 3)}
        for idx, frm in enumerate((glare, blackout, corrupt, tiny, "not_an_image", 42), start=1):
            self.assertEqual(obs.process_frame({"timestamp_ns": idx * 100_000_000, "camera_frame": frm}), [])
        self.assertEqual(obs.counters.observations_emitted, 0)
        self.assertEqual(obs.counters.exceptions_caught, 0)

    def test_a2_08_contradictory_osm_and_non_forward_gear_fail_closed(self):
        obs = StopSignShadowObserver(ShadowConfig(min_visual_confirm_frames=1))
        cases = [
            (_valid_osm_stop(dist=-5.0), _valid_car_state()),
            (_valid_osm_stop(dist=float("nan")), _valid_car_state()),
            (_valid_osm_stop(heading_diff=250.0), _valid_car_state()),
            (_valid_osm_stop(confirmed="yes"), _valid_car_state()),
            (_valid_osm_stop(dist=20.0), _valid_car_state(v_ego=0.0, standstill=True, gear="park")),
            (_valid_osm_stop(dist=20.0), _valid_car_state(v_ego=-1.0, gear="reverse")),
            (_valid_osm_stop(dist=20.0), None),  # missing carState for OSM
        ]
        for idx, (mdata, cs) in enumerate(cases, start=1):
            self.assertEqual(
                obs.process_frame({"timestamp_ns": idx * 100_000_000, "liveMapDataSP": mdata, "carState": cs}),
                [],
            )
        self.assertEqual(obs.counters.observations_emitted, 0)

    def test_a2_09_crosswalk_zebra_stripes_suppressed(self):
        cues, reason = detect_stop_line_visual(_make_zebra_crosswalk_frame(), model_v2=_valid_model_v2())
        self.assertEqual(cues, [])
        self.assertIsNone(reason)

    def test_a2_10_non_inverted_red_shapes_rejected(self):
        for frm in (
            _make_upright_red_triangle_frame(),
            _make_red_rectangle_frame(),
            _make_inverted_red_triangle_frame(color=(40, 140, 220)),  # blue inverted triangle
        ):
            cues, _ = detect_stop_sign_visual(frm)
            self.assertEqual(cues, [])

    def test_a2_11_observation_record_forbids_missing_evidence_or_control_flag(self):
        with self.assertRaises(EvidenceSourceError):
            ObservationRecord(timestamp_ns=100, kind="stopSign", confidence=0.8, evidence_sources=())
        with self.assertRaises(EvidenceSourceError):
            ObservationRecord(timestamp_ns=100, kind="stopSign", confidence=0.8, evidence_sources=("   ",))
        with self.assertRaises(EvidenceSourceError):
            ObservationRecord(timestamp_ns=100, kind="trafficLight", confidence=0.8, evidence_sources=("camera:x",))
        with self.assertRaises(EvidenceSourceError):
            ObservationRecord(timestamp_ns=100, kind="stopSign", confidence=math.nan, evidence_sources=("camera:x",))
        with self.assertRaises(EvidenceSourceError):
            ObservationRecord(
                timestamp_ns=100, kind="stopSign", confidence=0.8, evidence_sources=("camera:x",), control_intervention=True
            )
        with self.assertRaises(EvidenceSourceError):
            ObservationRecord(
                timestamp_ns=100, kind="stopSign", confidence=0.8, evidence_sources=("camera:x",), accuracy_status="VERIFIED"
            )

    def test_a2_12_internal_exception_in_detector_caught_fail_closed(self):
        obs = StopSignShadowObserver(ShadowConfig(min_visual_confirm_frames=1))
        with patch(
            "sunnypilot.shadow.stop_sign.observer.detect_stop_sign_visual",
            side_effect=RuntimeError("simulated_crash"),
        ):
            out = obs.process_frame({"timestamp_ns": 100_000_000, "camera_frame": _make_inverted_red_triangle_frame()})
        self.assertEqual(out, [])
        self.assertEqual(obs.counters.observations_emitted, 0)
        self.assertEqual(obs.counters.exceptions_caught, 1)


class TestA3UnitAndReplay(unittest.TestCase):
    """A3: Positive unit tests, fusion, temporal confirmation, JSONL, and 78-segment batch smoke."""

    def test_a3_01_visual_inverted_red_triangle_temporal_confirm(self):
        obs = StopSignShadowObserver(ShadowConfig(min_visual_confirm_frames=2), segment_id="seg_00")
        frm = _make_inverted_red_triangle_frame(add_white_text=True)
        # Single frame suppressed by temporal hysteresis
        self.assertEqual(obs.process_frame({"timestamp_ns": 100_000_000, "frame_index": 0, "camera_frame": frm}), [])
        # Second consecutive frame confirms stopSign with explicit source evidence
        res = obs.process_frame({"timestamp_ns": 200_000_000, "frame_index": 1, "camera_frame": frm})
        self.assertEqual(len(res), 1)
        rec = res[0]
        self.assertEqual(rec.kind, "stopSign")
        self.assertIn("camera:roadCameraState:inverted_triangle_red", rec.evidence_sources)
        self.assertFalse(rec.possible_false_positive)
        self.assertFalse(rec.control_intervention)
        self.assertEqual(rec.accuracy_status, "UNVERIFIED")
        self.assertIsNotNone(rec.bbox_norm)

    def test_a3_02_visual_stop_line_with_and_without_model_v2_lanes(self):
        obs = StopSignShadowObserver(ShadowConfig(min_visual_confirm_frames=2))
        frm = _make_stop_line_frame()
        # With valid modelV2 lanes -> standard observation with dual source attribution
        self.assertEqual(obs.process_frame({"timestamp_ns": 100_000_000, "camera_frame": frm, "modelV2": _valid_model_v2()}), [])
        res = obs.process_frame({"timestamp_ns": 200_000_000, "camera_frame": frm, "modelV2": _valid_model_v2()})
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].kind, "stopLine")
        self.assertEqual(
            res[0].evidence_sources,
            ("camera:roadCameraState:horizontal_stop_line", "modelV2:laneLines"),
        )
        self.assertFalse(res[0].possible_false_positive)

        # Without modelV2 -> still emits with explicit possible_false_positive flag
        obs2 = StopSignShadowObserver(ShadowConfig(min_visual_confirm_frames=1))
        res2 = obs2.process_frame({"timestamp_ns": 100_000_000, "camera_frame": frm})
        self.assertEqual(len(res2), 1)
        self.assertTrue(res2[0].possible_false_positive)
        self.assertIn("uncalibrated_roi_without_modelV2_lanes", res2[0].false_positive_reasons)

    def test_a3_03_osm_highway_stop_context_and_cross_street_filter(self):
        obs = StopSignShadowObserver(ShadowConfig(min_visual_confirm_frames=2))
        # Aligned confirmed OSM stop node -> standard stopSign
        res = obs.process_frame({
            "timestamp_ns": 100_000_000,
            "liveMapDataSP": _valid_osm_stop(dist=22.0, heading_diff=6.0, confirmed=True),
            "carState": _valid_car_state(v_ego=7.5),
        })
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].kind, "stopSign")
        self.assertEqual(res[0].evidence_sources, ("osm:liveMapDataSP:highway=stop", "carState:vEgo"))
        self.assertFalse(res[0].possible_false_positive)
        self.assertAlmostEqual(res[0].distance_m_proxy, 22.0)

        # Unverified heading -> flagged as possible_false_positive
        res_fp = obs.process_frame({
            "timestamp_ns": 200_000_000,
            "liveMapDataSP": _valid_osm_stop(dist=18.0, heading_diff=None, confirmed=None),
            "carState": _valid_car_state(v_ego=7.5),
        })
        self.assertEqual(len(res_fp), 1)
        self.assertTrue(res_fp[0].possible_false_positive)

        # Cross-street heading diff 90 deg -> filtered out (0 obs)
        self.assertEqual(
            obs.process_frame({
                "timestamp_ns": 300_000_000,
                "liveMapDataSP": _valid_osm_stop(dist=15.0, heading_diff=90.0, confirmed=True),
                "carState": _valid_car_state(v_ego=7.5),
            }),
            [],
        )

    def test_a3_04_visual_plus_osm_fusion(self):
        obs = StopSignShadowObserver(ShadowConfig(min_visual_confirm_frames=1))
        frm = _make_inverted_red_triangle_frame()
        res = obs.process_frame({
            "timestamp_ns": 100_000_000,
            "camera_frame": frm,
            "liveMapDataSP": _valid_osm_stop(dist=18.5, heading_diff=4.0, confirmed=True),
            "carState": _valid_car_state(v_ego=5.0),
        })
        self.assertEqual(len(res), 1)
        rec = res[0]
        self.assertEqual(rec.kind, "stopSign")
        self.assertEqual(rec.details.get("fusion"), "visual_plus_osm")
        self.assertIn("camera:roadCameraState:inverted_triangle_red", rec.evidence_sources)
        self.assertIn("osm:liveMapDataSP:highway=stop", rec.evidence_sources)
        self.assertIsNotNone(rec.bbox_norm)
        self.assertAlmostEqual(rec.distance_m_proxy, 18.5)

    def test_a3_05_jsonl_writer_and_mandatory_fields(self):
        rec = ObservationRecord(
            timestamp_ns=1_234_567_890,
            kind="stopLine",
            confidence=0.77,
            evidence_sources=("camera:roadCameraState:horizontal_stop_line",),
            segment_id="seg_01",
            frame_index=12,
        )
        with tempfile.TemporaryDirectory() as td:
            out_path = Path(td) / "obs.jsonl"
            written = write_observations_jsonl(out_path, [rec])
            self.assertEqual(written, 1)
            parsed = json.loads(out_path.read_text(encoding="utf-8").strip())
            self.assertEqual(parsed["timestamp_ns"], 1_234_567_890)
            self.assertEqual(parsed["kind"], "stopLine")
            self.assertEqual(parsed["evidence_sources"], ["camera:roadCameraState:horizontal_stop_line"])
            self.assertFalse(parsed["control_intervention"])
            self.assertEqual(parsed["accuracy_status"], "UNVERIFIED")

    def test_a3_06_synthetic_78_segment_batch_replay_and_cli_smoke(self):
        """Synthetic 78-segment stress replay smoke (NOT real-log A1): proves 78/78 completion, 0 crashes, 0 sourceless obs."""
        with tempfile.TemporaryDirectory() as td:
            in_dir = Path(td) / "segments"
            out_dir = Path(td) / "out"
            in_dir.mkdir()
            for i in range(78):
                seg = in_dir / f"seg_{i:02d}.jsonl"
                lines = []
                if i % 13 == 0:
                    # Confirmed OSM stop
                    lines.append(json.dumps({
                        "timestamp_ns": 1_000_000_000 + i * 10_000,
                        "liveMapDataSP": _valid_osm_stop(dist=20.0, heading_diff=3.0, confirmed=True),
                        "carState": _valid_car_state(v_ego=5.0),
                    }))
                elif i % 13 == 1:
                    # Unconfirmed-heading OSM stop (possible FP)
                    lines.append(json.dumps({
                        "timestamp_ns": 1_000_000_000 + i * 10_000,
                        "liveMapDataSP": _valid_osm_stop(dist=30.0, heading_diff=None, confirmed=None),
                        "carState": _valid_car_state(v_ego=6.0),
                    }))
                elif i % 13 == 2:
                    # Malformed JSON + contradictory carState (must not crash!)
                    lines.append("{corrupt_json_line")
                    lines.append(json.dumps({
                        "timestamp_ns": 1_000_000_000,
                        "liveMapDataSP": _valid_osm_stop(dist=15.0),
                        "carState": _valid_car_state(v_ego=8.0, standstill=True),
                    }))
                else:
                    # Routine clean segment with no stop sign
                    lines.append(json.dumps({
                        "timestamp_ns": 1_000_000_000 + i * 10_000,
                        "liveMapDataSP": {"valid": True, "dataValid": True, "osmStopNodes": []},
                        "carState": _valid_car_state(v_ego=12.0),
                    }))
                seg.write_text("\n".join(lines) + "\n", encoding="utf-8")

            rc = replay_main(["--input", str(in_dir), "--output-dir", str(out_dir)])
            self.assertEqual(rc, 0)
            summary = json.loads((out_dir / "replay_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["segments_total"], 78)
            self.assertEqual(summary["segments_completed"], 78)
            self.assertEqual(summary["segments_crashed"], 0)
            self.assertEqual(summary["observations_without_evidence"], 0)
            self.assertEqual(summary["counts_by_kind"]["stopSign"]["total"], 12)
            self.assertEqual(summary["counts_by_kind"]["stopSign"]["standard"], 6)
            self.assertEqual(summary["counts_by_kind"]["stopSign"]["possible_false_positive"], 6)
            self.assertEqual(summary["accuracy_status"], "UNVERIFIED")
            self.assertFalse(summary["control_intervention"])
            self.assertFalse(summary["installation_authorized"])
            self.assertFalse(summary["deployment_accepted"])

    def test_a3_07_pil_image_downsampling_stop_sign_and_stop_line(self):
        """Verify PIL.Image RGB frames (>160x120) downsample cleanly and detect both stopSign and stopLine."""
        try:
            from PIL import Image
        except Exception:
            self.skipTest("Pillow not installed")
        # 320x240 image containing both an inverted red triangle and a horizontal white stop line
        base_sign = _make_inverted_red_triangle_frame(w=160, h=120, cx=36, top_y=20, height=26, half_base=15, bg=(62, 65, 70))
        buf = bytearray(base_sign["rgb_bytes"])
        for y in range(86, 91):
            for x in range(38, 122):
                _set_px(buf, 160, 120, x, y, (235, 236, 238))
        img = Image.frombytes("RGB", (160, 120), bytes(buf)).resize((320, 240), Image.Resampling.NEAREST)
        obs = StopSignShadowObserver(ShadowConfig(min_visual_confirm_frames=2))
        self.assertEqual(obs.process_frame({"timestamp_ns": 100_000_000, "camera_frame": img, "modelV2": _valid_model_v2()}), [])
        res = obs.process_frame({"timestamp_ns": 200_000_000, "camera_frame": img, "modelV2": _valid_model_v2()})
        kinds = {r.kind for r in res}
        self.assertEqual(kinds, {"stopSign", "stopLine"})
        for r in res:
            self.assertTrue(len(r.evidence_sources) >= 1)
            self.assertFalse(r.control_intervention)
            self.assertEqual(r.accuracy_status, "UNVERIFIED")


class TestA4ZeroControlAudit(unittest.TestCase):
    """A4 & A7: Prove 0 control-file changes, 0 control imports/writes, and frozen manifest invariants."""

    FORBIDDEN_IMPORT_SUBSTRINGS = (
        "selfdrive.controls",
        "longitudinal_planner",
        "lateral_planner",
        "carcontrol",
        "pubmaster",
        "common.params",
    )

    def test_a4_01_static_ast_audit_zero_control_imports_and_invariants(self):
        self.assertTrue(shadow_pkg.OBSERVATION_ONLY)
        self.assertFalse(shadow_pkg.CONTROL_INTERVENTION)
        self.assertEqual(shadow_pkg.ACCURACY_STATUS, "UNVERIFIED")

        pkg_dir = Path(__file__).resolve().parents[1]
        py_files = [p for p in sorted(pkg_dir.glob("*.py"))]
        self.assertGreaterEqual(len(py_files), 5)

        for py_file in py_files:
            src = py_file.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        low = alias.name.lower()
                        for bad in self.FORBIDDEN_IMPORT_SUBSTRINGS:
                            self.assertNotIn(bad, low, f"Forbidden import {alias.name} in {py_file.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = (node.module or "").lower()
                    for bad in self.FORBIDDEN_IMPORT_SUBSTRINGS:
                        self.assertNotIn(bad, mod, f"Forbidden import-from {node.module} in {py_file.name}")
                elif isinstance(node, ast.Attribute):
                    self.assertNotEqual(node.attr, "shouldStop", f"Direct shouldStop access in {py_file.name}")

    def test_a4_02_package_manifest_zero_control_files_and_a7_freeze_flags(self):
        pkg_root = Path(__file__).resolve().parents[5]
        mpath = pkg_root / "manifest.json"
        if not mpath.is_file():
            self.skipTest("manifest.json not yet written")
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        self.assertFalse(manifest["installation_authorized"])
        self.assertFalse(manifest["deployment_accepted"])
        self.assertEqual(manifest["control_files_modified"], 0)
        self.assertEqual(manifest["stock_files_modified"], 0)
        self.assertEqual(manifest["accuracy_status"], "UNVERIFIED")
        for entry in manifest["files"]:
            rel = entry["path"]
            self.assertTrue(rel.startswith("sunnypilot/shadow/stop_sign/"), f"Unexpected non-shadow path: {rel}")
            self.assertTrue(entry["new_file"], f"Expected purely additive file: {rel}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
