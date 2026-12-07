from __future__ import annotations

import argparse
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except ImportError:
    sys.exit("matplotlib is needed for the plots: pip install -r requirements-plots.txt")

from aggregate import REPO_ROOT, find_runs, read_run_info, read_sync_series, client_ids

JITTER_MS = {"baseline": 0, "symmetric_delay": 0, "high_jitter": 20, "bursty_loss": 0}
COLORS = ["#2f5d9e", "#c2532b", "#3b8a5a", "#8a5aa8"]


def load_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def summary_lookup(rows):
    table = {}
    for r in rows:
        if r["n"] and r["n"] != "0":
            table[(r["scenario"], r["metric"], r["basis"])] = r
    return table


def triple(row):
    return float(row["min"]), float(row["median"]), float(row["max"])


def save(fig, out_dir, name):
    path = os.path.join(out_dir, name)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    print(f"[plot] {path}")


def plot_divergence(table, scenarios, out_dir):
    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    for i, s in enumerate(scenarios):
        row = table.get((s, "execution_divergence_ms", "pooled_commands"))
        if row is None:
            continue
        lo, med, hi = triple(row)
        ax.vlines(i, lo, hi, color=COLORS[0], linewidth=3)
        ax.plot(i, med, "o", color="white", markeredgecolor=COLORS[0], markersize=9, zorder=3)
        tol = row["tolerance_ms"]
        if tol:
            ax.hlines(float(tol), i - 0.3, i + 0.3, color=COLORS[1], linestyles="--", linewidth=1.5)
    ax.set_xticks(range(len(scenarios)), scenarios, rotation=15)
    ax.set_yscale("log")
    ax.set_ylabel("execution divergence (ms, log)")
    ax.set_title("Execution divergence per scenario (min / median / max, all commands)")
    ax.plot([], [], "--", color=COLORS[1], label="tolerance")
    ax.legend(loc="upper left")
    ax.grid(axis="y", alpha=0.3)
    save(fig, out_dir, "1_divergence_per_scenario.png")


def plot_divergence_vs_jitter(table, scenarios, out_dir):
    fig, ax = plt.subplots(figsize=(6.5, 4.2))
    for i, s in enumerate(x for x in scenarios if x in JITTER_MS):
        row = table.get((s, "execution_divergence_ms", "pooled_commands"))
        if row is None:
            continue
        lo, med, hi = triple(row)
        x = JITTER_MS[s] + (i - 1.5) * 0.4
        ax.errorbar(x, med, yerr=[[med - lo], [hi - med]], fmt="o", capsize=5,
                    color=COLORS[i % len(COLORS)], label=s)
    ax.set_xlabel("netem jitter (ms)")
    ax.set_ylabel("execution divergence (ms)")
    ax.set_title("Execution divergence vs network jitter")
    ax.legend()
    ax.grid(alpha=0.3)
    save(fig, out_dir, "2_divergence_vs_jitter.png")


