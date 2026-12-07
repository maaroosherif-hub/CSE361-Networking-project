from __future__ import annotations

import argparse
import os
import platform
import random
import shutil
import signal
import subprocess
import sys
import threading
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NETEM_SH = os.path.join("scripts", "netem.sh")

SCENARIOS = {
    "baseline": 5.0,
    "symmetric_delay": 15.0,
    "high_jitter": 25.0,
    "bursty_loss": 15.0,
}
EXTRA_ONE_WAY_MS = {"baseline": 0, "symmetric_delay": 50, "high_jitter": 60, "bursty_loss": 0}


def parse_args():
    p = argparse.ArgumentParser(
        description="Run the CDDAP experiment matrix: scenarios x seeds, each with netem, "
                    "tcpdump, 1 server and 4 clients. Results go to results/<scenario>/<run>/.")
    p.add_argument("--scenarios", default=",".join(SCENARIOS),
                   help="comma list from: " + ", ".join(SCENARIOS))
    p.add_argument("--seeds", default="", help="comma list of seeds (default 1..reps)")
    p.add_argument("--reps", type=int, default=5, help="runs per scenario when --seeds is not given")
    p.add_argument("--commands", type=int, default=50)
    p.add_argument("--late-commands", type=int, default=2)
    p.add_argument("--lead-ms", type=int, default=500)
    p.add_argument("--interval-ms", type=int, default=500)
    p.add_argument("--warmup-s", type=float, default=6.0)
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--repeat-gap-ms", type=int, default=100)
    p.add_argument("--clients", type=int, default=4)
    p.add_argument("--max-skew-ms", type=int, default=300)
    p.add_argument("--offset-mode", choices=["avg", "min"], default=None,
                   help="pass --offset-mode to the clients; 'min' runs go to <scenario>_min/")
    p.add_argument("--port", type=int, default=5005)
    p.add_argument("--out-dir", default="results")
    p.add_argument("--iface", default="lo")
    p.add_argument("--no-pcap", action="store_true", help="skip tcpdump capture")
    p.add_argument("--dry-run", action="store_true", help="print what would run, run nothing")
    args = p.parse_args()

    args.scenario_list = [s.strip() for s in args.scenarios.split(",") if s.strip()]
    unknown = [s for s in args.scenario_list if s not in SCENARIOS]
    if unknown:
        p.error(f"unknown scenario(s): {', '.join(unknown)}")
    args.seed_list = ([int(s) for s in args.seeds.split(",") if s.strip()]
                      if args.seeds else list(range(1, args.reps + 1)))
    return args


def is_linux() -> bool:
    return sys.platform.startswith("linux")


def is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def sh(cmd: list[str], check: bool = True) -> str:
    out = subprocess.run(cmd, capture_output=True, text=True)
    if check and out.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed: {out.stderr.strip() or out.stdout.strip()}")
    return (out.stdout + out.stderr).strip()


def netem(action: str, scenario: str = "") -> str:
    return sh(["bash", NETEM_SH, action] + ([scenario] if scenario else []))


def netem_command_text(scenario: str) -> str:
    return sh(["bash", NETEM_SH, "command", scenario])


class SudoKeepAlive:
    def __init__(self):
        self.stop = threading.Event()
        self.thread = None

    def start(self):
        if is_root() or not shutil.which("sudo"):
            return
        print("[experiments] sudo is needed for tc and tcpdump; enter your password once")
        subprocess.run(["sudo", "-v"], check=True)
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _loop(self):
        while not self.stop.wait(60):
            subprocess.run(["sudo", "-n", "-v"], capture_output=True)

    def close(self):
        self.stop.set()


def start_capture(args, run_dir: str):
    if args.no_pcap or not is_linux():
        return None
    if shutil.which("tcpdump") is None:
        print("[experiments] tcpdump not installed (sudo apt install tcpdump); no capture")
        return None
    cmd = ["tcpdump", "-i", args.iface, "--immediate-mode", "-U",
           "-w", os.path.join(run_dir, "capture.pcap"), "udp", "port", str(args.port)]
    if not is_root():
        cmd = ["sudo", "-n"] + cmd
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    time.sleep(1.5)
    if proc.poll() is not None:
        print("[experiments] tcpdump failed:", proc.stderr.read().decode().strip())
        return None
    return proc


