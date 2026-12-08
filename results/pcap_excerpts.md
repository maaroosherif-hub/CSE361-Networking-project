# Annotated Pcap Excerpts & Scenario Variance Analysis (Task A4)

All excerpts below come directly from the official Phase 2 Ubuntu Linux 7.0 (`lo`) `capture.pcap` files in `results/`.
- **Wireshark display filter:** `udp.port == 5005` (or `cddap` after loading `docs/cddap.lua`: `wireshark -X lua_script:docs/cddap.lua <path>/capture.pcap`).
- **Frame encapsulation:** Ethernet (`14 B`) + IPv4 (`20 B`) + UDP (`8 B`) = **42-byte header prefix**; CDDAP payload bytes start at frame offset `0x2a` (shown below as CDDAP byte offsets `00..N`).

---

## 1. Common CDDAP v2 Byte-Offset Map

| CDDAP Bytes | Frame Bytes | struct | Field | Notes |
|---|---|---|---|---|
| `0` | `42` | `B` | `Protocol_ID` | `0xcd` |
| `1` | `43` | `B` | `Version \| MsgType` | `0x20`=HELLO, `0x21`=HELLO_ACK, `0x22`=SYNC_REQ, `0x23`=SYNC_RESP, `0x24`=EXECUTE_AT, `0x25`=ACTION_CONFIRM, `0x26`=ERROR, `0x27`=BYE |
| `2` | `44` | `B` | `Client_ID` | `0x00` = server, `0x01..0x04` = clients 1–4 |
| `3` | `45` | `B` | `Flags` | `0x00` (reserved) |
| `4..7` | `46..49` | `!I` | `Seq_Num` | Per-sender monotonic packet sequence number |
| `8..15` | `50..57` | `!Q` | `Timestamp` | Sender clock at send time (µs) |
| `16..17` | `58..59` | `!H` | `Action_Cmd` | 16-bit action code on `EXECUTE_AT` & echoed on `ACTION_CONFIRM`; `0x0000` otherwise |
| `18..` | `60..` | varies | Payload | `0 B` (HELLO/ACK/SYNC_REQ/BYE), `24 B` (`!QQQ` SYNC_RESP), `12 B` (`!IQ` EXECUTE_AT), `29 B` (`!IQQqB` ACTION_CONFIRM), `2 B` (`!H` ERROR) |

---

## 2. Annotated Pcap Excerpts by Scenario (Seed 1 Runs)

### 2.1 `baseline` — `results/baseline/20261207-223844_seed1/capture.pcap`
Clean loopback (`no netem`), Client 1 (`127.0.0.1:53532`, artificial skew `-163 ms`, true offset `+163,000 µs`):

```text
Frame #41 (+0.200905 s) 127.0.0.1:53532 -> 127.0.0.1:5005  SYNC_REQ (18 B CDDAP)
  [00..17] cd 22 01 00  00 00 00 06  00 00 00 00 07 1d 45 43  00 00
           magic=0xcd | ver=2,type=2 | cid=1 | flags=0 | seq=6 | ts(t1)=119,358,787 us | act=0x0000

Frame #47 (+0.201235 s) 127.0.0.1:5005  -> 127.0.0.1:53532 SYNC_RESP (42 B CDDAP)
  [00..17] cd 23 00 00  00 00 00 17  00 00 00 00 07 1f c3 55  00 00
           hdr: ver=2,type=3 | cid=0 | seq=23 | ts(t3)=119,522,133 us | act=0x0000
  [18..41] 00000000071d4543  00000000071fc34a  00000000071fc355
           pay: t1=119,358,787 us | t2=119,522,122 us | t3=119,522,133 us (server dwell = 11 us)

Frame #185 (+6.015517 s), Frame #189 (+6.116703 s), Frame #193 (+6.217940 s)  EXECUTE_AT x3 (30 B each)
  [00..17] cd 24 00 00  00 00 00 5d  00 00 00 00 07 78 7b 28  22 66   (Frame #185: Copy 1/3, seq=93, act=0x2266=8806)
  [18..29] 00 00 00 01  00 00 00 00 07 80 1c 1c                        (cmd_id=1, target=125,836,316 us)
  -> Frame #189 (seq=97, Copy 2/3) & Frame #193 (seq=101, Copy 3/3) arrive +101.2 ms & +202.4 ms later -> deduplicated.

Frame #200 (+6.515530 s), Frame #207 (+6.615782 s), Frame #215 (+6.715784 s)  ACTION_CONFIRM x3 (47 B each)
  [00..17] cd 25 01 00  00 00 00 18  00 00 00 00 07 7d 9f 95  22 66   (Frame #200: Copy 1/3, cid=1, seq=24, echoed act=0x2266)
  [18..46] 00000001  0000000007801c1d  0000000007801beb  0000000000027cea  00
           cmd_id=1 | exec_est=125,836,317 (+1 us) | true_exec=125,836,267 (-49 us) | offset=+163,050 us | status=0 (EXECUTED)
```

