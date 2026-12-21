"""Offline crash-proof replay CLI for FP-ITEM10-WRONGWAY-SHADOW (A1 & A6).

Supports openpilot LogReader (.rlog/.qlog/.zst/.bz2) and pure-stdlib .jsonl fixtures.
Requires an offline OSM oneway reference JSON (--osm-ref).
Outputs observations.jsonl + replay_summary.json (including reference coverage ratio,
observations_without_evidence == 0, observations_without_way_id == 0).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Iterable

from .observer import WrongWayConfig, WrongWayShadowObserver
from .osm_reference import OnewayReferenceIndex
from .schema import WrongWayObservation, write_observations_jsonl

SUPPORTED_RLOG_SUFFIXES = (".rlog", ".rlog.zst", ".rlog.bz2", ".qlog", ".qlog.zst", ".qlog.bz2")


def _is_rlog(path: Path) -> bool:
    n = path.name.lower()
    return any(n.endswith(s) for s in SUPPORTED_RLOG_SUFFIXES)


def discover_segments(input_path: str | Path) -> list[Path]:
    root = Path(input_path)
    if root.is_file():
        return [root]
    if not root.is_dir():
        return []
    return [p for p in sorted(root.rglob("*")) if p.is_file() and (p.suffix.lower() == ".jsonl" or _is_rlog(p))]


def _safe_attr(obj: Any, name: str, default: Any = None) -> Any:
    try:
        return getattr(obj, name)
    except Exception:
        return default


def _iter_jsonl(path: Path) -> Iterable[dict[str, Any]]:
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
                yield obj
            else:
                yield {"_malformed_line": idx}


def _iter_openpilot_rlog(path: Path) -> Iterable[dict[str, Any]]:
    try:
        from openpilot.tools.lib.logreader import LogReader  # type: ignore
    except Exception as exc:
        raise RuntimeError("openpilot.tools.lib.logreader.LogReader is unavailable in this environment.") from exc

    lr = LogReader(str(path))
    latest_car = None
    latest_gps = None
    latest_kalman = None
    idx = 0
    for msg in lr:
        which = msg.which()
        ts_ns = int(_safe_attr(msg, "logMonoTime", 0) or 0)
        if which == "carState":
            cs = _safe_attr(msg, "carState")
            latest_car = {
                "valid": bool(_safe_attr(msg, "valid", True)),
                "vEgo": _safe_attr(cs, "vEgo"),
                "standstill": _safe_attr(cs, "standstill"),
                "canValid": _safe_attr(cs, "canValid"),
                "canTimeout": _safe_attr(cs, "canTimeout"),
                "gearShifter": str(_safe_attr(cs, "gearShifter")) if _safe_attr(cs, "gearShifter") is not None else None,
            }
        elif which == "gpsLocationExternal":
            g = _safe_attr(msg, "gpsLocationExternal")
            latest_gps = {
                "valid": bool(_safe_attr(msg, "valid", True)),
                "hasFix": _safe_attr(g, "hasFix"),
                "latitude": _safe_attr(g, "latitude"),
                "longitude": _safe_attr(g, "longitude"),
                "bearingDeg": _safe_attr(g, "bearingDeg"),
            }
            yield {
                "timestamp_ns": ts_ns,
                "frame_index": idx,
                "carState": latest_car,
                "gpsLocationExternal": latest_gps,
                "liveLocationKalman": latest_kalman,
            }
            idx += 1
        elif which == "liveLocationKalman":
            k = _safe_attr(msg, "liveLocationKalman")
            pg = _safe_attr(k, "positionGeodetic")
            vn = _safe_attr(k, "velocityNED")
            ori = _safe_attr(k, "calibratedOrientationNED")
            latest_kalman = {
                "valid": bool(_safe_attr(msg, "valid", True)),
                "status": str(_safe_attr(k, "status", "valid")),
                "gpsOK": _safe_attr(k, "gpsOK"),
                "positionGeodetic": {"value": list(_safe_attr(pg, "value") or [])} if pg is not None else None,
                "velocityNED": {"value": list(_safe_attr(vn, "value") or [])} if vn is not None else None,
                "calibratedOrientationNED": {"value": list(_safe_attr(ori, "value") or [])} if ori is not None else None,
            }
            yield {
                "timestamp_ns": ts_ns,
                "frame_index": idx,
                "carState": latest_car,
                "gpsLocationExternal": latest_gps,
                "liveLocationKalman": latest_kalman,
            }
            idx += 1


def replay_batch(
    segment_paths: Iterable[str | Path],
    reference: OnewayReferenceIndex,
    *,
    output_dir: str | Path | None = None,
    config: WrongWayConfig | None = None,
) -> dict[str, Any]:
    paths = [Path(p) for p in segment_paths]
    all_records: list[WrongWayObservation] = []
    seg_reports = []
    total_valid_pose = 0
    total_matched = 0

    for p in paths:
        seg_id = f"{p.parent.name}/{p.name}" if p.parent.name else p.name
        obs = WrongWayShadowObserver(reference=reference, config=config, segment_id=seg_id)
        seg_recs: list[WrongWayObservation] = []
        try:
            packets = _iter_jsonl(p) if p.suffix.lower() == ".jsonl" else _iter_openpilot_rlog(p)
            for pkt in packets:
                emitted = obs.process_frame(pkt)
                if emitted:
                    seg_recs.extend(emitted)
            all_records.extend(seg_recs)
            total_valid_pose += obs.counters.frames_with_valid_pose
            total_matched += obs.counters.frames_matched_to_reference
            seg_reports.append({
                "segment_id": seg_id,
                "completed": True,
                "crashed": False,
                "observations": len(seg_recs),
                "counters": obs.counters.to_dict(),
            })
        except Exception as exc:
            seg_reports.append({
                "segment_id": seg_id,
                "completed": False,
                "crashed": True,
                "observations": len(seg_recs),
                "note": f"{type(exc).__name__}: {exc}",
                "counters": obs.counters.to_dict(),
            })

    coverage_ratio = round(total_matched / float(total_valid_pose), 4) if total_valid_pose > 0 else 0.0
    summary = {
        "schema_version": "fp-item10-wrongway-shadow-v1",
        "accuracy_status": "UNVERIFIED",
        "control_intervention": False,
        "driver_warning": False,
        "installation_authorized": False,
        "deployment_accepted": False,
        "reference_metadata": reference.metadata,
        "segments_total": len(paths),
        "segments_completed": sum(1 for r in seg_reports if r["completed"]),
        "segments_crashed": sum(1 for r in seg_reports if r["crashed"]),
        "observations_total": len(all_records),
        "observations_without_evidence": sum(1 for r in all_records if not r.evidence_sources),
        "observations_without_way_id": sum(1 for r in all_records if not r.osm_way_id),
        "reference_coverage": {
            "frames_with_valid_pose": total_valid_pose,
            "frames_matched_to_oneway_ref": total_matched,
            "coverage_ratio": coverage_ratio,
        },
        "segments": seg_reports,
    }

    if output_dir is not None:
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        write_observations_jsonl(out / "observations.jsonl", all_records)
        (out / "replay_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FP-ITEM10-WRONGWAY-SHADOW offline replay runner.")
    parser.add_argument("--input", required=True, help="Directory or file with .rlog/.qlog/.jsonl segments")
    parser.add_argument("--osm-ref", required=True, help="Offline OSM oneway reference JSON file")
    parser.add_argument("--output-dir", required=True, help="Output directory")
    args = parser.parse_args(argv)

    segs = discover_segments(args.input)
    if not segs:
        print(json.dumps({"error": "no_supported_segments_found"}))
        return 2
    ref = OnewayReferenceIndex.from_json_file(args.osm_ref)
    summary = replay_batch(segs, ref, output_dir=args.output_dir)
    print(json.dumps({
        "segments_completed": f"{summary['segments_completed']}/{summary['segments_total']}",
        "segments_crashed": summary["segments_crashed"],
        "observations_total": summary["observations_total"],
        "observations_without_evidence": summary["observations_without_evidence"],
        "observations_without_way_id": summary["observations_without_way_id"],
        "reference_coverage": summary["reference_coverage"],
        "accuracy_status": summary["accuracy_status"],
    }, indent=2))
    return 0 if summary["segments_crashed"] == 0 and summary["segments_completed"] == summary["segments_total"] else 1


if __name__ == "__main__":
    sys.exit(main())
