"""Offline crash-proof replay CLI for FP-ITEM9-STOPSIGN-SHADOW (A1 & A5).

Supports two offline input formats without ever touching live device state:
1. Openpilot / Sunnypilot log segments (.rlog, .rlog.zst, .rlog.bz2, .qlog,
   .qlog.zst, .qlog.bz2) via openpilot.tools.lib.logreader.LogReader when run
   in an environment with openpilot/pycapnp installed (e.g., Buddy/Task host).
2. Pure-stdlib JSONL segment files (*.jsonl) for PC-isolated testing and
   pre-extracted feature replay.

STRICT INVARIANTS:
- Read-only input access; outputs ONLY shadow JSONL observations + summary JSON.
- Crash-proof per-segment isolation: a corrupt segment is logged as failed/handled
  without aborting remaining segments, while valid segments complete 100%.
- Never claims accuracy (always writes accuracy_status="UNVERIFIED").
- Never emits an observation without explicit evidence_sources.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Callable, Iterable

from .observer import ShadowConfig, StopSignShadowObserver
from .schema import ObservationRecord, SegmentReport, write_observations_jsonl

SUPPORTED_RLOG_SUFFIXES = (".rlog", ".rlog.zst", ".rlog.bz2", ".qlog", ".qlog.zst", ".qlog.bz2")


def _is_rlog_path(path: Path) -> bool:
    name = path.name.lower()
    return any(name.endswith(suf) for suf in SUPPORTED_RLOG_SUFFIXES)


def discover_segments(input_path: str | Path) -> list[Path]:
    """Discover offline segment files (.jsonl, .rlog*, .qlog*) deterministically."""
    root = Path(input_path)
    if root.is_file():
        return [root]
    if not root.is_dir():
        return []
    found: list[Path] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if p.suffix.lower() == ".jsonl" or _is_rlog_path(p):
            found.append(p)
    return found


def _iter_jsonl_packets(path: Path) -> Iterable[dict[str, Any]]:
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for idx, line in enumerate(fh):
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except Exception:
                # Pass malformed sentinel so observer counts it fail-closed without crashing
                yield {"_malformed_line": idx}
                continue
            if isinstance(obj, dict):
                obj.setdefault("frame_index", idx)
                yield obj
            else:
                yield {"_malformed_line": idx}


def _safe_attr(obj: Any, name: str, default: Any = None) -> Any:
    try:
        return getattr(obj, name)
    except Exception:
        return default


def _capnp_car_state_to_dict(msg: Any) -> dict[str, Any]:
    cs = _safe_attr(msg, "carState")
    gear = _safe_attr(cs, "gearShifter")
    return {
        "valid": bool(_safe_attr(msg, "valid", True)),
        "vEgo": _safe_attr(cs, "vEgo"),
        "standstill": _safe_attr(cs, "standstill"),
        "canValid": _safe_attr(cs, "canValid"),
        "canTimeout": _safe_attr(cs, "canTimeout"),
        "gearShifter": str(gear) if gear is not None else None,
    }


def _capnp_model_v2_to_dict(msg: Any) -> dict[str, Any]:
    mv2 = _safe_attr(msg, "modelV2")
    lane_lines = []
    raw_lines = _safe_attr(mv2, "laneLines") or []
    for ln in raw_lines:
        ys = _safe_attr(ln, "y")
        lane_lines.append({"y": list(ys) if ys is not None else []})
    raw_probs = _safe_attr(mv2, "laneLineProbs")
    return {
        "valid": bool(_safe_attr(msg, "valid", True)),
        "laneLines": lane_lines,
        "laneLineProbs": list(raw_probs) if raw_probs is not None else [],
    }


def _capnp_live_map_to_dict(msg: Any) -> dict[str, Any]:
    lm = _safe_attr(msg, "liveMapDataSP")
    out: dict[str, Any] = {
        "valid": bool(_safe_attr(msg, "valid", True)),
        "dataValid": _safe_attr(lm, "dataValid", True),
    }
    # Optional fields if present in custom/future map schemas; absent fields remain None (fail-closed)
    for field_name in (
        "highwayStop",
        "osmHighwayTag",
        "nextStopSignDistance",
        "stopDistanceM",
        "stopHeadingDiffDeg",
        "stopDirectionConfirmed",
        "stopNodeId",
    ):
        val = _safe_attr(lm, field_name, None)
        if val is not None:
            out[field_name] = val
    return out


def _iter_openpilot_rlog_packets(
    path: Path,
    *,
    frame_loader: Callable[[Path, int], Any] | None = None,
) -> Iterable[dict[str, Any]]:
    """Stream normalized read-only packets from an openpilot rlog/qlog via LogReader."""
    try:
        from openpilot.tools.lib.logreader import LogReader  # type: ignore
    except Exception as exc:
        raise RuntimeError(
            "openpilot.tools.lib.logreader.LogReader is unavailable in this Python environment "
            "(install/run inside the openpilot environment to replay .rlog/.qlog files)."
        ) from exc

    lr = LogReader(str(path))
    latest_car: dict[str, Any] | None = None
    latest_model: dict[str, Any] | None = None
    latest_map: dict[str, Any] | None = None
    frame_idx = 0

    for msg in lr:
        which = msg.which()
        ts_ns = int(_safe_attr(msg, "logMonoTime", 0) or 0)
        if which == "carState":
            latest_car = _capnp_car_state_to_dict(msg)
        elif which == "modelV2":
            latest_model = _capnp_model_v2_to_dict(msg)
        elif which == "liveMapDataSP":
            latest_map = _capnp_live_map_to_dict(msg)
            yield {
                "timestamp_ns": ts_ns,
                "frame_index": frame_idx,
                "carState": latest_car,
                "modelV2": latest_model,
                "liveMapDataSP": latest_map,
            }
            frame_idx += 1
        elif which == "roadCameraState":
            cam_frame = None
            if frame_loader is not None:
                try:
                    cam_frame = frame_loader(path, frame_idx)
                except Exception:
                    cam_frame = None
            yield {
                "timestamp_ns": ts_ns,
                "frame_index": frame_idx,
                "carState": latest_car,
                "modelV2": latest_model,
                "liveMapDataSP": latest_map,
                "camera_frame": cam_frame,
            }
            frame_idx += 1


def replay_segment(
    segment_path: str | Path,
    *,
    config: ShadowConfig | None = None,
    frame_loader: Callable[[Path, int], Any] | None = None,
) -> tuple[SegmentReport, list[ObservationRecord]]:
    """Replay one segment file offline, isolated against exceptions."""
    p = Path(segment_path)
    seg_id = p.parent.name + "/" + p.name if p.parent.name else p.name
    observer = StopSignShadowObserver(config=config, segment_id=seg_id)
    records: list[ObservationRecord] = []

    try:
        if p.suffix.lower() == ".jsonl":
            packets = _iter_jsonl_packets(p)
        elif _is_rlog_path(p):
            packets = _iter_openpilot_rlog_packets(p, frame_loader=frame_loader)
        else:
            return (
                SegmentReport(
                    segment_id=seg_id,
                    completed=False,
                    crashed=False,
                    counters=observer.counters.to_dict(),
                    note="unsupported_segment_format",
                ),
                [],
            )

        for pkt in packets:
            obs = observer.process_frame(pkt)
            if obs:
                records.extend(obs)

        without_ev = sum(1 for r in records if not r.evidence_sources)
        return (
            SegmentReport(
                segment_id=seg_id,
                completed=True,
                crashed=False,
                counters=observer.counters.to_dict(),
                observations_without_evidence=without_ev,
            ),
            records,
        )
    except Exception as exc:
        return (
            SegmentReport(
                segment_id=seg_id,
                completed=False,
                crashed=True,
                counters=observer.counters.to_dict(),
                note=f"{type(exc).__name__}: {exc}",
            ),
            records,
        )


def replay_batch(
    segment_paths: Iterable[str | Path],
    *,
    output_dir: str | Path | None = None,
    config: ShadowConfig | None = None,
    frame_loader: Callable[[Path, int], Any] | None = None,
) -> dict[str, Any]:
    """Replay a batch of segments and build the A1/A5 summary report."""
    paths = [Path(p) for p in segment_paths]
    reports: list[SegmentReport] = []
    all_records: list[ObservationRecord] = []

    for p in paths:
        rep, recs = replay_segment(p, config=config, frame_loader=frame_loader)
        reports.append(rep)
        all_records.extend(recs)

    completed_cnt = sum(1 for r in reports if r.completed)
    crashed_cnt = sum(1 for r in reports if r.crashed)
    stop_sign_total = sum(1 for r in all_records if r.kind == "stopSign")
    stop_sign_fp = sum(1 for r in all_records if r.kind == "stopSign" and r.possible_false_positive)
    stop_line_total = sum(1 for r in all_records if r.kind == "stopLine")
    stop_line_fp = sum(1 for r in all_records if r.kind == "stopLine" and r.possible_false_positive)
    without_ev = sum(1 for r in all_records if not r.evidence_sources)

    summary = {
        "schema_version": "fp-item9-stop-shadow-v1",
        "accuracy_status": "UNVERIFIED",
        "control_intervention": False,
        "installation_authorized": False,
        "deployment_accepted": False,
        "segments_total": len(paths),
        "segments_completed": completed_cnt,
        "segments_crashed": crashed_cnt,
        "observations_total": len(all_records),
        "observations_without_evidence": without_ev,
        "counts_by_kind": {
            "stopSign": {
                "total": stop_sign_total,
                "standard": stop_sign_total - stop_sign_fp,
                "possible_false_positive": stop_sign_fp,
            },
            "stopLine": {
                "total": stop_line_total,
                "standard": stop_line_total - stop_line_fp,
                "possible_false_positive": stop_line_fp,
            },
        },
        "segments": [r.to_dict() for r in reports],
    }

    if output_dir is not None:
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        write_observations_jsonl(out_dir / "observations.jsonl", all_records)
        (out_dir / "replay_summary.json").write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="FP-ITEM9-STOPSIGN-SHADOW offline observation-only replay runner (zero control)."
    )
    parser.add_argument("--input", required=True, help="Directory or file containing .rlog/.qlog/.jsonl segments")
    parser.add_argument("--output-dir", required=True, help="Output directory for observations.jsonl & replay_summary.json")
    parser.add_argument("--min-visual-confirm", type=int, default=2, help="Consecutive visual frames required (default: 2)")
    parser.add_argument("--max-osm-distance-m", type=float, default=65.0, help="Max OSM stop-sign lookahead distance in meters")
    args = parser.parse_args(argv)

    segments = discover_segments(args.input)
    if not segments:
        print(json.dumps({"error": "no_supported_segments_found", "input": args.input}))
        return 2

    cfg = ShadowConfig(
        min_visual_confirm_frames=max(1, args.min_visual_confirm),
        max_osm_distance_m=max(1.0, args.max_osm_distance_m),
    )
    summary = replay_batch(segments, output_dir=args.output_dir, config=cfg)
    print(
        json.dumps(
            {
                "segments_completed": f"{summary['segments_completed']}/{summary['segments_total']}",
                "segments_crashed": summary["segments_crashed"],
                "observations_total": summary["observations_total"],
                "observations_without_evidence": summary["observations_without_evidence"],
                "counts_by_kind": summary["counts_by_kind"],
                "accuracy_status": summary["accuracy_status"],
                "control_intervention": summary["control_intervention"],
            },
            indent=2,
        )
    )
    return 0 if summary["segments_crashed"] == 0 and summary["segments_completed"] == summary["segments_total"] else 1


if __name__ == "__main__":
    sys.exit(main())