### 2.2 `symmetric_delay` — `results/symmetric_delay/20261207-224143_seed1/capture.pcap`
`tc qdisc replace dev lo root netem delay 50ms` (50 ms per leg = ~100 ms RTT), Client 1 (`127.0.0.1:54403`, skew `-163 ms`):

```text
Frame #43 (+0.505588 s) 127.0.0.1:54403 -> 127.0.0.1:5005  SYNC_REQ  (18 B) seq=6,  t1=299,414,768 us
Frame #47 (+0.558013 s) 127.0.0.1:5005  -> 127.0.0.1:54403 SYNC_RESP (42 B) seq=23, t1=299,414,768, t2=299,630,205, t3=299,630,217
  -> Notice Frame #47 arrives +52.4 ms after Frame #43 in the pcap (already delayed 50 ms on the forward leg + 50 ms on the reverse leg).
  -> Equal 50 ms forward and reverse delays cancel out in ((t2 - t1) + (t3 - t4)) / 2: filtered offset = +163,001 us (1 us error!).
Frame #257 (+6.064623 s), #261 (+6.165808 s), #269 (+6.267007 s): EXECUTE_AT cmd=1 copies 1..3 (seq=129, 133, 137, act=0x2266).
Frame #278 (+6.564650 s): ACTION_CONFIRM cmd=1 copy 1/3 (seq=34) -> true_exec=305,636,697 us == target_us (0 us error!).
```

### 2.3 `high_jitter` — `results/high_jitter/20261207-224445_seed1/capture.pcap`
`tc qdisc replace dev lo root netem delay 40ms 20ms`, Client 1 (`127.0.0.1:42169`, skew `-163 ms`):

```text
Frame #1  (+0.000000 s) 127.0.0.1:42169 -> 127.0.0.1:5005  HELLO     (18 B) cid=1, seq=1, ts=480,537,408 us
Frame #5  (+0.040319 s) 127.0.0.1:5005  -> 127.0.0.1:42169 HELLO_ACK (18 B) cid=0, seq=1, ts=480,721,673 us
Frame #37 (+0.354328 s) 127.0.0.1:42169 -> 127.0.0.1:5005  SYNC_REQ  (18 B) cid=1, seq=6, t1=480,874,191 us
Frame #41 (+0.396953 s) 127.0.0.1:5005  -> 127.0.0.1:42169 SYNC_RESP (42 B) cid=0, seq=20
  [00..17] cd 23 00 00  00 00 00 14  00 00 00 00 1c ac a2 dd  00 00
  [18..41] 000000001ca98ecf  000000001caca2c8  000000001caca2dd   (t1=480,874,191 | t2=481,075,912 | t3=481,075,933)
  -> Round 5 RTT = 81,309 us, raw_offset = +161,066 us; after 16 samples RTT spread > 2 ms triggers 250 ms fast sync,
     and by Round 36 the best-4-of-16 average converges to +162,954 us (-46 us from ground truth +163,000 us).

Frame #295 (+6.102961 s), #300 (+6.184770 s), #309 (+6.317577 s): EXECUTE_AT cmd=1 copies 1..3 (seq=145, 152, 157, act=0x2266)
  -> Notice jittered inter-copy arrival gaps (+81.8 ms, +132.8 ms instead of 100.0 ms). Copy 1 arms cmd=1; Copies 2 & 3 deduplicated.
Frame #326 (+6.604422 s): ACTION_CONFIRM cmd=1 copy 1/3 (seq=40, act=0x2266, offset=+162,954 us, true_exec=487,276,991 us, +47 us).
Frame #2281 (+31.325306 s) -> Frame #2293 (+31.370748 s): Deliberate late command cmd=51 (target 500 ms in past) -> DROPPED_LATE (status=1).
```

