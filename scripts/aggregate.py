from __future__ import annotations

import argparse
import ast
import csv
import glob
import os
import re
import statistics
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCENARIO_ORDER = ["baseline", "symmetric_delay", "high_jitter", "bursty_loss"]
LOSS_SCENARIOS = {"bursty_loss"}
NOTE_RE = re.compile(r"(\w+)=(-?\d+)")

PER_RUN_COLUMNS = [
    "scenario", "seed", "run_id", "offset_mode", "tolerance_ms", "commands",
    "execution_divergence_ms_min", "execution_divergence_ms_median", "execution_divergence_ms_max",
    "max_abs_error_ms", "max_late_ms",
    "deadline_miss_count", "deliberate_late_dropped", "late_commands_executed",
    "missing_count", "action_mismatch", "action_unechoed",
    "calculated_clock_offset_ms", "offset_error_ms_max_abs",
    "rtt_variance_ms2", "rtt_variance_ms2_max", "rtt_std_ms",
    "pass",
]
SUMMARY_COLUMNS = ["scenario", "metric", "basis", "n", "min", "median", "max",
                   "tolerance_ms", "verdict"]


def scenario_sort_key(name: str):
    base = name.removesuffix("_min")
    rank = SCENARIO_ORDER.index(base) if base in SCENARIO_ORDER else len(SCENARIO_ORDER)
    return (rank, name.endswith("_min"), name)


def read_run_info(path: str) -> dict:
    info = {}
    if not os.path.exists(path):
        return info
    with open(path, encoding="utf-8") as f:
        for line in f:
            key, _, value = line.partition(":")
            info[key.strip()] = value.strip()
    skews = info.get("client skews (ms)")
    info["skews"] = ast.literal_eval(skews) if skews else {}
    return info


