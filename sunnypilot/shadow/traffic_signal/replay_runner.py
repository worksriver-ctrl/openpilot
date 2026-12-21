"""Offline crash-proof replay CLI for FP-TRAFFIC-SIGNAL-SHADOW.

Supports:
1. Openpilot log segments (.rlog/.qlog/.zst/.bz2) via LogReader + optional
   frame_loader callback (for decoded fcamera/ecamera/qcamera frames on Buddy/Task host).
2. Pure-stdlib JSONL segment fixtures (with inline base64 RGB or image file paths).

Writes ONLY observations.jsonl + replay_summary.json. Zero control intervention.
"""

from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path
import sys
from typing import Any, Callable, Iterable

from .schema import ObservationRecord, SegmentReport, write_observations_jsonl
from .shadow_pipeline import ShadowConfig, TrafficSignalShadowPipeline

try:
    from PIL import Image as _PILImage
except Exception:  # pragma: no cover
    _PILImage = None

SUPPORTED_RLOG_SUFFIXES = (".rlog", ".rlog.zst", ".rlog.bz2", ".qlog", ".qlog.zst", ".qlog.bz2")


def _is_rlog_path(path: Path) -> bool:
    name = path.name.lower()
    return any(name.endswith(s) for s in SUPPORTED_RLOG_SUFFIXES)


def discover_segments(input_path: str | Path) -> list[Path]:
    root = Path(input_path)
    if root.is_file():
        return [root]
    if not root.is_dir():
        return []
    found: list[Path] = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and (p.suffix.lower() == ".jsonl" or _is_rlog_path(p)):
            found.append(p)
    return found


def _resolve_jsonl_frame(obj: dict[str, Any], base_dir: Path) -> Any:
    cf = obj.get("camera_frame")
    if isinstance(cf, dict) and isinstance(cf.get("rgb_b64"), str):
        try:
            raw = base64.b64decode(cf["rgb_b64"].encode("ascii"), validate=True)
            return {
                "width": cf.get("width"),
                "height": cf.get("height"),
                "rgb_bytes": raw,
                "camera": cf.get("camera") or obj.get("camera") or "roadCameraState",
            }
        except Exception:
            return "corrupt_base64_frame"
    img_path = obj.get("image_path")
    if isinstance(img_path, str) and img_path.strip() and _PILImage is not None:
        p = Path(img_path)
        if not p.is_absolute():
            p = base_dir / p
        try:
            with _PILImage.open(p) as im:
                return im.convert("RGB")
        except Exception:
            return "unreadable_image_path"
    return cf


def _iter_jsonl_packets(path: Path) -> Iterable[dict[str, Any]]:
    base_dir = path.parent
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for idx, line in enumerate(fh):
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except Exception:
                yield {"_malformed_line": idx}
                continue
            if isinstance(obj, dict):
                obj.setdefault("frame_index", idx)
                obj["camera_frame"] = _resolve_jsonl_frame(obj, base_dir)
                yield obj
            else:
                yield {"_malformed_line": idx}


def _safe_attr(obj: Any, name: str, default: Any = None) -> Any:
    try:
        return getattr(obj, name)
    except Exception:
        return default


def _iter_openpilot_rlog_packets(
    path: Path,
    *,
    frame_loader: Callable[[Path, int], Any] | None = None,
) -> Iterable[dict[str, Any]]:
    try:
        from openpilot.tools.lib.logreader import LogReader  # type: ignore
    except Exception as exc:
        raise RuntimeError(
            "openpilot.tools.lib.logreader.LogReader is unavailable in this environment."
        ) from exc

    lr = LogReader(str(path))
    latest_car: dict[str, Any] | None = None
    latest_model: dict[str, Any] | None = None
    frame_idx = 0

    for msg in lr:
        which = msg.which()
        ts_ns = int(_safe_attr(msg, "logMonoTime", 0) or 0)
        if which == "carState":
            cs = _safe_attr(msg, "carState")
            gear = _safe_attr(cs, "gearShifter")
            latest_car = {
                "valid": bool(_safe_attr(msg, "valid", True)),
                "vEgo": _safe_attr(cs, "vEgo"),
                "standstill": _safe_attr(cs, "standstill"),
                "canValid": _safe_attr(cs, "canValid"),
                "canTimeout": _safe_attr(cs, "canTimeout"),
                "gearShifter": str(gear) if gear is not None else None,
            }
        elif which == "modelV2":
            mv2 = _safe_attr(msg, "modelV2")
            lines = [{"y": list(_safe_attr(ln, "y") or [])} for ln in (_safe_attr(mv2, "laneLines") or [])]
            latest_model = {
                "valid": bool(_safe_attr(msg, "valid", True)),
                "laneLines": lines,
                "laneLineProbs": list(_safe_attr(mv2, "laneLineProbs") or []),
            }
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
                "camera": "roadCameraState",
                "carState": latest_car,
                "modelV2": latest_model,
                "camera_frame": cam_frame,
            }
            frame_idx += 1


