# CDDAP — Coordinated Deadline-Driven Action Protocol

CSE361 Computer Networks · Fall 2026 · Project 3

A UDP protocol where one **server** acts as the master clock and tells four
**clients** to perform an action at the same absolute moment. Each client's
clock disagrees with the server's, so before it can obey a deadline it measures
its clock **offset** and the network **round-trip time** (RTT), then executes
the command when its offset-corrected clock reaches the target.

**Targets** (execution divergence = latest − earliest execution of one command):

| Scenario | netem on `lo` | Pass rule |
|---|---|---|
| baseline | none | divergence ≤ **5 ms** |
| symmetric delay | `delay 50ms` | divergence ≤ **15 ms** |
| high jitter | `delay 40ms 20ms` | divergence ≤ **25 ms** |
| bursty loss | `loss 5% 10%` | **no client ever executes after the deadline**; late packets are dropped and logged |

> **Status:** Phase 3 (Final) complete. All four scenarios pass across 5 seeded
> Linux runs each (see [Results](#phase-2-results)).
> - **Final Mini-RFC (6 pages):** [`docs/mini_rfc_final.pdf`](docs/mini_rfc_final.pdf)
> - **Technical Report (6 pages):** [`docs/technical_report.pdf`](docs/technical_report.pdf)
> - **Presentation Slides (9 slides):** [`docs/presentation_slides.pdf`](docs/presentation_slides.pdf)
> - **Submission README & run instructions:** [`README.txt`](README.txt)

---

## Team

| Member | ID | Role | Owns | GitHub |
|---|---|---|---|---|
| Hamzah Elleithy | 24p0379 | A: Protocol & documents | `protocol.py`, protocol tests, Mini-RFC, technical report, slides, `cddap.lua` | `hamzahe06` |
| Abdulrahman Baher | 24p0263 | B: Server & automation | `server.py`, `logger.py`, `scripts/`, `results/` | `Abdulrahman2194` |
| Omar Sherif Abdelhalim | 24p0255 | C: Client & delivery | `client.py`, client tests, `README.txt`, `README.md`, demo video | `maaroosherif-hub` |

---

## How it works

```
Client                                   Server
  HELLO            ──────────────────►   register client (ERROR if id taken / out of range)
                   ◄──────────────────   HELLO_ACK
  SYNC_REQ  (t1)   ──────────────────►   t2 = receive time
                   ◄──────────────────   SYNC_RESP (t1, t2, t3)   t3 = send time
  t4 = receive time
  ... burst of 16 rounds 50 ms apart, then every 1 s (250 ms when RTT is jumpy) ...
                   ◄──────────────────   EXECUTE_AT ×3 (target time, server clock), 100 ms apart
  wait, then fire at the deadline
  ACTION_CONFIRM ×3 ─────────────────►   compute divergence across clients
                   ◄──────────────────   BYE ×3, 50 ms apart
```

From the four timestamps:

```
RTT    = (t4 - t1) - (t3 - t2)
offset = ((t2 - t1) + (t3 - t4)) / 2       # = server clock - client clock
local deadline = server target - offset
```

**Original mechanisms**

1. **Rolling min-RTT average offset.** Each client keeps its last **16** samples
   and uses the **mean offset of the 4 lowest-RTT samples** (`--offset-mode avg`).
   A low RTT means little queueing on either leg, so those samples carry the
   least error, and averaging four of them cuts the noise one sample still has.
   `--offset-mode min` keeps the Phase 1 filter (the single lowest-RTT sample)
   for comparison.
2. **Adaptive sync rate.** 50 ms burst while the window fills, then one round
   every **1 s** on a calm link, or every **250 ms** when the RTT spread in the
   window exceeds 2 ms.
3. **Redundant copies instead of retransmission.** The lead time (300–1000 ms) is
   too short for timeout-and-retransmit, so the server sends every `EXECUTE_AT`
   **3 times, 100 ms apart**, and the client sends every `ACTION_CONFIRM` **3
   times (0 / 100 / 200 ms)**. Both sides drop duplicates by `cmd_id`; a duplicate
   is never counted as a deadline miss. With independent 5% loss, all 3 copies
   are lost with probability 0.05³ ≈ 0.0125%.

A command that arrives after its deadline is **dropped, never executed**, logged,
and reported to the server with status `dropped_late`.

### Header (v2: 18 bytes, network byte order, `struct` format `!BBBBIQH`)

| Offset | Field | Size | Notes |
|---|---|---|---|
| 0 | Protocol_ID | 1 B | magic `0xCD` |
| 1 | Version \| MsgType | 1 B | high 4 bits = version (**2**), low 4 bits = type |
| 2 | Client_ID | 1 B | 0 = server, 1–4 = clients |
| 3 | Flags | 1 B | reserved (0) |
| 4 | Seq_Num | 4 B | per sender, starts at 1 |
| 8 | Timestamp | 8 B | send time, µs, monotonic clock |
| 16 | **Action_Cmd** | 2 B | action of an `EXECUTE_AT`, echoed in its `ACTION_CONFIRM`; 0 otherwise |

Version-1 packets are rejected. Malformed packets (bad magic, version, type or
length, or a payload over 256 B) are logged and **dropped silently**: the server
never answers them, so it cannot be used for reflection. `ERROR` is used only for
registration problems.

### Messages

| Type | Name | Direction | Payload | Total |
|---|---|---|---|---|
| 0 | HELLO | client → server | none | 18 B |
| 1 | HELLO_ACK | server → client | none | 18 B |
| 2 | SYNC_REQ | client → server | none (header timestamp = t1) | 18 B |
| 3 | SYNC_RESP | server → client | t1, t2, t3 (24 B) | 42 B |
| 4 | EXECUTE_AT | server → client | cmd_id, target_us (12 B); action in the header | 30 B |
| 5 | ACTION_CONFIRM | client → server | cmd_id, exec_us, true_exec_us, offset_us, status (29 B); action echoed in the header | 47 B |
| 6 | ERROR | server → client | error code (2 B) | 20 B |
| 7 | BYE | server → client | none | 18 B |

---

## Repository layout

```
cddap/
  protocol.py        v2 header + message pack/parse, constants             (A)
  logger.py          CSV log of every packet sent/received                 (B)
  server.py          time authority, command broadcaster, summary.csv      (B)
  client.py          sync, offset filter, deadline execution, exit codes   (C)
tests/
  test_protocol.py         wire format and error rules                    (A)
  test_client_filter.py    offset estimator                               (C)
  test_client_behaviour.py sync CSV, redundant confirms, exit codes       (C)
scripts/
  run_baseline.py / .sh    one baseline run, PASS/FAIL                    (B)
  netem.sh                 apply / remove / status a netem scenario on lo (B)
  run_experiments.py / .sh full scenario × seed matrix                    (B)
  aggregate.py             metrics_per_run.csv + metrics_summary.csv      (B)
  plot.py                  the 5 plots in results/plots/                  (B)
docs/
  mini_rfc_final.pdf       Final Mini-RFC, sections 1–9 + appendices (6 pages)  (A)
  technical_report.pdf     Final technical report with embedded plots (6 pages) (A)
  presentation_slides.pdf  Presentation slide deck (9 slides)                   (A)
  mini_rfc_v2.pdf          Phase 2 Mini-RFC, kept for history                   (A)
  mini_rfc_v1.pdf          Phase 1 Mini-RFC, kept for history                   (A)
  proposal.pdf             Phase 1 proposal                                     (A)
  cddap.lua                Wireshark dissector for CDDAP                        (A)
results/                   official Linux runs, pcaps, pcap_excerpts.md, plots  (B)
.github/workflows/experiments.yml   runs the matrix on a Linux VM          (B)
logs/                local test runs (not committed)
```

---

## Running it

**Requirements:** Python 3.10+, standard library only (the plots need
`matplotlib`). Run every command from the repository root. On Windows, use `py`
instead of `python3`.

**1. Start the server**

```bash
python3 -m cddap.server --run-id demo
```

**2. Start four clients** (one terminal each). `--skew-ms` gives each client a
deliberately wrong clock, so the sync has real work to do:

```bash
python3 -m cddap.client --id 1 --skew-ms=0    --run-id demo
python3 -m cddap.client --id 2 --skew-ms=137  --run-id demo
python3 -m cddap.client --id 3 --skew-ms=-85  --run-id demo
python3 -m cddap.client --id 4 --skew-ms=250  --run-id demo
```

Use the `--skew-ms=-85` form (with `=`) for negative values.

**3. Read the logs** in `logs/demo/`: `server.csv`, `summary.csv`,
`client1.csv` … `client4.csv` and `client1_sync.csv` … `client4_sync.csv`.

### Baseline test (one command)

Starts the server and 4 clients with seeded clock skews, runs 10 commands plus
1 deliberately late command, and prints PASS or FAIL.

```bash
./scripts/run_baseline.sh          # Linux / WSL2, with pcap (needs tcpdump)
py scripts\run_baseline.py         # Windows, no pcap
```

Outputs go to `logs/<timestamp>_seed<seed>/`. Unit tests (56):
`python3 -m unittest discover -s tests -v`.

### Command-line flags

| Program | Flag | Default | Meaning |
|---|---|---|---|
| server | `--host` | `127.0.0.1` | bind address (`0.0.0.0` for a real LAN) |
| server | `--port` | `5005` | UDP port |
| server | `--clients` | `4` | clients to wait for |
| server | `--commands` | `10` | normal `EXECUTE_AT` commands |
| server | `--late-commands` | `0` | extra commands whose deadline has already passed (late-drop test) |
| server | `--lead-ms` | `500` | deadline = send time + lead (300–1000) |
| server | `--interval-ms` | `1000` | gap between commands |
| server | `--repeats` | `3` | copies of every `EXECUTE_AT` |
| server | `--repeat-gap-ms` | `100` | gap between copies |
| server | `--tolerance-ms` | `5.0` | pass threshold for execution divergence |
| server | `--warmup-s` | `3.0` | sync time after the last client joins (the experiments use 6) |
| server | `--confirm-timeout-ms` | `1000` | wait after the deadline and the last copy for missing confirms |
| server | `--seed` | `42` | seed for action codes |
| server | `--run-id` | `manual` | log folder name |
| server | `--log-dir` | `logs` | log root folder |
| client | `--id` | required | client ID, 1–255 (the server accepts 1..`--clients`) |
| client | `--skew-ms` | `0` | fake clock error in ms |
| client | `--server` | `127.0.0.1` | server address |
| client | `--port` | `5005` | server port |
| client | `--run-id` | required | log folder name |
| client | `--log-dir` | `logs` | log root folder |
| client | `--offset-mode` | `avg` | `avg`: mean offset of the 4 lowest-RTT of the last 16 samples · `min`: single lowest-RTT sample (Phase 1 filter) |

### Client outputs

- `clientN.csv` has extra columns `cmd_id, action_cmd, target_local_us, exec_local_us, exec_true_us, error_ms, offset_us, miss_reason` on `ARM`, `EXEC` and deadline-miss rows, and ends with a `STAT SUMMARY` row (executed, misses by reason, duplicates ignored).
- `clientN_sync.csv` has one row per sync round: `round, time_us, rtt_us, raw_offset_us, filtered_offset_us, window_len, sync_period_ms, true_offset_us`. Offset error = `filtered_offset_us − true_offset_us`.
- `miss_reason` is `late` or `no_offset`. Duplicate `EXECUTE_AT` copies are logged as `DROP … duplicate` and never count as misses.

### Client exit codes and error cases

| Code | Meaning | How to trigger it (tested by hand) |
|---|---|---|
| `0` | normal end, BYE received | normal run |
| `1` | no `HELLO_ACK` after 5 tries (500 ms apart) | no server running, wrong `--port`, unresolvable `--server` |
| `2` | server silent for 10 s after registering | kill the server mid-run |
| `3` | server answered `HELLO` with `ERROR` | duplicate `--id` while the first client is running; a 5th client (`--id 5` with `--clients 4`) |
| `4` | invalid command-line arguments | `--id 0` |
| `130` | Ctrl-C | |

A corrupted packet (`echo garbage | nc -u 127.0.0.1 5005`) is logged as `DROP MALFORMED` by the server and as `DROP … malformed` by a client; neither crashes.

---

## Phase 2 experiments

### Network impairment with netem (Linux only)

All scenarios run on the loopback interface `lo`. netem on `lo` delays or drops
every packet once, so `delay 50ms` means 50 ms one way and about 100 ms RTT.
The exact commands are also in [`results/netem_commands.md`](results/netem_commands.md),
and every run's `run_info.txt` records the command and the `tc qdisc show` output.

| Scenario | Apply |
|---|---|
| baseline | none |
| symmetric_delay | `sudo tc qdisc replace dev lo root netem delay 50ms` |
| high_jitter | `sudo tc qdisc replace dev lo root netem delay 40ms 20ms` |
| bursty_loss | `sudo tc qdisc replace dev lo root netem loss 5% 10%` |

```bash
sudo tc qdisc del dev lo root        # remove (the scripts also do this on exit and on Ctrl-C)
tc qdisc show dev lo                 # what is active
./scripts/netem.sh apply high_jitter # same commands through the helper (apply|remove|status)
```

`loss 5% 10%` is 5% loss with 10% correlation between consecutive losses. The
project description's `loss 5% burst 10%` is not valid `tc` syntax.

**Check netem before the first run** (WSL2 kernels sometimes lack `sch_netem`):

```bash
sudo apt install -y iproute2 tcpdump
sudo tc qdisc add dev lo root netem delay 1ms && sudo tc qdisc del dev lo root
```

If this prints `Error: Specified qdisc kind is unknown`, try `sudo modprobe sch_netem`;
if that fails too, use a Linux VM. **Windows:** everything except netem runs
natively (server, clients, tests, baseline). For the impaired scenarios use
WSL2 or a Linux VM; Clumsy can add delay and loss on Windows, but it is not
used for the official results.

### Running the full matrix

```bash
./scripts/run_experiments.sh                                          # 4 scenarios × seeds 1–5 (20 runs)
./scripts/run_experiments.sh --scenarios high_jitter --offset-mode min # estimator comparison → results/high_jitter_min/
./scripts/run_experiments.sh --reps 1 --commands 5 --late-commands 1 --out-dir logs/smoke   # quick smoke test
```

Defaults per run: 50 normal + 2 late commands, 4 clients, `--lead-ms 500`,
`--interval-ms 500`, `--warmup-s 6`, `--repeats 3`, `--repeat-gap-ms 100`,
clock skews up to ±300 ms drawn from the seed. The same seed gives the same
skews and action codes. Other flags: `--scenarios`, `--seeds`, `--no-pcap`,
`--dry-run`. The script exits non-zero if any run fails.

The official results were produced by the GitHub Actions workflow
[`.github/workflows/experiments.yml`](.github/workflows/experiments.yml) on an
Ubuntu VM (netem check, unit tests, baseline, smoke test of all scenarios, then
the full matrix).

### Metrics and plots (one command)

```bash
python3 -m pip install -r requirements-plots.txt
python3 scripts/aggregate.py && python3 scripts/plot.py
```

`aggregate.py` writes `results/metrics_per_run.csv` and
`results/metrics_summary.csv` and prints PASS/FAIL per scenario. `plot.py`
writes the 5 plots to `results/plots/`.

| Metric | Definition | Source |
|---|---|---|
| `execution_divergence_ms` | latest − earliest execution of one command, on the shared unskewed clock | `summary.csv` |
| `calculated_clock_offset` | the filtered offset each client computed; error = calculated − true (−skew) | `clientN_sync.csv` |
| `deadline_miss_count` | normal commands dropped because they arrived after the deadline (deliberate late drops reported separately) | `summary.csv`, client logs |
| `rtt_variance` | population variance of the per-round RTT per client (ms²), plus the standard deviation | `clientN_sync.csv` |

**Statistics rule:** every scenario runs 5 times (seeds 1–5). We report
min / median / max of `execution_divergence_ms` pooled over all 250 normal
commands and of the 5 per-run medians. A scenario passes only if its **max**
is within tolerance.

### Results layout

```
results/
  netem_commands.md   pcap_excerpts.md
  baseline/<YYYYmmdd-HHMMSS>_seed1 … _seed5/
      server.csv  client1.csv … client4.csv  client1_sync.csv … client4_sync.csv
      summary.csv  run_info.txt  console.txt  capture.pcap
  symmetric_delay/  high_jitter/  bursty_loss/  high_jitter_min/   (same layout)
  metrics_per_run.csv   metrics_summary.csv   aggregate_output.txt
  plots/1_divergence_per_scenario.png … 5_rtt_variance.png
```

`summary.csv` columns: `cmd_id, kind, action_cmd, target_us, copies_sent,
executed, dropped_late, missing, action_mismatch, action_unechoed,
execution_divergence_ms, divergence_est_ms, max_abs_error_ms, max_late_ms,
within_tolerance`. Open a `capture.pcap` in Wireshark with the filter
`udp.port == 5005`; load `docs/cddap.lua` to decode the CDDAP fields.

---

## Phase 2 results

Ubuntu VM (GitHub Actions), Linux 7.0 x86_64, Python 3.12, loopback `lo`.
5 runs per scenario × 50 normal commands (+2 deliberate late commands per run).

| Scenario | Tolerance | Divergence, pooled min / median / max (ms) | Per-run medians min / median / max (ms) | Verdict |
|---|---|---|---|---|
| baseline | 5 ms | 0.004 / 0.028 / 0.196 | 0.023 / 0.030 / 0.047 | **PASS** |
| symmetric_delay | 15 ms | 0.017 / 0.053 / 0.786 | 0.040 / 0.053 / 0.060 | **PASS** |
| high_jitter (`avg`) | 25 ms | 0.930 / 5.501 / 14.383 | 4.705 / 5.506 / 5.797 | **PASS** |
| high_jitter (`min`, comparison) | 25 ms | 0.120 / 6.758 / 17.710 | 5.588 / 6.742 / 9.033 | **PASS** |
| bursty_loss | no late execution | 0.010 / 0.029 / 0.297 | 0.026 / 0.031 / 0.037 | **PASS** |

- `deadline_miss_count` (normal commands): **0** in every run. Missing confirms: **0**. Action mismatches: **0**.
- Deliberate late commands: **all dropped** by every client, **0 executed**, in every scenario.
- bursty_loss: 32 of 3,040 `EXECUTE_AT` copies were lost (1.05%), yet **0 commands were missed**; another copy covered every loss.
- **Estimator comparison:** under high jitter the 4-sample average beat the single best sample: worst divergence 14.38 vs 17.71 ms, worst clock-offset error 5.21 vs 8.36 ms.
- **Why jitter widens the spread:** `delay 40ms 20ms` makes the two directions of one exchange unequal (RTT 41–134 ms). The offset formula assumes equal halves, so each sample is off by up to half the difference. The filter reduces that error but cannot remove it. Symmetric delay barely matters (offset error < 0.1 ms) because both halves stay equal.

Plots: [`results/plots/`](results/plots/). Full numbers:
[`results/metrics_summary.csv`](results/metrics_summary.csv).

---

## Team workflow

- **Never commit straight to `main`.** Branch from an up-to-date `main`:
  `git checkout main && git pull && git checkout -b <letter>/<feature>`
  (e.g. `b/baseline-script`, `c/deadline-exec`).
- Each person edits **their own files**. Changes to `protocol.py` go through A,
  because everyone depends on it.
- Open a **pull request**; another teammate reviews before merging.
- Commit messages say what changed: `server: answer SYNC_REQ with t2/t3`.
- Before a PR: pull `main` into your branch and run the code once.

---

## Phase 1 checklist

- [x] `protocol.py`: header, 8 message types, parser
- [x] `logger.py`: CSV packet log
- [x] Server: HELLO registration, SYNC responses
- [x] Client: HELLO with retry, sync with min-RTT offset filter
- [x] Server: EXECUTE_AT broadcast, ACTION_CONFIRM collection, `summary.csv`, BYE
- [x] Client: deadline execution, late-packet drop, ACTION_CONFIRM, exit on BYE
- [x] `run_baseline.sh` / `run_baseline.py` with pcap capture
- [x] Unit tests for `protocol.py`
- [x] Proposal (≤ 3 pages) and Mini-RFC sections 1–3
- [x] `README.txt` with run instructions
- [x] Demo video link added to `README.txt`

## Phase 2 checklist

- [x] Protocol v2 (18-byte header with `Action_Cmd`), v1 packets rejected (A1)
- [x] Error-case rules written down and tested; malformed packets dropped silently (A2)
- [x] Server sends 3 copies of every `EXECUTE_AT`; client sends 3 copies of every `ACTION_CONFIRM`; duplicates never counted as misses (B1, C3)
- [x] Offset estimator is a rolling min-RTT average, with `min`-mode comparison data (C1, B4)
- [x] Client metric logging: `clientN_sync.csv`, execution columns, misses by reason (C2)
- [x] Client exit codes and error cases tested and documented (C4)
- [x] `netem.sh`, `run_experiments.py`, `aggregate.py`, `plot.py` (B2, B3)
- [x] All four scenarios × 5 seeds × 50 commands (+2 late) run on Linux and pass (B4)
- [x] `results/` with logs, `summary.csv`, sync CSVs, pcaps, `netem_commands.md`, metrics and plots
- [x] Mini-RFC v2 with §4–7, draft §8–9 and pcap appendix; Wireshark dissector (A3)
- [x] Mini-RFC pcap excerpts and variance text updated from the official Linux runs (A4)
- [x] `README.txt` and `README.md` updated for Phase 2 (C6)
- [x] 56 unit tests pass

## Phase 3 checklist

- [x] Final Mini-RFC (`docs/mini_rfc_final.pdf`, 6 pages — within 5–8 page limit)
- [x] Technical report (`docs/technical_report.pdf`, 6 pages — within 6–8 page limit, all 5 plots embedded)
- [x] Presentation slides (`docs/presentation_slides.pdf`, 9 slides — within 8–10 slide limit)
- [x] Clean code, reproducible experiment & plotting scripts, Wireshark dissector, 56 unit tests passing
- [x] `README.txt` and `README.md` updated for Phase 3 (video link placed only inside `README.txt`)