### 2.4 `bursty_loss` (Lost Copy 1 Recovered by Copy 2) — `results/bursty_loss/20261207-224746_seed1/capture.pcap`
`tc qdisc replace dev lo root netem loss 5% 10%`, **Command 41 (`action_cmd = 1668 = 0x0684`, `target_us = 689,107,747`) to Client 2 (`127.0.0.1:42820`, skew `+282 ms`, true offset `-282,000 µs`)**:

- In `server.csv`, the server transmits all 3 copies of `cmd_id=41` to Client 2:
  - **Copy 1/3 (`seq=652`, sent at `688,607,799 µs`):** **DROPPED by `netem loss 5% 10%`** in the `lo` egress qdisc — absent from `capture.pcap` and never received by Client 2.
  - **Copy 2/3 (`seq=656`, sent +100 ms later at `688,708,028 µs`):** **DELIVERED** as **Frame #1292**; Client 2 arms `cmd_id=41` with `399.6 ms` remaining before the deadline!
  - **Copy 3/3 (`seq=660`, sent +200 ms later at `688,808,087 µs`):** **DELIVERED** as **Frame #1300**; Client 2 logs `DROP EXECUTE_AT ("duplicate cmd 41")` (not a deadline miss).

```text
[Copy 1/3: seq=652 @ server ts=688,607,799 us]  -- X DROPPED BY NETEM (not present in capture.pcap) --

Frame #1292 (+26.626871 s) 127.0.0.1:5005  -> 127.0.0.1:42820 EXECUTE_AT (30 B) [Copy 2/3 RECOVERS LOSS]
  [00..17] cd 24 00 00  00 00 02 90  00 00 00 00 29 0c d9 bc  06 84
           magic=0xcd | ver=2,type=4 | cid=0 | flags=0 | seq=656 | ts=688,708,028 us | act=0x0684 (1668)
  [18..29] 00 00 00 29  00 00 00 00 29 12 f3 23
           cmd_id=41 (0x29) | target_time_us=689,107,747 us  --> Client 2 ARMs for T_local = 689,389,737 us

Frame #1300 (+26.726925 s) 127.0.0.1:5005  -> 127.0.0.1:42820 EXECUTE_AT (30 B) [Copy 3/3 DEDUPLICATED]
  [00..17] cd 24 00 00  00 00 02 94  00 00 00 00 29 0e 60 97  06 84   (seq=660, same cmd_id=41 -> logged DROP duplicate)
  [18..29] 00 00 00 29  00 00 00 00 29 12 f3 23

Frame #1308 (+27.026689 s) 127.0.0.1:42820 -> 127.0.0.1:5005  ACTION_CONFIRM (47 B) [Copy 1/3, ON-TIME EXECUTION]
  [00..17] cd 25 02 00  00 00 00 a5  00 00 00 00 29 17 40 e9  06 84
           magic=0xcd | ver=2,type=5 | cid=2 | flags=0 | seq=165 | ts=689,389,801 us | echoed act=0x0684
  [18..46] 00000029  000000002912f323  000000002912f319  fffffffffffbb27a  00
           cmd_id=41 | exec_est=689,107,747 (0 us est err) | true_exec=689,107,737 (-10 us) | offset=-281,990 us (int64) | status=0
  ->Followed by Confirm Copies 2/3 & 3/3 in Frame #1319 (seq=166) and Frame #1327 (seq=167).
  ->All 4 clients executed cmd 41 with 0.036 ms true divergence across the cluster!
```

---

## 3. Variance Explanation per Scenario (Decision D7)