def read_sync_series(run_dir: str, cid: int) -> list[dict]:
    sync_csv = os.path.join(run_dir, f"client{cid}_sync.csv")
    rows = []
    if os.path.exists(sync_csv):
        with open(sync_csv, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                rows.append({"time_us": int(r["time_us"]), "rtt_us": int(r["rtt_us"]),
                             "raw_offset_us": int(r["raw_offset_us"]),
                             "filtered_offset_us": int(float(r["filtered_offset_us"]))})
        return rows
    log_csv = os.path.join(run_dir, f"client{cid}.csv")
    if not os.path.exists(log_csv):
        return rows
    with open(log_csv, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["direction"] != "SYNC" or r["msg_type"] != "OFFSET":
                continue
            fields = dict((k, int(v)) for k, v in NOTE_RE.findall(r["note"]))
            if "rtt" not in fields:
                continue
            rows.append({"time_us": int(r["time_us"]), "rtt_us": fields["rtt"],
                         "raw_offset_us": fields.get("offset", 0),
                         "filtered_offset_us": fields.get("best_offset", fields.get("offset", 0))})
    return rows


def client_ids(run_dir: str) -> list[int]:
    ids = []
    for path in glob.glob(os.path.join(run_dir, "client*.csv")):
        m = re.fullmatch(r"client(\d+)\.csv", os.path.basename(path))
        if m:
            ids.append(int(m.group(1)))
    return sorted(ids)


def num(row: dict, key: str):
    value = row.get(key, "")
    return float(value) if value not in ("", None) else None


def analyse_run(scenario: str, run_dir: str) -> tuple[dict, list[float]] | None:
    summary = os.path.join(run_dir, "summary.csv")
    if not os.path.exists(summary):
        return None
    with open(summary, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    info = read_run_info(os.path.join(run_dir, "run_info.txt"))
    tolerance = float(info.get("tolerance_ms", 5.0))

    normal = [r for r in rows if r["kind"] == "normal"]
    late = [r for r in rows if r["kind"] == "late"]
    divs = [v for v in (num(r, "execution_divergence_ms") for r in normal) if v is not None]
    abs_err = [v for v in (num(r, "max_abs_error_ms") for r in normal) if v is not None]
    late_err = [v for v in (num(r, "max_late_ms") for r in normal) if v is not None]

    offsets, offset_errors, variances, stds = {}, [], [], []
    for cid in client_ids(run_dir):
        series = read_sync_series(run_dir, cid)
        if not series:
            continue
        final_ms = series[-1]["filtered_offset_us"] / 1000
        offsets[cid] = round(final_ms, 3)
        skew = info["skews"].get(cid)
        if skew is not None:
            offset_errors.append(final_ms + skew)
        rtts_ms = [s["rtt_us"] / 1000 for s in series]
        if len(rtts_ms) >= 2:
            variances.append(statistics.pvariance(rtts_ms))
            stds.append(statistics.pstdev(rtts_ms))

    late_executed = sum(int(r["executed"]) for r in late)
    max_late = max(late_err) if late_err else None
    if scenario.removesuffix("_min") in LOSS_SCENARIOS:
        passed = late_executed == 0 and (max_late is None or max_late <= tolerance)
    else:
        passed = bool(divs) and max(divs) <= tolerance and late_executed == 0

    def fmt(v, digits=3):
        return "" if v is None else f"{v:.{digits}f}"

    metrics = {
        "scenario": scenario,
        "seed": info.get("seed", ""),
        "run_id": os.path.basename(run_dir),
        "offset_mode": info.get("offset_mode", ""),
        "tolerance_ms": tolerance,
        "commands": len(normal),
        "execution_divergence_ms_min": fmt(min(divs) if divs else None),
        "execution_divergence_ms_median": fmt(statistics.median(divs) if divs else None),
        "execution_divergence_ms_max": fmt(max(divs) if divs else None),
        "max_abs_error_ms": fmt(max(abs_err) if abs_err else None),
        "max_late_ms": fmt(max_late),
        "deadline_miss_count": sum(int(r["dropped_late"]) for r in normal),
        "deliberate_late_dropped": sum(int(r["dropped_late"]) for r in late),
        "late_commands_executed": late_executed,
        "missing_count": sum(int(r["missing"]) for r in normal),
        "action_mismatch": sum(int(r.get("action_mismatch") or 0) for r in rows),
        "action_unechoed": sum(int(r.get("action_unechoed") or 0) for r in rows),
        "calculated_clock_offset_ms": ";".join(f"c{c}={v}" for c, v in offsets.items()),
        "offset_error_ms_max_abs": fmt(max(abs(e) for e in offset_errors) if offset_errors else None),
        "rtt_variance_ms2": fmt(statistics.mean(variances) if variances else None, 4),
        "rtt_variance_ms2_max": fmt(max(variances) if variances else None, 4),
        "rtt_std_ms": fmt(statistics.mean(stds) if stds else None),
        "pass": passed,
    }
    return metrics, divs


def find_runs(results_dir: str) -> dict[str, list[str]]:
    groups = {}
    for summary in glob.glob(os.path.join(results_dir, "*", "*", "summary.csv")):
        run_dir = os.path.dirname(summary)
        scenario = os.path.basename(os.path.dirname(run_dir))
        groups.setdefault(scenario, []).append(run_dir)
    return {k: sorted(v) for k, v in sorted(groups.items(), key=lambda kv: scenario_sort_key(kv[0]))}


def stats_row(scenario, metric, basis, values, tolerance="", verdict=""):
    values = [v for v in values if v is not None]
    if not values:
        return {"scenario": scenario, "metric": metric, "basis": basis, "n": 0, "min": "",
                "median": "", "max": "", "tolerance_ms": tolerance, "verdict": verdict}
    return {"scenario": scenario, "metric": metric, "basis": basis, "n": len(values),
            "min": f"{min(values):.4f}", "median": f"{statistics.median(values):.4f}",
            "max": f"{max(values):.4f}", "tolerance_ms": tolerance, "verdict": verdict}


def as_float(v):
    return float(v) if v not in ("", None) else None


def main() -> int:
    p = argparse.ArgumentParser(description="Aggregate CDDAP experiment runs into metric tables")
    p.add_argument("--results", default=os.path.join(REPO_ROOT, "results"))
    args = p.parse_args()

    groups = find_runs(args.results)
    if not groups:
        print(f"[aggregate] no runs found under {args.results}")
        return 1

    per_run, summary_rows, verdicts = [], [], {}
    for scenario, run_dirs in groups.items():
        runs, pooled = [], []
        for run_dir in run_dirs:
            analysed = analyse_run(scenario, run_dir)
            if analysed is None:
                continue
            metrics, divs = analysed
            runs.append(metrics)
            pooled.extend(divs)
        per_run.extend(runs)
        if not runs:
            continue

        tolerance = runs[0]["tolerance_ms"]
        all_pass = all(r["pass"] for r in runs)
        verdict = "PASS" if all_pass else "FAIL"
        verdicts[scenario] = (verdict, len(runs), tolerance)
        deciding = "max_late_ms" if scenario.removesuffix("_min") in LOSS_SCENARIOS else None

        summary_rows.append(stats_row(scenario, "execution_divergence_ms", "pooled_commands", pooled,
                                      tolerance, "" if deciding else verdict))
        summary_rows.append(stats_row(scenario, "execution_divergence_ms", "per_run_median",
                                      [as_float(r["execution_divergence_ms_median"]) for r in runs]))
        summary_rows.append(stats_row(scenario, "max_abs_error_ms", "per_run_max",
                                      [as_float(r["max_abs_error_ms"]) for r in runs]))
        summary_rows.append(stats_row(scenario, "max_late_ms", "per_run_max",
                                      [as_float(r["max_late_ms"]) for r in runs],
                                      tolerance if deciding else "", verdict if deciding else ""))
        for metric in ("deadline_miss_count", "deliberate_late_dropped", "late_commands_executed",
                       "missing_count"):
            summary_rows.append(stats_row(scenario, metric, "per_run",
                                          [float(r[metric]) for r in runs]))
        summary_rows.append(stats_row(scenario, "calculated_clock_offset_error_ms", "per_run_max_abs",
                                      [as_float(r["offset_error_ms_max_abs"]) for r in runs]))
        summary_rows.append(stats_row(scenario, "rtt_variance_ms2", "per_run_client_mean",
                                      [as_float(r["rtt_variance_ms2"]) for r in runs]))
        summary_rows.append(stats_row(scenario, "rtt_std_ms", "per_run_client_mean",
                                      [as_float(r["rtt_std_ms"]) for r in runs]))

    out_runs = os.path.join(args.results, "metrics_per_run.csv")
    with open(out_runs, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=PER_RUN_COLUMNS)
        w.writeheader()
        w.writerows(per_run)
    out_summary = os.path.join(args.results, "metrics_summary.csv")
    with open(out_summary, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=SUMMARY_COLUMNS)
        w.writeheader()
        w.writerows(summary_rows)

    print(f"[aggregate] wrote {out_runs} ({len(per_run)} runs) and {out_summary}")
    print(f"\n{'scenario':<22}{'runs':>5}  {'divergence ms min/median/max':<32}{'tol':>6}  verdict")
    for row in summary_rows:
        if row["metric"] == "execution_divergence_ms" and row["basis"] == "pooled_commands":
            verdict, n, tol = verdicts[row["scenario"]]
            spread = (f"{float(row['min']):.3f} / {float(row['median']):.3f} / {float(row['max']):.3f}"
                      if row["n"] else "n/a")
            print(f"{row['scenario']:<22}{n:>5}  {spread:<32}{tol:>6}  {verdict}")
    failed = [s for s, (v, _, _) in verdicts.items() if v != "PASS"]
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
