"""Executable offline test suite for FP-TRAFFIC-SIGNAL-SHADOW Candidate C1.

Covers:
- Fail-closed behavior (missing/corrupt/stale/contradictory/glare/blackout/
  unframed-blobs/crosswalk/exception/schema -> 0 observations, 0 crashes).
- Signal color & position detection (Japan horizontal & vertical 3-lamp housings,
  LED flicker temporal hysteresis, red+green arrow candidate flagging,
  stop-line detection with/without modelV2 lanes, PIL RGB downsampling,
  pluggable backend injection).
- Offline JSONL replay CLI & ground-truth accuracy evaluator (precision/recall/F1,
  critical red->green confusion, empty-GT UNVERIFIED safeguard).
- Static AST zero-control audit & manifest freeze invariants.
"""

from __future__ import annotations

import ast
import base64
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest

CANDIDATE_ROOT = Path(__file__).resolve().parents[4]
if str(CANDIDATE_ROOT) not in sys.path:
    sys.path.insert(0, str(CANDIDATE_ROOT))

import sunnypilot.shadow.traffic_signal as ts_pkg
from sunnypilot.shadow.traffic_signal.detectors import (
    ClassicalSignalDetector,
    SignalCue,
    detect_stop_line_visual,
)
from sunnypilot.shadow.traffic_signal.eval_accuracy import evaluate_predictions, main as eval_main
from sunnypilot.shadow.traffic_signal.replay_runner import main as replay_main
from sunnypilot.shadow.traffic_signal.schema import (
    EvidenceSourceError,
    ObservationRecord,
    write_observations_jsonl,
)
from sunnypilot.shadow.traffic_signal.shadow_pipeline import (
    ShadowConfig,
    TrafficSignalShadowPipeline,
)


def _blank_rgb(w: int = 160, h: int = 120, bg=(105, 112, 120)) -> bytearray:
    buf = bytearray(w * h * 3)
    r0, g0, b0 = bg
    for i in range(0, w * h * 3, 3):
        buf[i], buf[i + 1], buf[i + 2] = r0, g0, b0
    return buf


def _fill_rect(buf: bytearray, w: int, h: int, x0: int, y0: int, x1: int, y1: int, rgb: tuple[int, int, int]) -> None:
    r, g, b = rgb
    for y in range(max(0, y0), min(h, y1)):
        row = y * w
        for x in range(max(0, x0), min(w, x1)):
            off = (row + x) * 3
            buf[off], buf[off + 1], buf[off + 2] = r, g, b


def _fill_disk(buf: bytearray, w: int, h: int, cx: int, cy: int, rad: int, rgb: tuple[int, int, int]) -> None:
    r, g, b = rgb
    r2 = rad * rad
    for y in range(max(0, cy - rad), min(h, cy + rad + 1)):
        dy2 = (y - cy) * (y - cy)
        row = y * w
        for x in range(max(0, cx - rad), min(w, cx + rad + 1)):
            if (x - cx) * (x - cx) + dy2 <= r2:
                off = (row + x) * 3
                buf[off], buf[off + 1], buf[off + 2] = r, g, b


LAMP_RGB = {
    "red": (235, 30, 30),
    "yellow": (240, 200, 20),
    "green": (25, 220, 145),  # Japan blue-green
}


def _make_horizontal_signal_frame(
    lit_colors: tuple[str, ...],
    *,
    x0: int = 62,
    y0: int = 18,
    w: int = 160,
    h: int = 120,
    add_stop_line: bool = False,
    bg=(105, 112, 120),
) -> dict:
    """Render a Japan horizontal 3-lamp signal (left=green, mid=yellow, right=red)."""
    buf = _blank_rgb(w, h, bg=bg)
    # Housing: 36x12 (aspect = 3.0)
    _fill_rect(buf, w, h, x0, y0, x0 + 36, y0 + 12, (28, 30, 32))
    slots = {"green": (x0 + 6, y0 + 6), "yellow": (x0 + 18, y0 + 6), "red": (x0 + 30, y0 + 6)}
    for col in lit_colors:
        cx, cy = slots[col]
        _fill_disk(buf, w, h, cx, cy, 3, LAMP_RGB[col])
    if add_stop_line:
        _fill_rect(buf, w, h, 38, 86, 122, 91, (238, 238, 240))
    return {"width": w, "height": h, "rgb_bytes": bytes(buf), "camera": "roadCameraState"}