def replay_segment(
    segment_path: str | Path,
    *,
    config: ShadowConfig | None = None,
    frame_loader: Callable[[Path, int], Any] | None = None,
) -> tuple[SegmentReport, list[ObservationRecord]]:
    p = Path(segment_path)
    seg_id = f"{p.parent.name}/{p.name}" if p.parent.name else p.name
    pipe = TrafficSignalShadowPipeline(config=config, segment_id=seg_id)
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
                    counters=pipe.counters.to_dict(),
                    note="unsupported_segment_format",
                ),
                [],
            )
        for pkt in packets:
            obs = pipe.process_frame(pkt)
            if obs:
                records.extend(obs)
        without_ev = sum(1 for r in records if not r.evidence_sources)
        return (
            SegmentReport(
                segment_id=seg_id,
                completed=True,
                crashed=False,
                counters=pipe.counters.to_dict(),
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
                counters=pipe.counters.to_dict(),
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
    paths = [Path(p) for p in segment_paths]
    reports: list[SegmentReport] = []
    all_records: list[ObservationRecord] = []
    for p in paths:
        rep, recs = replay_segment(p, config=config, frame_loader=frame_loader)
        reports.append(rep)
        all_records.extend(recs)

    sigs = [r for r in all_records if r.kind == "trafficSignal"]
    lines = [r for r in all_records if r.kind == "stopLine"]
    summary = {
        "schema_version": "fp-traffic-signal-shadow-v1",
        "accuracy_status": "UNVERIFIED",
        "control_intervention": False,
        "installation_authorized": False,
        "deployment_accepted": False,
        "segments_total": len(paths),
        "segments_completed": sum(1 for r in reports if r.completed),
        "segments_crashed": sum(1 for r in reports if r.crashed),
        "observations_total": len(all_records),
        "observations_without_evidence": sum(1 for r in all_records if not r.evidence_sources),
        "counts_by_kind": {
            "trafficSignal": {
                "total": len(sigs),
                "red": sum(1 for r in sigs if r.color == "red"),
                "yellow": sum(1 for r in sigs if r.color == "yellow"),
                "green": sum(1 for r in sigs if r.color == "green"),
                "unknown": sum(1 for r in sigs if r.color == "unknown"),
                "arrow_candidates": sum(1 for r in sigs if r.arrow_candidate),
                "possible_false_positive": sum(1 for r in sigs if r.possible_false_positive),
            },
            "stopLine": {
                "total": len(lines),
                "standard": sum(1 for r in lines if not r.possible_false_positive),
                "possible_false_positive": sum(1 for r in lines if r.possible_false_positive),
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
        description="FP-TRAFFIC-SIGNAL-SHADOW offline observation-only replay runner (zero control)."
    )
    parser.add_argument("--input", required=True, help="Directory or file containing .rlog/.qlog/.jsonl segments")
    parser.add_argument("--output-dir", required=True, help="Output directory for observations.jsonl & replay_summary.json")
    parser.add_argument("--min-signal-confirm", type=int, default=2)
    parser.add_argument("--min-line-confirm", type=int, default=2)
    args = parser.parse_args(argv)

    segments = discover_segments(args.input)
    if not segments:
        print(json.dumps({"error": "no_supported_segments_found", "input": args.input}))
        return 2

    cfg = ShadowConfig(
        min_signal_confirm_frames=max(1, args.min_signal_confirm),
        min_line_confirm_frames=max(1, args.min_line_confirm),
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
