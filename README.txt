CDDAP - Coordinated Deadline-Driven Action Protocol
CSE361 Computer Networks, Fall 2026 - Project 3 - Phase 3 (Final) submission

Team:
  Member A - Hamzah Elleithy   (24p0379)  - GitHub: hamzahe06         - protocol & documents
  Member B - Abdulrahman Baher (24p0263) - GitHub: Abdulrahman2194   - server & automation
  Member C - Omar Sherif Abdelhalim (24p0255) - GitHub: maaroosherif-hub - client & delivery

DEMO VIDEO (<=10 min): https://drive.google.com/file/d/1vzWTWWimIrokijoPoINPeAAi1F8f8ce-/view?usp=drive_link


1. WHAT THIS IS
---------------
A UDP protocol in which one server (the master clock) tells 4 clients to run an
action at the same absolute time. Each client measures its clock offset and the
round-trip time with a 4-timestamp exchange (t1-t4), converts each EXECUTE_AT
deadline to its own clock, and executes it. Commands that arrive after their
deadline are dropped and reported.

Final Phase 3 documents:
  - Final Mini-RFC (6 pages):        docs/mini_rfc_final.pdf
  - Technical Report (6 pages):      docs/technical_report.pdf
  - Presentation Slides (9 slides):  docs/presentation_slides.pdf
  (docs/mini_rfc_v1.pdf and docs/mini_rfc_v2.pdf are kept for Phase 1/2 history.)

What is new in Phase 2:
  - Protocol v2: 18-byte header; Action_Cmd moved into the header and echoed
    in ACTION_CONFIRM. Version-1 packets are rejected.
  - Offset estimator: mean offset of the 4 lowest-RTT samples out of the last
    16 (--offset-mode avg). --offset-mode min keeps the Phase 1 filter.
  - Redundant copies: the server sends every EXECUTE_AT 3 times, 100 ms apart;
    the client sends every ACTION_CONFIRM 3 times (0 / 100 / 200 ms); BYE is
    sent 3 times, 50 ms apart. Duplicates are ignored and never counted as
    deadline misses.
  - Error handling: malformed packets are logged and dropped silently; client
    exit codes (section 5).
  - Four netem scenarios, 5 runs each, with logs, pcaps, metrics and plots
    (sections 8-10).

Pass rules (execution divergence = latest - earliest execution of a command):
  baseline         no netem          divergence <= 5 ms
  symmetric_delay  delay 50ms        divergence <= 15 ms
  high_jitter      delay 40ms 20ms   divergence <= 25 ms
  bursty_loss      loss 5% 10%       no client ever executes after the deadline;
                                     late packets dropped and logged


2. REQUIREMENTS
---------------
- Python 3.10 or newer, standard library only. Tested on Windows 11 and Linux
  (Ubuntu, Python 3.12).
- For the netem scenarios and the packet capture: Linux (or WSL2 / a Linux VM)
  with tc and tcpdump
      sudo apt install -y iproute2 tcpdump
- For the plots only: matplotlib
      python3 -m pip install -r requirements-plots.txt
- Run every command below from the repository root folder.
  On Windows, type "py" instead of "python3".


3. RUN THE BASELINE TEST (quick check)
--------------------------------------
One command starts the server and 4 clients, runs 10 commands plus 1
deliberately late command, then checks the results.

  Linux / WSL, with pcap capture (asks for your sudo password once):
      ./scripts/run_baseline.sh
      (with a specific Python: PYTHON=python3.12 ./scripts/run_baseline.sh)

  Windows (no capture):
      py scripts\run_baseline.py

  Options (both ways):  --seed 42  --commands 10  --late-commands 1
                        --lead-ms 500  --interval-ms 1000  --warmup-s 3
                        --offset-mode avg|min

The same --seed always gives the same client clock skews and action codes.
The script ends with PASS or FAIL:
  PASS = every normal command executed by all 4 clients within +-5 ms of each
         other, the late command dropped by all 4, and all processes exited 0.