| Scenario | Pooled Divergence min / med / max (ms) | Per-Run Medians min / med / max (ms) | Max Abs Offset Error (ms) | Mean RTT Variance ($\text{ms}^2$) | Verdict |
|---|---|---|---|---|---|
| `baseline` | `0.004 / 0.028 / 0.196` | `0.023 / 0.030 / 0.047` | `0.029 – 0.048` | `0.0033 – 0.0107` | **PASS** (≤ 5 ms) |
| `symmetric_delay` | `0.017 / 0.053 / 0.786` | `0.040 / 0.053 / 0.060` | `0.025 – 0.098` | `0.2261 – 1.7675` | **PASS** (≤ 15 ms) |
| `high_jitter` (`avg`) | `0.930 / 5.501 / 14.383` | `4.705 / 5.506 / 5.797` | `1.714 – 5.206` | `255.27 – 287.59` | **PASS** (≤ 25 ms) |
| `high_jitter_min` (`min`) | `0.120 / 6.758 / 17.710` | `5.588 / 6.742 / 9.033` | `1.843 – 8.362` | `255.71 – 285.93` | **PASS** (comparison) |
| `bursty_loss` | `0.010 / 0.029 / 0.297` | `0.026 / 0.031 / 0.037` | `0.032 – 0.095` | `0.0021 – 0.0081` | **PASS** (0 late exec) |

1. **`baseline` (0.004 / 0.028 / 0.196 ms):** With no `netem` qdisc on `lo`, round-trip times stay around ~80–250 µs (`rtt_std` 0.056–0.102 ms) and forward/reverse leg delays are nearly identical. The ~28 µs median divergence (and rare 0.196 ms tail) comes solely from user-space Python `recvfrom()`/`sendto()` syscall scheduling and the final 20 ms busy-wait loop exit on a shared multi-process VM.
2. **`symmetric_delay` (0.017 / 0.053 / 0.786 ms):** `netem delay 50ms` adds 50 ms to every packet in both directions (~100 ms RTT), which cancels algebraically in $\theta = ((t_2 - t_1) + (t_3 - t_4))/2$, keeping clock-offset error under `0.098 ms`. The slight rise in RTT variance (`0.23–1.77 ms²`) and occasional sub-millisecond spikes (`0.786 ms` max, still 19× inside the 15 ms limit) stem from Linux kernel hrtimer / softirq wakeup batching when releasing queued `netem` packets.
3. **`high_jitter` (`avg`: 0.930 / 5.501 / 14.383 ms vs. `min`: 0.120 / 6.758 / 17.710 ms):** `netem delay 40ms 20ms` draws an independent random delay in `[20, 60] ms` on each leg (observed RTTs ~41–134 ms, `rtt_std` ~16.8 ms, variance ~`284 ms²`), violating path symmetry on individual rounds by up to $|d_{\text{fwd}} - d_{\text{rev}}| \le 40\text{ ms}$ and biasing single-round raw offsets by up to $\pm 20\text{ ms}$. Switching to the 250 ms fast sync rate and averaging the **4 lowest-RTT samples of the last 16** favors exchanges where both legs drew near the 20 ms floor while averaging out residual asymmetry, cutting worst-case offset error from **`8.362 ms` (`min`) to `5.206 ms` (`avg`)** and worst-case divergence from **`17.710 ms` to `14.383 ms`** (well inside ±25 ms).
4. **`bursty_loss` (0.010 / 0.029 / 0.297 ms, 0 normal misses, 0 post-deadline executions):** `netem loss 5% 10%` introduces packet drops without queueing delay, so surviving sync packets still enjoy microsecond-level loopback symmetry (`rtt_variance` `0.0021–0.0081 ms²`, offset error ≤ `0.095 ms`) and baseline-like execution divergence (`0.029 ms` median). Across the 5 runs, 32 of 3,040 `EXECUTE_AT` copies were dropped by `netem`, yet because copies leave at 0 / 100 / 200 ms against a 500 ms lead time, Copy 2 or Copy 3 recovered every single loss ahead of the deadline (`deadline_miss_count = 0`), while all deliberate late commands were dropped and reported with `status = DROPPED_LATE`.