def stop_capture(proc):
    if proc is None:
        return
    time.sleep(1.0)
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


def write_run_info(path, args, scenario, seed, run_id, skews, netem_cmd, qdisc):
    commit = ""
    if shutil.which("git"):
        commit = sh(["git", "rev-parse", "--short", "HEAD"], check=False)
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"run_id: {run_id}\n")
        f.write(f"scenario: {scenario}\n")
        f.write(f"seed: {seed}\n")
        f.write(f"tolerance_ms: {SCENARIOS[scenario]}\n")
        f.write(f"offset_mode: {args.offset_mode or 'client default'}\n")
        f.write(f"netem_command: {netem_cmd}\n")
        f.write(f"tc_qdisc_show: {qdisc}\n")
        f.write(f"os: {platform.platform()}\n")
        f.write(f"kernel: {platform.release()}\n")
        f.write(f"python: {platform.python_version()} ({sys.executable})\n")
        f.write(f"git_commit: {commit}\n")
        f.write(f"client skews (ms): {dict(zip(range(1, len(skews) + 1), skews))}\n")
        f.write(f"args: {vars(args)}\n")


def run_one(args, scenario: str, seed: int) -> bool:
    py = sys.executable
    group = scenario + ("_min" if args.offset_mode == "min" else "")
    log_dir = os.path.join(args.out_dir, group)
    run_id = f"{time.strftime('%Y%m%d-%H%M%S')}_seed{seed}"
    run_dir = os.path.join(log_dir, run_id)

    rng = random.Random(seed)
    skews = [rng.randint(-args.max_skew_ms, args.max_skew_ms) for _ in range(args.clients)]
    tolerance = SCENARIOS[scenario]

    server_cmd = [py, "-m", "cddap.server", "--port", str(args.port),
                  "--clients", str(args.clients), "--commands", str(args.commands),
                  "--late-commands", str(args.late_commands), "--lead-ms", str(args.lead_ms),
                  "--interval-ms", str(args.interval_ms), "--warmup-s", str(args.warmup_s),
                  "--repeats", str(args.repeats), "--repeat-gap-ms", str(args.repeat_gap_ms),
                  "--tolerance-ms", str(tolerance), "--seed", str(seed),
                  "--run-id", run_id, "--log-dir", log_dir]
    client_cmds = []
    for cid, skew in enumerate(skews, start=1):
        cmd = [py, "-m", "cddap.client", "--id", str(cid), f"--skew-ms={skew}",
               "--port", str(args.port), "--run-id", run_id, "--log-dir", log_dir]
        if args.offset_mode:
            cmd.append(f"--offset-mode={args.offset_mode}")
        client_cmds.append(cmd)

    netem_cmd = netem_command_text(scenario) if is_linux() or args.dry_run else "none"
    print(f"\n[experiments] === {group} seed {seed} -> {run_dir}")
    print(f"[experiments] netem: {netem_cmd}")
    if args.dry_run:
        print("[experiments] server:", " ".join(server_cmd))
        for c in client_cmds:
            print("[experiments] client:", " ".join(c))
        return True

    os.makedirs(run_dir, exist_ok=True)
    procs, capture = [], None
    try:
        try:
            qdisc = netem("apply", scenario) if is_linux() else "n/a"
        except RuntimeError:
            shutil.rmtree(run_dir, ignore_errors=True)
            if not os.listdir(log_dir):
                os.rmdir(log_dir)
            raise
        write_run_info(os.path.join(run_dir, "run_info.txt"), args, scenario, seed,
                       run_id, skews, netem_cmd, qdisc.replace("\n", " | "))
        capture = start_capture(args, run_dir)

        with open(os.path.join(run_dir, "console.txt"), "w", encoding="utf-8") as console:
            procs.append(subprocess.Popen(server_cmd, stdout=console, stderr=subprocess.STDOUT))
            time.sleep(0.5)
            for c in client_cmds:
                procs.append(subprocess.Popen(c, stdout=console, stderr=subprocess.STDOUT))

            n_cmds = args.commands + args.late_commands
            budget = (args.warmup_s + n_cmds * args.interval_ms / 1000
                      + (args.lead_ms + 1000 + 4 * EXTRA_ONE_WAY_MS[scenario]) / 1000 + 20)
            procs[0].wait(timeout=budget)
            for p in procs[1:]:
                p.wait(timeout=15)
    except subprocess.TimeoutExpired:
        print("[experiments] a process did not finish in time; stopping this run")
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        stop_capture(capture)
        if is_linux():
            netem("remove")

    return report_run(run_dir, procs, tolerance)