4. OUTPUTS OF ONE RUN
---------------------
Each run creates a folder (logs/<YYYYmmdd-HHMMSS>_seed<seed>/ for the baseline
script, results/<scenario>/<YYYYmmdd-HHMMSS>_seed<seed>/ for the experiments):
  run_info.txt    OS, kernel, Python version, arguments, client skews, and the
                  exact netem command + "tc qdisc show" output
  server.csv      every packet the server sent/received (+ drops)
  client1-4.csv   same for each client (+ sync results, armed commands,
                  executions, deadline misses, final STAT summary row)
  client1-4_sync.csv  one row per completed clock-sync round (see below)
  summary.csv     one row per command (see below)
  console.txt     console output of all processes (experiments only)
  capture.pcap    packet capture (Linux only) - open in Wireshark, filter:
                  udp.port == 5005, and load docs/cddap.lua to decode CDDAP

CSV columns (server.csv, clientN.csv):
  time_us       protocol clock in microseconds (same clock as packet timestamps)
  wall_time_us  normal clock time, to match rows against the pcap
  node, direction (SEND/RECV/DROP/SYNC/ARM/EXEC/STAT/SENDFAIL), msg_type, seq,
  client_id, peer, bytes, note

Extra columns in clientN.csv only (filled on ARM, EXEC and miss rows):
  cmd_id, action_cmd
  target_local_us   deadline on this client's own clock
  exec_local_us     when it actually executed, on this client's clock
  exec_true_us      the same moment on the shared unskewed clock
  error_ms          exec_local - target_local (busy-wait precision)
  offset_us         filtered clock offset used for this command
  miss_reason       "late" (deadline already passed) or "no_offset"
                    (arrived before the first sync). Duplicate EXECUTE_AT
                    copies are logged as DROP "duplicate" and are never misses.

clientN_sync.csv columns (one row per completed sync round):
  round, time_us, rtt_us, raw_offset_us, filtered_offset_us, window_len,
  sync_period_ms, true_offset_us (= -skew, so offset error =
  filtered_offset_us - true_offset_us)

summary.csv columns:
  cmd_id, kind (normal/late), action_cmd, target_us
  copies_sent              EXECUTE_AT copies the server sent
  executed, dropped_late, missing    per-client outcome counts
  action_mismatch          confirms whose echoed Action_Cmd was wrong
  action_unechoed          confirms with no Action_Cmd echo
  execution_divergence_ms  latest minus earliest execution, measured on the
                           shared unskewed clock (the real result)
  divergence_est_ms        the same, from the clients' own estimates
  max_abs_error_ms         worst client distance from the deadline
  max_late_ms              latest execution after the deadline
  within_tolerance         True if divergence <= --tolerance-ms and no client
                           missing


5. RUN BY HAND (one terminal each)
----------------------------------
      python3 -m cddap.server --run-id demo
      python3 -m cddap.client --id 1 --skew-ms=0   --run-id demo
      python3 -m cddap.client --id 2 --skew-ms=137 --run-id demo
      python3 -m cddap.client --id 3 --skew-ms=-85 --run-id demo
      python3 -m cddap.client --id 4 --skew-ms=250 --run-id demo

Use the "--skew-ms=-85" form (with "=") for negative values.

Server flags:
  --host 127.0.0.1    bind address (0.0.0.0 for a real network)
  --port 5005         UDP port
  --clients 4         clients to wait for before starting
  --commands 10       normal EXECUTE_AT commands
  --late-commands 0   extra commands whose deadline has already passed
  --lead-ms 500       deadline = send time + lead (300-1000)
  --interval-ms 1000  gap between commands
  --repeats 3         copies of every EXECUTE_AT
  --repeat-gap-ms 100 gap between copies
  --tolerance-ms 5.0  pass threshold for execution divergence
  --warmup-s 3        sync time after the last client joins (experiments use 6)
  --confirm-timeout-ms 1000   wait after a deadline for missing confirms
  --seed 42           seed for action codes
  --run-id manual     log folder name
  --log-dir logs