def plot_misses(per_run, scenarios, out_dir):
    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    width = 0.38
    for i, s in enumerate(scenarios):
        runs = [r for r in per_run if r["scenario"] == s]
        if not runs:
            continue
        for j, (metric, label, color) in enumerate([
                ("deadline_miss_count", "deadline misses (normal commands)", COLORS[1]),
                ("missing_count", "missing confirms", COLORS[3])]):
            vals = sorted(float(r[metric]) for r in runs)
            med = vals[len(vals) // 2]
            ax.bar(i + (j - 0.5) * width, med, width, color=color,
                   yerr=[[med - vals[0]], [vals[-1] - med]], capsize=4,
                   label=label if i == 0 else None)
    ax.set_xticks(range(len(scenarios)), scenarios, rotation=15)
    ax.set_ylim(bottom=0, top=max(1, ax.get_ylim()[1]))
    ax.yaxis.get_major_locator().set_params(integer=True)
    ax.set_ylabel("count per run (median, range)")
    ax.set_title("deadline_miss_count per scenario (deliberate late commands excluded)")
    ax.legend()
    ax.grid(axis="y", alpha=0.3)
    save(fig, out_dir, "3_deadline_misses.png")


def offset_error_series(run_dir):
    info = read_run_info(os.path.join(run_dir, "run_info.txt"))
    series = {}
    start = None
    for cid in client_ids(run_dir):
        rows = read_sync_series(run_dir, cid)
        skew = info["skews"].get(cid)
        if not rows or skew is None:
            continue
        start = rows[0]["time_us"] if start is None else min(start, rows[0]["time_us"])
        series[cid] = [(r["time_us"], r["filtered_offset_us"] / 1000 + skew) for r in rows]
    return {cid: ([(t - start) / 1e6 for t, _ in pts], [e for _, e in pts])
            for cid, pts in series.items()}


def plot_offset_error(groups, out_dir, scenario="high_jitter"):
    panels = [(g, label) for g, label in ((scenario, "avg mode"), (scenario + "_min", "min mode"))
              if g in groups]
    if not panels:
        fallback = next(iter(groups))
        panels = [(fallback, "client default")]
        scenario = fallback
    fig, axes = plt.subplots(len(panels), 1, figsize=(7.5, 3.0 * len(panels)), sharex=True,
                             squeeze=False)
    for ax, (group, label) in zip(axes[:, 0], panels):
        run_dir = groups[group][0]
        for k, (cid, (xs, ys)) in enumerate(sorted(offset_error_series(run_dir).items())):
            ax.plot(xs, ys, linewidth=1, color=COLORS[k % len(COLORS)], label=f"client {cid}")
        ax.axhline(0, color="black", linewidth=0.6)
        ax.set_ylabel("offset error (ms)")
        ax.set_title(f"{group} ({label}), {os.path.basename(run_dir)}")
        ax.grid(alpha=0.3)
        ax.legend(fontsize=8, ncol=4)
    axes[-1, 0].set_xlabel("time since first sync (s)")
    fig.suptitle("calculated_clock_offset error over time")
    save(fig, out_dir, "4_offset_error_over_time.png")


def plot_rtt_variance(table, scenarios, out_dir):
    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    for i, s in enumerate(scenarios):
        row = table.get((s, "rtt_variance_ms2", "per_run_client_mean"))
        if row is None:
            continue
        lo, med, hi = triple(row)
        ax.bar(i, med, 0.6, color=COLORS[2], yerr=[[med - lo], [hi - med]], capsize=5)
    ax.set_xticks(range(len(scenarios)), scenarios, rotation=15)
    ax.set_yscale("log")
    ax.set_ylabel("RTT variance (ms², log)")
    ax.set_title("rtt_variance per scenario (median over runs, range)")
    ax.grid(axis="y", alpha=0.3)
    save(fig, out_dir, "5_rtt_variance.png")


def main() -> int:
    p = argparse.ArgumentParser(description="Draw the Phase 2 plots from results/*.csv")
    p.add_argument("--results", default=os.path.join(REPO_ROOT, "results"))
    args = p.parse_args()

    summary_path = os.path.join(args.results, "metrics_summary.csv")
    per_run_path = os.path.join(args.results, "metrics_per_run.csv")
    if not os.path.exists(summary_path):
        print("[plot] run scripts/aggregate.py first")
        return 1
    table = summary_lookup(load_csv(summary_path))
    per_run = load_csv(per_run_path)
    groups = find_runs(args.results)
    scenarios = list(groups)

    out_dir = os.path.join(args.results, "plots")
    os.makedirs(out_dir, exist_ok=True)
    plot_divergence(table, scenarios, out_dir)
    plot_divergence_vs_jitter(table, scenarios, out_dir)
    plot_misses(per_run, scenarios, out_dir)
    plot_offset_error(groups, out_dir)
    plot_rtt_variance(table, scenarios, out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
