"""Offline crash-proof replay CLI for FP-ITEM11-BICYCLE-SHADOW (A1, A2, A6).

Replays .rlog/.qlog/.zst/.bz2 (via openpilot LogReader) or .jsonl fixtures,
outputting observations.jsonl + replay_summary.json with:
- A1 completion/crash accounting
- A2 raw sample & raw episode counts (for direct reconciliation against Buddy's
  leadOne 8,087 / 211 and leadTwo 5,663 / 99 baseline) AND >=0.5 s sustained counts
- A6 slot-wise & distance-bucket (<20m / <10m / <5m) counts, 0 sourceless records,
  0 records claiming "bicycle".
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Iterable

from .observer import LowSpeedCloseLeadProxyObserver, ProxyConfig
from .schema import ProxyEpisodeObservation, write_observations_jsonl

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
            yield obj if isinstance(obj, dict) else {"_malformed_line": idx}


def _capnp_lead(lead: Any) -> dict[str, Any]:
    return {
        "status": bool(_safe_attr(lead, "status", False)),
        "dRel": _safe_attr(lead, "dRel"),
        "vLead": _safe_attr(lead, "vLead"),
        "modelProb": _safe_attr(lead, "modelProb", 0.0),
        "radarTrackId": _safe_attr(lead, "radarTrackId"),
    }


def _iter_openpilot_rlog(path: Path) -> Iterable[dict[str, Any]]:
    try:
        from openpilot.tools.lib.logreader import LogReader  # type: ignore
    except Exception as exc:
        raise RuntimeError("openpilot.tools.lib.logreader.LogReader is unavailable in this environment.") from exc

    lr = LogReader(str(path))
    latest_car = None
    latest_mv2 = None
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
            }
        elif which == "modelV2":
            mv2 = _safe_attr(msg, "modelV2")
            latest_mv2 = {
                "valid": bool(_safe_attr(msg, "valid", True)),
                "leadsV3": list(_safe_attr(mv2, "leadsV3") or []),
            }
        elif which == "radarState":
            rs = _safe_attr(msg, "radarState")
            yield {
                "timestamp_ns": ts_ns,
                "carState": latest_car,
                "modelV2": latest_mv2,
                "radarState": {
                    "valid": bool(_safe_attr(msg, "valid", True)),
                    "leadOne": _capnp_lead(_safe_attr(rs, "leadOne")),
                    "leadTwo": _capnp_lead(_safe_attr(rs, "leadTwo")),
                },
            }


def replay_batch(
    segment_paths: Iterable[str | Path],
    *,
    output_dir: str | Path | None = None,
    config: ProxyConfig | None = None,
) -> dict[str, Any]:
    paths = [Path(p) for p in segment_paths]
    all_records: list[ProxyEpisodeObservation] = []
    seg_reports = []
    raw_totals = {
        "leadOne_samples": 0,
        "leadTwo_samples": 0,
        "leadOne_raw_episodes": 0,
        "leadTwo_raw_episodes": 0,
        "duplicate_track_frames": 0,
    }

    for p in paths:
        seg_id = f"{p.parent.name}/{p.name}" if p.parent.name else p.name
        obs = LowSpeedCloseLeadProxyObserver(config=config, segment_id=seg_id)
        seg_recs: list[ProxyEpisodeObservation] = []
        try:
            packets = _iter_jsonl(p) if p.suffix.lower() == ".jsonl" else _iter_openpilot_rlog(p)
            for pkt in packets:
                emitted = obs.process_frame(pkt)
                if emitted:
                    seg_recs.extend(emitted)
            seg_recs.extend(obs.flush("segment_end"))
            all_records.extend(seg_recs)
            raw_totals["leadOne_samples"] += obs.counters.raw_matching_samples_leadOne
            raw_totals["leadTwo_samples"] += obs.counters.raw_matching_samples_leadTwo
            raw_totals["leadOne_raw_episodes"] += obs.counters.raw_episodes_leadOne
            raw_totals["leadTwo_raw_episodes"] += obs.counters.raw_episodes_leadTwo
            raw_totals["duplicate_track_frames"] += obs.counters.duplicate_track_frames
            seg_reports.append({
                "segment_id": seg_id,
                "completed": True,
                "crashed": False,
                "sustained_observations": len(seg_recs),
                "counters": obs.counters.to_dict(),
            })
        except Exception as exc:
            seg_reports.append({
                "segment_id": seg_id,
                "completed": False,
                "crashed": True,
                "sustained_observations": len(seg_recs),
                "note": f"{type(exc).__name__}: {exc}",
                "counters": obs.counters.to_dict(),
            })

    def _slot_summary(slot: str) -> dict[str, int]:
        rs = [r for r in all_records if r.slot == slot]
        return {
            "total_sustained_ge_0p5s": len(rs),
            "under_20m": sum(1 for r in rs if r.under_20m),
            "under_10m": sum(1 for r in rs if r.under_10m),
            "under_5m": sum(1 for r in rs if r.under_5m),
            "duplicate_track_flagged": sum(1 for r in rs if r.duplicate_track_across_slots),
        }

    bicycle_claimed = sum(1 for r in all_records if "bicycle" in r.kind.lower())
    summary = {
        "schema_version": "fp-item11-lowspeed-close-lead-proxy-v1",
        "accuracy_status": "UNVERIFIED",
        "claims_bicycle_detection": False,
        "control_intervention": False,
        "installation_authorized": False,
        "deployment_accepted": False,
        "segments_total": len(paths),
        "segments_completed": sum(1 for r in seg_reports if r["completed"]),
        "segments_crashed": sum(1 for r in seg_reports if r["crashed"]),
        "observations_total": len(all_records),
        "observations_without_evidence": sum(1 for r in all_records if not r.evidence_sources),
        "observations_claiming_bicycle": bicycle_claimed,
        "a2_raw_reconciliation": raw_totals,
        "counts_by_slot": {
            "leadOne": _slot_summary("leadOne"),
            "leadTwo": _slot_summary("leadTwo"),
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
    parser = argparse.ArgumentParser(description="FP-ITEM11-BICYCLE-SHADOW offline proxy replay runner.")
    parser.add_argument("--input", required=True)
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args(argv)
    segs = discover_segments(args.input)
    if not segs:
        print(json.dumps({"error": "no_supported_segments_found"}))
        return 2
    s = replay_batch(segs, output_dir=args.output_dir)
    print(json.dumps({
        "segments_completed": f"{s['segments_completed']}/{s['segments_total']}",
        "segments_crashed": s["segments_crashed"],
        "observations_total": s["observations_total"],
        "observations_without_evidence": s["observations_without_evidence"],
        "observations_claiming_bicycle": s["observations_claiming_bicycle"],
        "a2_raw_reconciliation": s["a2_raw_reconciliation"],
        "counts_by_slot": s["counts_by_slot"],
        "accuracy_status": s["accuracy_status"],
    }, indent=2))
    return 0 if s["segments_crashed"] == 0 and s["segments_completed"] == s["segments_total"] else 1


if __name__ == "__main__":
    sys.exit(main())