def _make_vertical_signal_frame(lit_colors: tuple[str, ...], *, x0: int = 74, y0: int = 14) -> dict:
    """Render a Japan snow-region vertical 3-lamp signal (top=red, mid=yellow, bottom=green)."""
    w, h = 160, 120
    buf = _blank_rgb(w, h)
    # Housing: 12x36 (aspect = 0.333)
    _fill_rect(buf, w, h, x0, y0, x0 + 12, y0 + 36, (28, 30, 32))
    slots = {"red": (x0 + 6, y0 + 6), "yellow": (x0 + 6, y0 + 18), "green": (x0 + 6, y0 + 30)}
    for col in lit_colors:
        cx, cy = slots[col]
        _fill_disk(buf, w, h, cx, cy, 3, LAMP_RGB[col])
    return {"width": w, "height": h, "rgb_bytes": bytes(buf), "camera": "roadCameraState"}


def _make_stop_line_frame() -> dict:
    w, h = 160, 120
    buf = _blank_rgb(w, h, bg=(62, 65, 70))
    _fill_rect(buf, w, h, 38, 86, 122, 91, (236, 236, 238))
    return {"width": w, "height": h, "rgb_bytes": bytes(buf), "camera": "roadCameraState"}


def _make_crosswalk_frame() -> dict:
    w, h = 160, 120
    buf = _blank_rgb(w, h, bg=(62, 65, 70))
    for x in range(34, 126):
        if ((x - 34) // 6) % 2 == 0:
            _fill_rect(buf, w, h, x, 84, x + 1, 92, (235, 236, 238))
    return {"width": w, "height": h, "rgb_bytes": bytes(buf), "camera": "roadCameraState"}


def _valid_model_v2() -> dict:
    return {
        "valid": True,
        "alive": True,
        "laneLineProbs": [0.1, 0.85, 0.88, 0.1],
        "laneLines": [{"y": [-5.0]}, {"y": [-1.7]}, {"y": [1.7]}, {"y": [5.0]}],
    }


def _valid_car_state(v_ego: float = 8.0, standstill: bool = False, gear: str = "drive") -> dict:
    return {
        "valid": True,
        "alive": True,
        "canValid": True,
        "canTimeout": False,
        "vEgo": v_ego,
        "standstill": standstill,
        "gearShifter": gear,
    }


class TestFailClosed(unittest.TestCase):
    """Fail-closed tests: missing, stale, corrupt, or contradictory inputs emit 0 observations & 0 exceptions."""

    def test_fc_01_missing_none_and_bad_timestamps(self):
        pipe = TrafficSignalShadowPipeline(ShadowConfig(min_signal_confirm_frames=1))
        for pkt in (None, [], "bad", {}, {"timestamp_ns": None}, {"timestamp_ns": True}, {"timestamp_ns": 0}, {"timestamp_ns": -10}):
            self.assertEqual(pipe.process_frame(pkt), [])
        self.assertEqual(pipe.counters.observations_emitted, 0)
        self.assertEqual(pipe.counters.exceptions_caught, 0)

    def test_fc_02_non_monotonic_stale_and_future_timestamps(self):
        pipe = TrafficSignalShadowPipeline(ShadowConfig(max_frame_age_ns=500_000_000, min_signal_confirm_frames=1))
        frm = _make_horizontal_signal_frame(("red",))
        self.assertEqual(len(pipe.process_frame({"timestamp_ns": 2_000_000_000, "camera_frame": frm})), 1)
        # Duplicate, backward, stale (>500ms), future (now < ts)
        for pkt in (
            {"timestamp_ns": 2_000_000_000, "camera_frame": frm},
            {"timestamp_ns": 1_500_000_000, "camera_frame": frm},
            {"timestamp_ns": 3_000_000_000, "now_ns": 3_600_000_000, "camera_frame": frm},
            {"timestamp_ns": 4_000_000_000, "now_ns": 3_900_000_000, "camera_frame": frm},
        ):
            self.assertEqual(pipe.process_frame(pkt), [])
        self.assertEqual(pipe.counters.dropped_stale_or_nonmonotonic, 4)

    def test_fc_03_invalid_or_dead_stream_flags(self):
        pipe = TrafficSignalShadowPipeline(ShadowConfig(min_signal_confirm_frames=1))
        frm = _make_horizontal_signal_frame(("green",))
        for idx, pkt in enumerate(
            (
                {"timestamp_ns": 100, "valid": False, "camera_frame": frm},
                {"timestamp_ns": 200, "alive": False, "camera_frame": frm},
                {"timestamp_ns": 300, "camera_frame": frm, "modelV2": {"valid": False}},
                {"timestamp_ns": 400, "camera_frame": frm, "modelV2": {"alive": False}},
                {"timestamp_ns": 500, "camera_frame": None},
            ),
            start=1,
        ):
            self.assertEqual(pipe.process_frame(pkt), [])
        self.assertEqual(pipe.counters.observations_emitted, 0)

    def test_fc_04_contradictory_car_state_blocks_frame(self):
        pipe = TrafficSignalShadowPipeline(ShadowConfig(min_signal_confirm_frames=1))
        frm = _make_horizontal_signal_frame(("red",))
        bad_cars = [
            {**_valid_car_state(v_ego=5.0, standstill=True)},
            {**_valid_car_state(v_ego=3.0, gear="park")},
            {**_valid_car_state(v_ego=2.0, gear="reverse")},
            {**_valid_car_state(), "canValid": False},
            {**_valid_car_state(), "canTimeout": True},
            {**_valid_car_state(), "vEgo": float("nan")},
            {**_valid_car_state(), "standstill": 1},
            "corrupt_car_state",
        ]
        for idx, cs in enumerate(bad_cars, start=1):
            self.assertEqual(pipe.process_frame({"timestamp_ns": idx * 100_000_000, "camera_frame": frm, "carState": cs}), [])
        self.assertEqual(pipe.counters.observations_emitted, 0)
        self.assertEqual(pipe.counters.dropped_contradictory, len(bad_cars))

    def test_fc_05_contradictory_model_v2_lanes_block_stop_line(self):
        pipe = TrafficSignalShadowPipeline(ShadowConfig(min_line_confirm_frames=1))
        frm = _make_stop_line_frame()
        bad_mv2 = {"valid": True, "laneLineProbs": [0.1, 0.9, 0.9, 0.1], "laneLines": [{"y": [-5.0]}, {"y": [2.0]}, {"y": [-2.0]}, {"y": [5.0]}]}
        self.assertEqual(pipe.process_frame({"timestamp_ns": 100_000_000, "camera_frame": frm, "modelV2": bad_mv2}), [])
        self.assertEqual(pipe.counters.observations_emitted, 0)

    def test_fc_06_glare_blackout_and_corrupt_frames_fail_closed(self):
        pipe = TrafficSignalShadowPipeline(ShadowConfig(min_signal_confirm_frames=1, min_line_confirm_frames=1))
        glare = {"width": 160, "height": 120, "rgb_bytes": bytes([252, 252, 252]) * (160 * 120)}
        blackout = {"width": 160, "height": 120, "rgb_bytes": bytes([3, 3, 3]) * (160 * 120)}
        truncated = {"width": 160, "height": 120, "rgb_bytes": b"\x00\x01"}
        for idx, frm in enumerate((glare, blackout, truncated, "bad_img", 99), start=1):
            self.assertEqual(pipe.process_frame({"timestamp_ns": idx * 100_000_000, "camera_frame": frm}), [])
        self.assertEqual(pipe.counters.observations_emitted, 0)
        self.assertEqual(pipe.counters.exceptions_caught, 0)

    def test_fc_07_unframed_red_or_green_blobs_rejected(self):
        """Bare red/green blobs (tail lights / shop signs without dark signal housing) MUST be rejected."""
        det = ClassicalSignalDetector()
        buf = _blank_rgb(160, 120)
        _fill_disk(buf, 160, 120, 40, 30, 5, LAMP_RGB["red"])
        _fill_disk(buf, 160, 120, 110, 30, 5, LAMP_RGB["green"])
        cues, err = det.detect({"width": 160, "height": 120, "rgb_bytes": bytes(buf)})
        self.assertIsNone(err)
        self.assertEqual(cues, [])

    def test_fc_08_crosswalk_zebra_stripes_suppressed(self):
        cues, err = detect_stop_line_visual(_make_crosswalk_frame(), model_v2=_valid_model_v2())
        self.assertIsNone(err)
        self.assertEqual(cues, [])

    def test_fc_09_schema_forbids_sourceless_or_control_records(self):
        with self.assertRaises(EvidenceSourceError):
            ObservationRecord(timestamp_ns=10, kind="trafficSignal", color="red", confidence=0.8, evidence_sources=(), bbox_norm=(0.1, 0.1, 0.2, 0.2))
        with self.assertRaises(EvidenceSourceError):
            ObservationRecord(timestamp_ns=10, kind="trafficSignal", color="purple", confidence=0.8, evidence_sources=("camera:x",), bbox_norm=(0.1, 0.1, 0.2, 0.2))
        with self.assertRaises(EvidenceSourceError):
            ObservationRecord(timestamp_ns=10, kind="trafficSignal", color="red", confidence=math.nan, evidence_sources=("camera:x",), bbox_norm=(0.1, 0.1, 0.2, 0.2))
        with self.assertRaises(EvidenceSourceError):
            ObservationRecord(timestamp_ns=10, kind="trafficSignal", color="red", confidence=0.8, evidence_sources=("camera:x",), bbox_norm=(0.1, 0.1, 0.2, 0.2), control_intervention=True)
        with self.assertRaises(EvidenceSourceError):
            ObservationRecord(timestamp_ns=10, kind="trafficSignal", color="red", confidence=0.8, evidence_sources=("camera:x",), bbox_norm=(0.1, 0.1, 0.2, 0.2), accuracy_status="VERIFIED")

    def test_fc_10_backend_exception_caught_fail_closed(self):
        class CrashingBackend:
            def detect(self, frame, *, camera_name="roadCameraState"):
                raise RuntimeError("simulated_backend_crash")

        pipe = TrafficSignalShadowPipeline(ShadowConfig(min_signal_confirm_frames=1), signal_backend=CrashingBackend())
        out = pipe.process_frame({"timestamp_ns": 100_000_000, "camera_frame": _make_horizontal_signal_frame(("red",))})
        self.assertEqual(out, [])
        self.assertEqual(pipe.counters.observations_emitted, 0)
        self.assertEqual(pipe.counters.exceptions_caught, 1)

    def test_fc_11_evaluator_refuses_accuracy_without_ground_truth(self):
        rep = evaluate_predictions([], [])
        self.assertEqual(rep["accuracy_status"], "UNVERIFIED")
        self.assertEqual(rep["evaluated_frames"], 0)
        self.assertFalse(rep["control_intervention"])


class TestUnitReplayAndEval(unittest.TestCase):
    """Positive detection, temporal confirmation, pluggable backend, replay CLI, and evaluator tests."""

    def test_u_01_horizontal_japan_signal_colors_and_temporal_flicker_guard(self):
        for color in ("green", "yellow", "red"):
            with self.subTest(color=color):
                pipe = TrafficSignalShadowPipeline(ShadowConfig(min_signal_confirm_frames=2), segment_id="seg_h")
                frm = _make_horizontal_signal_frame((color,))
                # Single frame suppressed (LED PWM / transient flicker guard)
                self.assertEqual(pipe.process_frame({"timestamp_ns": 100_000_000, "frame_index": 0, "camera_frame": frm}), [])
                # Second consecutive frame emits confirmed observation
                res = pipe.process_frame({"timestamp_ns": 200_000_000, "frame_index": 1, "camera_frame": frm})
                self.assertEqual(len(res), 1)
                rec = res[0]
                self.assertEqual(rec.kind, "trafficSignal")
                self.assertEqual(rec.color, color)
                self.assertEqual(rec.orientation, "horizontal")
                self.assertFalse(rec.arrow_candidate)
                self.assertFalse(rec.possible_false_positive)
                self.assertEqual(rec.to_dict()["position_zone"], "upper_center")
                self.assertFalse(rec.control_intervention)
                self.assertEqual(rec.accuracy_status, "UNVERIFIED")

    def test_u_02_vertical_snow_region_signal_housing(self):
        for color in ("red", "yellow", "green"):
            with self.subTest(color=color):
                pipe = TrafficSignalShadowPipeline(ShadowConfig(min_signal_confirm_frames=1))
                res = pipe.process_frame({"timestamp_ns": 100_000_000, "camera_frame": _make_vertical_signal_frame((color,))})
                self.assertEqual(len(res), 1)
                self.assertEqual(res[0].color, color)
                self.assertEqual(res[0].orientation, "vertical")
                self.assertFalse(res[0].possible_false_positive)

    def test_u_03_simultaneous_red_and_green_flags_japan_arrow_candidate(self):
        pipe = TrafficSignalShadowPipeline(ShadowConfig(min_signal_confirm_frames=1))
        frm = _make_horizontal_signal_frame(("red", "green"))
        res = pipe.process_frame({"timestamp_ns": 100_000_000, "camera_frame": frm})
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].color, "red")
        self.assertTrue(res[0].arrow_candidate)
        self.assertTrue(res[0].possible_false_positive)
        self.assertIn("simultaneous_red_and_green_possible_arrow_signal", res[0].false_positive_reasons)

    def test_u_04_simultaneous_yellow_and_green_marked_unknown(self):
        pipe = TrafficSignalShadowPipeline(ShadowConfig(min_signal_confirm_frames=1))
        frm = _make_horizontal_signal_frame(("yellow", "green"))
        res = pipe.process_frame({"timestamp_ns": 100_000_000, "camera_frame": frm})
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].color, "unknown")
        self.assertTrue(res[0].possible_false_positive)

    def test_u_05_stop_line_with_and_without_model_v2_lanes(self):
        pipe = TrafficSignalShadowPipeline(ShadowConfig(min_line_confirm_frames=2))
        frm = _make_stop_line_frame()
        self.assertEqual(pipe.process_frame({"timestamp_ns": 100_000_000, "camera_frame": frm, "modelV2": _valid_model_v2()}), [])
        res = pipe.process_frame({"timestamp_ns": 200_000_000, "camera_frame": frm, "modelV2": _valid_model_v2()})
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].kind, "stopLine")
        self.assertIsNone(res[0].color)
        self.assertFalse(res[0].possible_false_positive)
        self.assertEqual(res[0].evidence_sources, ("camera:roadCameraState:horizontal_stop_line", "modelV2:laneLines"))

        pipe2 = TrafficSignalShadowPipeline(ShadowConfig(min_line_confirm_frames=1))
        res2 = pipe2.process_frame({"timestamp_ns": 100_000_000, "camera_frame": frm})
        self.assertEqual(len(res2), 1)
        self.assertTrue(res2[0].possible_false_positive)

    def test_u_06_pil_high_res_downsampling_signal_and_stop_line_together(self):
        try:
            from PIL import Image
        except Exception:
            self.skipTest("Pillow unavailable")
        raw_d = _make_horizontal_signal_frame(("red",), add_stop_line=True, bg=(62, 65, 70))
        img = Image.frombytes("RGB", (160, 120), raw_d["rgb_bytes"]).resize((320, 240), Image.Resampling.NEAREST)
        pipe = TrafficSignalShadowPipeline(ShadowConfig(min_signal_confirm_frames=2, min_line_confirm_frames=2))
        self.assertEqual(pipe.process_frame({"timestamp_ns": 100_000_000, "camera_frame": img, "modelV2": _valid_model_v2()}), [])
        res = pipe.process_frame({"timestamp_ns": 200_000_000, "camera_frame": img, "modelV2": _valid_model_v2()})
        kinds = {r.kind for r in res}
        self.assertEqual(kinds, {"trafficSignal", "stopLine"})
        sig = [r for r in res if r.kind == "trafficSignal"][0]
        self.assertEqual(sig.color, "red")

    def test_u_07_pluggable_backend_interface(self):
        class StubModelBackend:
            def detect(self, frame, *, camera_name="roadCameraState"):
                return (
                    [
                        SignalCue(
                            color="green",
                            confidence=0.88,
                            bbox_norm=(0.40, 0.12, 0.56, 0.22),
                            orientation="horizontal",
                            evidence_sources=(f"model_backend:{camera_name}:stub_v1",),
                        )
                    ],
                    None,
                )

        pipe = TrafficSignalShadowPipeline(ShadowConfig(min_signal_confirm_frames=1), signal_backend=StubModelBackend())
        res = pipe.process_frame({"timestamp_ns": 100_000_000, "camera_frame": _blank_rgb_dict()})
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].color, "green")
        self.assertEqual(res[0].evidence_sources, ("model_backend:roadCameraState:stub_v1",))

    def test_u_08_offline_replay_cli_end_to_end_jsonl(self):
        with tempfile.TemporaryDirectory() as td:
            in_dir = Path(td) / "segs"
            out_dir = Path(td) / "out"
            in_dir.mkdir()
            red_d = _make_horizontal_signal_frame(("red",), add_stop_line=True, bg=(62, 65, 70))
            red_b64 = base64.b64encode(red_d["rgb_bytes"]).decode("ascii")
            seg0 = in_dir / "seg_00.jsonl"
            seg0.write_text(
                "\n".join([
                    json.dumps({"timestamp_ns": 100_000_000, "camera_frame": {"width": 160, "height": 120, "rgb_b64": red_b64}, "modelV2": _valid_model_v2(), "carState": _valid_car_state()}),
                    json.dumps({"timestamp_ns": 200_000_000, "camera_frame": {"width": 160, "height": 120, "rgb_b64": red_b64}, "modelV2": _valid_model_v2(), "carState": _valid_car_state()}),
                ]) + "\n",
                encoding="utf-8",
            )
            seg1 = in_dir / "seg_01.jsonl"
            seg1.write_text("{corrupt_json\n", encoding="utf-8")

            rc = replay_main(["--input", str(in_dir), "--output-dir", str(out_dir)])
            self.assertEqual(rc, 0)
            summary = json.loads((out_dir / "replay_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["segments_completed"], 2)
            self.assertEqual(summary["segments_crashed"], 0)
            self.assertEqual(summary["observations_without_evidence"], 0)
            self.assertEqual(summary["counts_by_kind"]["trafficSignal"]["red"], 1)
            self.assertEqual(summary["counts_by_kind"]["stopLine"]["total"], 1)
            self.assertEqual(summary["accuracy_status"], "UNVERIFIED")
            self.assertFalse(summary["control_intervention"])
            self.assertFalse(summary["installation_authorized"])

    def test_u_09_accuracy_evaluator_metrics_and_critical_red_to_green_confusion(self):
        with tempfile.TemporaryDirectory() as td:
            gt_path = Path(td) / "gt.csv"
            obs_path = Path(td) / "obs.jsonl"
            rep_path = Path(td) / "eval.json"
            gt_path.write_text(
                "segment_id,frame_index,signal_color,position_zone,stop_line_present,condition\n"
                "s0,0,red,upper_center,true,day\n"
                "s0,1,red,upper_center,true,night\n"
                "s0,2,green,upper_center,false,day\n",
                encoding="utf-8",
            )
            recs = [
                ObservationRecord(timestamp_ns=100, kind="trafficSignal", color="red", confidence=0.85, evidence_sources=("camera:r",), bbox_norm=(0.4, 0.1, 0.6, 0.25), segment_id="s0", frame_index=0),
                ObservationRecord(timestamp_ns=100, kind="stopLine", confidence=0.80, evidence_sources=("camera:r",), bbox_norm=(0.2, 0.7, 0.8, 0.75), segment_id="s0", frame_index=0),
                # Simulated critical error: true red predicted as green at night
                ObservationRecord(timestamp_ns=200, kind="trafficSignal", color="green", confidence=0.60, evidence_sources=("camera:r",), bbox_norm=(0.4, 0.1, 0.6, 0.25), segment_id="s0", frame_index=1),
                ObservationRecord(timestamp_ns=300, kind="trafficSignal", color="green", confidence=0.85, evidence_sources=("camera:r",), bbox_norm=(0.4, 0.1, 0.6, 0.25), segment_id="s0", frame_index=2),
            ]
            write_observations_jsonl(obs_path, recs)
            rc = eval_main(["--ground-truth", str(gt_path), "--observations", str(obs_path), "--output", str(rep_path)])
            self.assertEqual(rc, 0)
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
            self.assertEqual(rep["evaluated_frames"], 3)
            self.assertEqual(rep["critical_confusions"]["red_predicted_as_green_count"], 1)
            self.assertAlmostEqual(rep["critical_confusions"]["red_predicted_as_green_rate"], 0.5)
            self.assertEqual(rep["position_zone_accuracy"]["rate"], 1.0)
            self.assertEqual(rep["stop_line"]["tp"], 1)
            self.assertEqual(rep["stop_line"]["fn"], 1)
            self.assertEqual(rep["by_condition"]["night"]["red_to_green"], 1)
            self.assertFalse(rep["control_intervention"])


def _blank_rgb_dict() -> dict:
    return {"width": 160, "height": 120, "rgb_bytes": bytes(_blank_rgb()), "camera": "roadCameraState"}


class TestZeroControlAudit(unittest.TestCase):
    """Static AST audit & manifest freeze invariants."""

    FORBIDDEN = (
        "selfdrive.controls",
        "longitudinal_planner",
        "lateral_planner",
        "carcontrol",
        "pubmaster",
        "common.params",
    )

    def test_audit_01_ast_zero_control_imports_and_invariants(self):
        self.assertTrue(ts_pkg.OBSERVATION_ONLY)
        self.assertFalse(ts_pkg.CONTROL_INTERVENTION)
        self.assertEqual(ts_pkg.ACCURACY_STATUS, "UNVERIFIED")
        pkg_dir = Path(__file__).resolve().parents[1]
        py_files = sorted(pkg_dir.glob("*.py"))
        self.assertGreaterEqual(len(py_files), 6)
        for py_file in py_files:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        for bad in self.FORBIDDEN:
                            self.assertNotIn(bad, a.name.lower(), f"Forbidden import {a.name} in {py_file.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = (node.module or "").lower()
                    for bad in self.FORBIDDEN:
                        self.assertNotIn(bad, mod, f"Forbidden import-from {node.module} in {py_file.name}")
                elif isinstance(node, ast.Attribute):
                    self.assertNotEqual(node.attr, "shouldStop", f"Direct shouldStop access in {py_file.name}")

    def test_audit_02_manifest_freeze_flags_and_zero_control_files(self):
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
        for entry in m["files"]:
            self.assertTrue(entry["path"].startswith("sunnypilot/shadow/traffic_signal/"))
            self.assertTrue(entry["new_file"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
