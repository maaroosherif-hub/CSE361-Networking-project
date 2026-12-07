# netem commands used for the Phase 2 experiments

All scenarios run on the loopback interface `lo` (Linux, WSL2 or a Linux VM).
netem on `lo` delays or drops every packet once, so `delay 50ms` means 50 ms
one way and about 100 ms round trip.

`scripts/netem.sh` holds these commands and `scripts/run_experiments.py` calls it
for every run. Each run's `run_info.txt` records the exact command and the
`tc qdisc show dev lo` output.

| Scenario | Apply | Pass rule |
|---|---|---|
| baseline | none (`sudo tc qdisc del dev lo root`) | divergence ≤ 5 ms |
| symmetric_delay | `sudo tc qdisc replace dev lo root netem delay 50ms` | divergence ≤ 15 ms |
| high_jitter | `sudo tc qdisc replace dev lo root netem delay 40ms 20ms` | divergence ≤ 25 ms |
| bursty_loss | `sudo tc qdisc replace dev lo root netem loss 5% 10%` | no execution after the deadline; late packets dropped and logged |

Remove after a run (also done automatically, even after Ctrl-C):

```bash
sudo tc qdisc del dev lo root
```

Check what is active:

```bash
tc qdisc show dev lo
```

Check that the kernel has netem before the first run:

```bash
sudo tc qdisc add dev lo root netem delay 1ms && sudo tc qdisc del dev lo root
```

If this prints `Error: Specified qdisc kind is unknown`, the kernel has no netem
module (some WSL2 kernels). Use a Linux VM.

`bursty_loss` uses `loss 5% 10%`: 5% loss with 10% correlation between
consecutive losses. The project description's `loss 5% burst 10%` is not valid
`tc` syntax; see the Mini-RFC limitations.

## Windows

netem does not exist on Windows. Only `baseline` runs natively
(`py scripts\run_experiments.py --scenarios baseline`). For the impaired
scenarios, use WSL2 or a Linux VM, or Clumsy (https://jagt.github.io/clumsy/)
on the loopback adapter for manual tests.
