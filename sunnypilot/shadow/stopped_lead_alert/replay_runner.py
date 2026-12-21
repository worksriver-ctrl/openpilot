"""Offline crash-proof replay CLI for FP-ITEM12-LEADALERT-SHADOW (A1, A2, A6).

Simultaneously evaluates:
- Primary definition (dRel <= 50 m, vEgo >= 2.78 m/s — baseline: 23 episodes)
- Sensitivity 1 (dRel <= 30 m — baseline: 21 episodes)
- Sensitivity 2 (vEgo >= 20 km/h — baseline: 14 episodes)
in one pass over .rlog/.qlog/.zst/.bz2 (via openpilot LogReader) or .jsonl fixtures.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Iterable

from .detector import (
    PRIMARY_CONFIG,
    SENSITIVITY_DREL_30M_CONFIG,
    SENSITIVITY_VEGO_20KPH_CONFIG,
    StoppedLeadShadowDetector,
)
from .schema import StoppedLeadEpisode, write_observations_jsonl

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


def _iter_openpilot_rlog(path: Path) -> Iterable[dict[str, Any]]:
    try:
        from openpilot.tools.lib.logreader import LogReader  # type: ignore
    except Exception as exc:
        raise RuntimeError("openpilot.tools.lib.logreader.LogReader is unavailable in this environment.") from exc

    lr = LogReader(str(path))
    latest_car = None
    for msg in lr:
        which = msg.which()
        ts_ns = int(_safe_attr(msg, "logMonoTime", 0) or 0)
        if which == "carState":
            cs = _safe_attr(msg, "carState")
            latest_car = {
                "valid": bool(_safe_attr(msg, "valid", True)),
                "vEgo": _safe_attr(cs, "vEgo"),
                "standstill": bool(_safe_attr(cs, "standstill", False)),
                "canValid": _safe_attr(cs, "canValid"),
                "canTimeout": _safe_attr(cs, "canTimeout"),
            }
        elif which == "radarState":
            rs = _safe_attr(msg, "radarState")
            l1 = _safe_attr(rs, "leadOne")
            yield {
                "timestamp_ns": ts_ns,
                "carState": latest_car,
                "radarState": {
                    "valid": bool(_safe_attr(msg, "valid", True)),
                    "leadOne": {
                        "status": bool(_safe_attr(l1, "status", False)),
                        "dRel": _safe_attr(l1, "dRel"),
                        "vLead": _safe_attr(l1, "vLead"),
                        "vRel": _safe_attr(l1, "vRel"),
                        "modelProb": _safe_attr(l1, "modelProb", 0.0),
                    },
                },
            }


def replay_batch(
    segment_paths: Iterable[str | Path],
    *,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    paths = [Path(p) for p in segment_paths]
    all_primary: list[StoppedLeadEpisode] = []
    all_s30: list[StoppedLeadEpisode] = []
    all_s20: list[StoppedLeadEpisode] = []
    seg_reports = []

    for p in paths:
        seg_id = f"{p.parent.name}/{p.name}" if p.parent.name else p.name
        d_pri = StoppedLeadShadowDetector(PRIMARY_CONFIG, segment_id=seg_id)
        d_s30 = StoppedLeadShadowDetector(SENSITIVITY_DREL_30M_CONFIG, segment_id=seg_id)
        d_s20 = StoppedLeadShadowDetector(SENSITIVITY_VEGO_20KPH_CONFIG, segment_id=seg_id)
        ep_pri: list[StoppedLeadEpisode] = []
        ep_s30: list[StoppedLeadEpisode] = []
        ep_s20: list[StoppedLeadEpisode] = []
        try:
            packets = _iter_jsonl(p) if p.suffix.lower() == ".jsonl" else _iter_openpilot_rlog(p)
            for pkt in packets:
                ep_pri.extend(d_pri.process_frame(pkt))
                ep_s30.extend(d_s30.process_frame(pkt))
                ep_s20.extend(d_s20.process_frame(pkt))
            ep_pri.extend(d_pri.flush("segment_end"))
            ep_s30.extend(d_s30.flush("segment_end"))
            ep_s20.extend(d_s20.flush("segment_end"))
            all_primary.extend(ep_pri)
            all_s30.extend(ep_s30)
            all_s20.extend(ep_s20)
            seg_reports.append({
                "segment_id": seg_id,
                "completed": True,
                "crashed": False,
                "primary_episodes": len(ep_pri),
                "sensitivity_dRel_le_30m_episodes": len(ep_s30),
                "sensitivity_vEgo_ge_20kph_episodes": len(ep_s20),
                "counters_primary": d_pri.counters.to_dict(),
            })
        except Exception as exc:
            seg_reports.append({
                "segment_id": seg_id,
                "completed": False,
                "crashed": True,
                "primary_episodes": len(ep_pri),
                "note": f"{type(exc).__name__}: {exc}",
                "counters_primary": d_pri.counters.to_dict(),
            })

    summary = {
        "schema_version": "fp-item12-stopped-lead-shadow-v1",
        "accuracy_status": "UNVERIFIED",
        "control_intervention": False,
        "audible_alert_emitted": False,
        "installation_authorized": False,
        "deployment_accepted": False,
        "segments_total": len(paths),
        "segments_completed": sum(1 for r in seg_reports if r["completed"]),
        "segments_crashed": sum(1 for r in seg_reports if r["crashed"]),
        "episodes_primary": len(all_primary),
        "episodes_sensitivity_dRel_le_30m": len(all_s30),
        "episodes_sensitivity_vEgo_ge_20kph": len(all_s20),
        "observations_without_evidence": sum(1 for r in all_primary + all_s30 + all_s20 if not r.evidence_sources),
        "segments": seg_reports,
    }

    if output_dir is not None:
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        write_observations_jsonl(out / "observations_primary.jsonl", all_primary)
        write_observations_jsonl(out / "observations_sensitivity_dRel30m.jsonl", all_s30)
        write_observations_jsonl(out / "observations_sensitivity_vEgo20kph.jsonl", all_s20)
        (out / "replay_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FP-ITEM12-LEADALERT-SHADOW offline replay runner.")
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
        "episodes_primary": s["episodes_primary"],
        "episodes_sensitivity_dRel_le_30m": s["episodes_sensitivity_dRel_le_30m"],
        "episodes_sensitivity_vEgo_ge_20kph": s["episodes_sensitivity_vEgo_ge_20kph"],
        "observations_without_evidence": s["observations_without_evidence"],
        "audible_alert_emitted": s["audible_alert_emitted"],
        "accuracy_status": s["accuracy_status"],
    }, indent=2))
    return 0 if s["segments_crashed"] == 0 and s["segments_completed"] == s["segments_total"] else 1


if __name__ == "__main__":
    sys.exit(main())
