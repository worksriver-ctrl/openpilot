"""Offline accuracy evaluation harness for FP-TRAFFIC-SIGNAL-SHADOW.

Compares shadow observations.jsonl against human-labeled ground truth (JSONL or CSV).
STRICT POLICY:
- If ground truth is empty or missing, refuses to claim accuracy and returns
  accuracy_status="UNVERIFIED".
- Computes per-class precision/recall/F1 for red, yellow, green; critical
  red->green and green->red confusion counts/rates; position zone match rate;
  stopLine precision/recall; and breakdown by lighting/weather condition tag.
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import sys
from typing import Any

SIGNAL_STATES = ("red", "yellow", "green", "none")


def _safe_div(num: int, den: int) -> float | None:
    return round(num / float(den), 4) if den > 0 else None


def _f1(p: float | None, r: float | None) -> float | None:
    if p is None or r is None or (p + r) == 0.0:
        return 0.0 if (p is not None and r is not None) else None
    return round(2.0 * p * r / (p + r), 4)


def load_observations_jsonl(path: str | Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if s:
                records.append(json.loads(s))
    return records


def load_ground_truth(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    if p.suffix.lower() == ".csv":
        rows: list[dict[str, Any]] = []
        with p.open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                rows.append(
                    {
                        "segment_id": row.get("segment_id", ""),
                        "frame_index": int(row["frame_index"]),
                        "signal_color": (row.get("signal_color") or "none").strip().lower(),
                        "position_zone": (row.get("position_zone") or "").strip().lower(),
                        "stop_line_present": str(row.get("stop_line_present", "false")).strip().lower() in ("1", "true", "yes"),
                        "condition": (row.get("condition") or "unspecified").strip().lower(),
                    }
                )
        return rows
    rows = []
    with p.open("r", encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if s:
                obj = json.loads(s)
                rows.append(
                    {
                        "segment_id": str(obj.get("segment_id", "")),
                        "frame_index": int(obj["frame_index"]),
                        "signal_color": str(obj.get("signal_color", "none")).strip().lower(),
                        "position_zone": str(obj.get("position_zone", "")).strip().lower(),
                        "stop_line_present": bool(obj.get("stop_line_present", False)),
                        "condition": str(obj.get("condition", "unspecified")).strip().lower(),
                    }
                )
    return rows


def evaluate_predictions(
    ground_truth: list[dict[str, Any]],
    observations: list[dict[str, Any]],
) -> dict[str, Any]:
    if not ground_truth:
        return {
            "accuracy_status": "UNVERIFIED",
            "reason": "no_ground_truth_labels_provided",
            "evaluated_frames": 0,
            "control_intervention": False,
        }

    # Index highest-confidence signal and stopLine prediction per (segment_id, frame_index)
    sig_by_key: dict[tuple[str, int], dict[str, Any]] = {}
    line_by_key: dict[tuple[str, int], dict[str, Any]] = {}
    for obs in observations:
        key = (str(obs.get("segment_id", "")), int(obs.get("frame_index", -1)))
        if obs.get("kind") == "trafficSignal":
            prev = sig_by_key.get(key)
            if prev is None or float(obs.get("confidence", 0.0)) > float(prev.get("confidence", 0.0)):
                sig_by_key[key] = obs
        elif obs.get("kind") == "stopLine":
            prev = line_by_key.get(key)
            if prev is None or float(obs.get("confidence", 0.0)) > float(prev.get("confidence", 0.0)):
                line_by_key[key] = obs

    confusion: dict[str, dict[str, int]] = {
        gt_c: {pr_c: 0 for pr_c in (*SIGNAL_STATES, "unknown")} for gt_c in SIGNAL_STATES
    }
    zone_total = 0
    zone_matched = 0
    line_tp = line_fp = line_fn = line_tn = 0
    by_condition: dict[str, dict[str, int]] = {}

    for gt in ground_truth:
        key = (gt["segment_id"], gt["frame_index"])
        gt_color = gt["signal_color"] if gt["signal_color"] in SIGNAL_STATES else "none"
        pred_sig = sig_by_key.get(key)
        pr_color = pred_sig["color"] if pred_sig is not None else "none"
        if pr_color not in confusion[gt_color]:
            pr_color = "unknown"
        confusion[gt_color][pr_color] += 1

        cond = gt.get("condition", "unspecified")
        cstats = by_condition.setdefault(cond, {"frames": 0, "signal_exact": 0, "red_to_green": 0})
        cstats["frames"] += 1
        if gt_color == pr_color:
            cstats["signal_exact"] += 1
        if gt_color == "red" and pr_color == "green":
            cstats["red_to_green"] += 1

        if gt_color != "none" and pred_sig is not None and gt.get("position_zone"):
            zone_total += 1
            if str(pred_sig.get("position_zone", "")).lower() == gt["position_zone"]:
                zone_matched += 1

        gt_line = bool(gt.get("stop_line_present", False))
        pr_line = key in line_by_key
        if gt_line and pr_line:
            line_tp += 1
        elif not gt_line and pr_line:
            line_fp += 1
        elif gt_line and not pr_line:
            line_fn += 1
        else:
            line_tn += 1

    per_class: dict[str, dict[str, Any]] = {}
    for cls in ("red", "yellow", "green"):
        tp = confusion[cls][cls]
        fp = sum(confusion[g][cls] for g in SIGNAL_STATES if g != cls)
        fn = sum(confusion[cls][p] for p in (*SIGNAL_STATES, "unknown") if p != cls)
        prec = _safe_div(tp, tp + fp)
        rec = _safe_div(tp, tp + fn)
        per_class[cls] = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": prec,
            "recall": rec,
            "f1": _f1(prec, rec),
        }

    gt_red_total = sum(confusion["red"].values())
    gt_green_total = sum(confusion["green"].values())
    line_prec = _safe_div(line_tp, line_tp + line_fp)
    line_rec = _safe_div(line_tp, line_tp + line_fn)

    return {
        "accuracy_status": "EVALUATED_OFFLINE_AGAINST_SUPPLIED_GROUND_TRUTH",
        "control_intervention": False,
        "evaluated_frames": len(ground_truth),
        "signal_per_class": per_class,
        "critical_confusions": {
            "red_predicted_as_green_count": confusion["red"]["green"],
            "red_predicted_as_green_rate": _safe_div(confusion["red"]["green"], gt_red_total),
            "green_predicted_as_red_count": confusion["green"]["red"],
            "green_predicted_as_red_rate": _safe_div(confusion["green"]["red"], gt_green_total),
        },
        "position_zone_accuracy": {
            "matched": zone_matched,
            "evaluated": zone_total,
            "rate": _safe_div(zone_matched, zone_total),
        },
        "stop_line": {
            "tp": line_tp,
            "fp": line_fp,
            "fn": line_fn,
            "tn": line_tn,
            "precision": line_prec,
            "recall": line_rec,
            "f1": _f1(line_prec, line_rec),
        },
        "confusion_matrix": confusion,
        "by_condition": by_condition,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline accuracy evaluator for FP-TRAFFIC-SIGNAL-SHADOW.")
    parser.add_argument("--ground-truth", required=True, help="Human-labeled ground truth CSV or JSONL")
    parser.add_argument("--observations", required=True, help="Shadow observations.jsonl")
    parser.add_argument("--output", help="Optional output JSON report path")
    args = parser.parse_args(argv)

    gt = load_ground_truth(args.ground_truth)
    obs = load_observations_jsonl(args.observations)
    report = evaluate_predictions(gt, obs)
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