Client flags:
  --id N              client id, 1-255 (required; the server accepts 1..--clients)
  --skew-ms N         artificial clock error in ms (default 0)
  --server 127.0.0.1  server address
  --port 5005         server port
  --run-id NAME       log folder name (required, same as the server's)
  --log-dir logs
  --offset-mode avg   avg: mean offset of the 4 lowest-RTT of the last 16
                      sync samples (default); min: the single lowest-RTT
                      sample (Phase 1 filter, kept for comparison)

Client exit codes and error handling (each case tested by hand):
  0    normal end (BYE received)
  1    no HELLO_ACK after 5 tries, 500 ms apart
  2    registered, then the server was silent for 10 s
  3    the server rejected HELLO with ERROR
  4    invalid command-line arguments
  130  stopped with Ctrl-C

  No server running         -> 5 HELLOs over ~2.5 s, then exit 1
  Wrong port                -> same as no server: exit 1
  Duplicate client id       -> server logs SEND ERROR "already registered",
                               client exits 3; the first client keeps running
  5th client (--id 5)       -> server logs SEND ERROR "out of range", exit 3
  Server killed mid-run     -> client exits 2 after 10 s of silence
  Corrupted packet          -> e.g.  echo garbage | nc -u 127.0.0.1 5005
                               the server logs DROP MALFORMED and keeps running;
                               a client logs DROP "malformed" and keeps running
  Unresolvable --server     -> each send is logged as SENDFAIL, then exit 1

The server never answers a malformed packet (no reflection); ERROR is sent
only for registration problems (unknown or duplicate client id).


6. UNIT TESTS
-------------
      python3 -m unittest discover -s tests -v
56 tests: wire format and error rules (test_protocol.py), the offset
estimator (test_client_filter.py), sync CSV, redundant confirms and exit
codes (test_client_behaviour.py).


7. REPOSITORY LAYOUT
--------------------
  cddap/protocol.py    v2 message formats, pack/parse (18-byte header)
  cddap/logger.py      CSV packet logger
  cddap/server.py      time authority, command broadcaster (3 copies),
                       divergence summary
  cddap/client.py      sync (rolling min-RTT average, adaptive rate), deadline
                       execution, redundant confirms, exit codes
  tests/               unit tests (protocol, offset filter, client behaviour)
  scripts/run_baseline.py / .sh      one baseline run, PASS/FAIL
  scripts/netem.sh                   apply|remove|status a netem scenario on lo
  scripts/run_experiments.py / .sh   full scenario x seed matrix
  scripts/aggregate.py               metrics_per_run.csv, metrics_summary.csv
  scripts/plot.py                    the 5 plots in results/plots/
  docs/                mini_rfc_final.pdf (final RFC, 6 pages),
                       technical_report.pdf (6 pages),
                       presentation_slides.pdf (9 slides),
                       mini_rfc_v2.pdf, mini_rfc_v1.pdf, proposal.pdf,
                       cddap.lua (Wireshark dissector)
  results/             official Linux runs, pcaps, pcap_excerpts.md, metrics
                       and plots (section 10)
  .github/workflows/experiments.yml  runs the full matrix on an Ubuntu VM


8. NETWORK IMPAIRMENT (netem, Linux only)
-----------------------------------------
All scenarios run on the loopback interface lo. netem on lo delays or drops
every packet once, so "delay 50ms" means 50 ms one way and ~100 ms round trip.
The same list is in results/netem_commands.md.

  Check netem works first (some WSL2 kernels lack the sch_netem module):
      sudo tc qdisc add dev lo root netem delay 1ms && sudo tc qdisc del dev lo root
  If it prints "Specified qdisc kind is unknown", try  sudo modprobe sch_netem ;
  if that also fails, use a Linux VM.

  Apply (one at a time):
      baseline          (none)
      symmetric_delay   sudo tc qdisc replace dev lo root netem delay 50ms
      high_jitter       sudo tc qdisc replace dev lo root netem delay 40ms 20ms
      bursty_loss       sudo tc qdisc replace dev lo root netem loss 5% 10%
  Status:   tc qdisc show dev lo
  Remove:   sudo tc qdisc del dev lo root

  The same through the helper script:
      ./scripts/netem.sh apply high_jitter
      ./scripts/netem.sh status
      ./scripts/netem.sh remove
  The experiment scripts remove netem automatically on exit, even after Ctrl-C.

"loss 5% 10%" means 5% loss with 10% correlation between consecutive losses
(the description's "loss 5% burst 10%" is not valid tc syntax).

Windows: the server, clients, tests and baseline run natively. netem does not
exist on Windows; use WSL2 or a Linux VM for the impaired scenarios. (Clumsy
can add delay/loss on Windows but was not used for the official results.)


9. RUN THE FULL EXPERIMENT MATRIX AND REGENERATE THE PLOTS (Linux)
------------------------------------------------------------------
  All 4 scenarios x seeds 1-5 (20 runs, ~15 min):
      ./scripts/run_experiments.sh
  Estimator comparison, high jitter with the Phase 1 filter (5 runs,
  written to results/high_jitter_min/):
      ./scripts/run_experiments.sh --scenarios high_jitter --offset-mode min
  Quick smoke test of every scenario into a scratch folder:
      ./scripts/run_experiments.sh --reps 1 --commands 5 --late-commands 1 --out-dir logs/smoke

  Defaults per run: 50 normal + 2 late commands, 4 clients, --lead-ms 500,
  --interval-ms 500, --warmup-s 6, --repeats 3, --repeat-gap-ms 100, client
  clock skews up to +-300 ms drawn from the seed. Other flags: --scenarios,
  --seeds, --reps, --no-pcap, --dry-run. Exits non-zero if any run fails.

  Metrics and plots (one command):
      python3 scripts/aggregate.py && python3 scripts/plot.py

  Metrics (exact names):
    execution_divergence_ms   latest - earliest execution per command, shared
                              unskewed clock                   (summary.csv)
    calculated_clock_offset   filtered offset of each client; error =
                              calculated - true (-skew)        (clientN_sync.csv)
    deadline_miss_count       normal commands dropped as late; deliberate late
                              drops are reported separately    (summary.csv)
    rtt_variance              variance of the per-round RTT per client, ms^2,
                              plus the standard deviation      (clientN_sync.csv)
  Statistics: 5 runs per scenario; min / median / max of the divergence pooled
  over all 250 normal commands and of the 5 per-run medians. A scenario passes
  only if its max is within tolerance.

  Results layout:
    results/netem_commands.md
    results/<scenario>/<YYYYmmdd-HHMMSS>_seed1 ... _seed5/   (files of section 4)
        scenarios: baseline, symmetric_delay, high_jitter, bursty_loss,
                   high_jitter_min
    results/metrics_per_run.csv     one row per run
    results/metrics_summary.csv     min/median/max per scenario + verdict
    results/aggregate_output.txt    the PASS/FAIL table
    results/plots/1_divergence_per_scenario.png  2_divergence_vs_jitter.png
                  3_deadline_misses.png  4_offset_error_over_time.png
                  5_rtt_variance.png


10. RESULTS (official runs)
---------------------------
Ubuntu VM (GitHub Actions), Linux 7.0 x86_64, Python 3.12, loopback lo.
5 runs per scenario, 50 normal + 2 late commands per run.

  Execution divergence, ms (pooled over 250 commands: min / median / max)
    baseline          0.004 / 0.028 / 0.196    tolerance 5    PASS
    symmetric_delay   0.017 / 0.053 / 0.786    tolerance 15   PASS
    high_jitter       0.930 / 5.501 / 14.383   tolerance 25   PASS
    high_jitter_min   0.120 / 6.758 / 17.710   tolerance 25   PASS (comparison)
    bursty_loss       0.010 / 0.029 / 0.297    no late execution   PASS

  - deadline_miss_count for normal commands: 0 in every run; 0 missing
    confirms; 0 action mismatches.
  - Every deliberate late command was dropped by every client (0 executed).
  - bursty_loss: 32 of 3,040 EXECUTE_AT copies were lost (1.05%), but no
    command was missed: another copy always got through.
  - The averaged estimator beat the Phase 1 single-sample filter under high
    jitter: worst divergence 14.38 vs 17.71 ms, worst clock-offset error
    5.21 vs 8.36 ms.
  - Jitter makes the two directions of one sync exchange unequal (RTT
    41-134 ms); the offset formula assumes equal halves, so each sample is off
    by up to half the difference. The filter reduces this error but cannot
    remove it, which is why high_jitter has the widest spread.