def report_run(run_dir: str, procs, tolerance: float) -> bool:
    import csv
    exits = [p.returncode for p in procs]
    summary = os.path.join(run_dir, "summary.csv")
    if not os.path.exists(summary) or (exits and exits[0] != 0):
        print(f"[experiments] FAILED run: exit codes {exits}, summary present: "
              f"{os.path.exists(summary)}")
        return False
    with open(summary, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    normal = [r for r in rows if r["kind"] == "normal"]
    divs = [float(r["execution_divergence_ms"]) for r in normal if r["execution_divergence_ms"]]
    misses = sum(int(r["dropped_late"]) for r in normal)
    missing = sum(int(r["missing"]) for r in normal)
    late_exec = sum(int(r["executed"]) for r in rows if r["kind"] == "late")
    worst = max(divs) if divs else float("nan")
    print(f"[experiments] done: worst divergence {worst:.3f} ms (tolerance {tolerance}), "
          f"natural misses {misses}, missing {missing}, late commands executed {late_exec}, "
          f"exit codes {exits}")
    if any(c != 0 for c in exits[1:]):
        print("[experiments] warning: a client exited non-zero, see console.txt")
    return True


def main() -> int:
    args = parse_args()
    os.chdir(REPO_ROOT)

    impaired = [s for s in args.scenario_list if s != "baseline"]
    if impaired and not is_linux() and not args.dry_run:
        print(f"[experiments] {', '.join(impaired)} need netem, which needs Linux "
              "(WSL2 or a Linux VM). Only 'baseline' runs on this OS.")
        return 2

    keepalive = SudoKeepAlive()
    interrupted = False

    def on_term(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, on_term)
    failures = []
    current = ""
    try:
        if is_linux() and not args.dry_run and (impaired or not args.no_pcap):
            keepalive.start()
        for scenario in args.scenario_list:
            for seed in args.seed_list:
                current = f"{scenario} seed {seed}"
                if not run_one(args, scenario, seed):
                    failures.append(f"{scenario} seed {seed}")
                if not args.dry_run:
                    time.sleep(1)
    except KeyboardInterrupt:
        interrupted = True
        print("\n[experiments] interrupted")
    except RuntimeError as e:
        interrupted = True
        failures.append(current)
        print(f"\n[experiments] stopped: {e}")
        if "qdisc kind is unknown" in str(e):
            print("[experiments] this kernel has no netem module. Test with: "
                  "sudo tc qdisc add dev lo root netem delay 1ms && sudo tc qdisc del dev lo root "
                  "- if that fails, use a Linux VM.")
    finally:
        if is_linux() and not args.dry_run:
            netem("remove")
        keepalive.close()

    total = len(args.scenario_list) * len(args.seed_list)
    print(f"\n[experiments] {total - len(failures)}/{total} runs completed"
          + (f"; failed: {', '.join(failures)}" if failures else "")
          + ("; stopped early" if interrupted else ""))
    if not args.dry_run and not interrupted:
        print("[experiments] next: python3 scripts/aggregate.py && python3 scripts/plot.py")
    return 1 if failures or interrupted else 0


if __name__ == "__main__":
    sys.exit(main())
