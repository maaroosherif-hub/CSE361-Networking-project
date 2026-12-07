from __future__ import annotations

import sys

if sys.version_info < (3, 10):
    sys.exit("CDDAP requires Python 3.10 or newer")

import argparse
import csv
import heapq
import itertools
import os
import select
import socket
from collections import deque

from cddap.logger import PacketLogger
from cddap.protocol import (
    now_us, DEFAULT_PORT, MsgType, ProtocolError,
    STATUS_DROPPED_LATE, STATUS_EXECUTED,
    build_action_confirm, build_hello, build_sync_req, parse_packet,
)

# ---- exit codes (task C4) ----
EXIT_OK = 0              # ran until BYE
EXIT_NO_HELLO_ACK = 1    # no HELLO_ACK after HELLO_MAX_TRIES (no server / wrong port / bad address)
EXIT_SERVER_SILENT = 2   # registered, then nothing from the server for SERVER_SILENT_EXIT_US
EXIT_REJECTED = 3        # server answered HELLO with ERROR (id out of range / already taken)
EXIT_BAD_ARGS = 4        # invalid command-line arguments (argparse would use 2)
EXIT_INTERRUPTED = 130   # Ctrl-C

# ---- redundant ACTION_CONFIRM (decision D2, task C3) ----
CONFIRM_COPIES = 3           # every confirm is sent 3 times...
CONFIRM_GAP_US = 100_000     # ...at 0 / 100 / 200 ms. The server ignores duplicates.

# ---- deadline-miss reasons (task C2). Duplicates are never misses. ----
MISS_LATE = "late"            # deadline already passed when EXECUTE_AT arrived
MISS_NO_OFFSET = "no_offset"  # EXECUTE_AT arrived before the first sync sample
MISS_REASONS = (MISS_LATE, MISS_NO_OFFSET)

# extra columns in clientN.csv (after logger.COLUMNS); filled on EXEC and miss rows
CLIENT_LOG_COLUMNS = ("cmd_id", "action_cmd", "target_local_us", "exec_local_us",
                      "exec_true_us", "error_ms", "offset_us", "miss_reason")

# clientN_sync.csv: one row per completed sync round.
# true_offset_us (= -skew) is ground truth, so offset error = filtered - true.
SYNC_CSV_COLUMNS = ("round", "time_us", "rtt_us", "raw_offset_us", "filtered_offset_us",
                    "window_len", "sync_period_ms", "true_offset_us")

HELLO_RETRY_US = 500_000   # wait 500 ms for HELLO_ACK before resending
HELLO_MAX_TRIES = 5        # give up after 5 HELLOs
SYNC_TIMEOUT_US = 500_000  # a SYNC_RESP later than this counts as lost

SYNC_WINDOW = 16             # keep the last 16 samples
BEST_SAMPLES = 4             # "avg" mode: mean offset of the 4 lowest-RTT samples
OFFSET_MODES = ("avg", "min")
SYNC_BURST_GAP_US = 50_000   # initial burst: fill the window, 50 ms apart
SYNC_PERIOD_US = 1_000_000   # after that: one round every 1 s while the link is calm...
SYNC_FAST_PERIOD_US = 250_000    # ...or every 250 ms while RTT is jumpy
RTT_JITTER_THRESHOLD_US = 2_000  # window RTT spread above this = "jumpy"

SPIN_US = 20_000         # stop sleeping this long before a deadline and busy-wait the rest.
                         # select()/sleep can overshoot by up to ~15 ms on Windows, so
                         # the margin must be bigger than that.
SERVER_SILENT_EXIT_US = 10_000_000   # no packet from the server for 10 s -> assume it is gone
MAX_WAIT_S = 0.05        # never block longer than this, so timers are checked often


class OffsetFilter:
    """Original mechanism #1: rolling min-RTT average offset.

    Keeps the last SYNC_WINDOW (rtt, offset) samples. In "avg" mode (default)
    the offset is the mean of the offsets of the BEST_SAMPLES lowest-RTT
    samples in the window (fewer if the window holds fewer). In "min" mode
    (the Phase 1 filter, kept for comparison) it is the single lowest-RTT one.

    Why low RTT: the offset formula assumes the path takes equally long in
    both directions. Extra delay almost always lands on ONE direction (a queue,
    a scheduler pause), and it shifts the offset by half that delay. A low RTT
    means there was little extra delay on either leg, so little room for error.
    Why average: a single sample still carries some residual noise; averaging
    the few best ones cuts it while high-RTT outliers stay excluded.
    """

    def __init__(self, size=SYNC_WINDOW, mode="avg", best_n=BEST_SAMPLES):
        if mode not in OFFSET_MODES:
            raise ValueError(f"offset mode must be one of {OFFSET_MODES}, got {mode!r}")
        self.samples = deque(maxlen=size)   # oldest drops out automatically
        self.mode = mode
        self.best_n = best_n

    def add(self, rtt_us, offset_us):
        self.samples.append((rtt_us, offset_us))

    def offset(self):
        """Filtered offset in integer us, or None if there are no samples."""
        if not self.samples:
            return None
        if self.mode == "min":
            return self.best()[1]
        best = sorted(self.samples, key=lambda s: s[0])[:self.best_n]
        return round(sum(s[1] for s in best) / len(best))

    def best(self):
        """(rtt_us, offset_us) of the lowest-RTT sample, or None if empty."""
        if not self.samples:
            return None
        return min(self.samples, key=lambda s: s[0])

    def full(self):
        return len(self.samples) == self.samples.maxlen

    def rtt_spread_us(self):
        rtts = [s[0] for s in self.samples]
        return max(rtts) - min(rtts) if rtts else 0


class _ArgParser(argparse.ArgumentParser):
    """argparse exits with 2 on a usage error, which would collide with
    EXIT_SERVER_SILENT. Use our own EXIT_BAD_ARGS instead."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(EXIT_BAD_ARGS, f"{self.prog}: error: {message}\n")


def client_id_arg(text):
    value = int(text)
    if not 1 <= value <= 255:        # Client_ID is one byte; 0 is the server
        raise argparse.ArgumentTypeError("client id must be 1-255")
    return value


def parse_args(argv=None):
    parser = _ArgParser(description="CDDAP client")
    parser.add_argument("--id", type=client_id_arg, required=True,
                        help="client id (1-255; the server accepts 1..its --clients)")
    parser.add_argument("--skew-ms", type=int, default=0,
                        help="fake clock error in ms, added to this client's clock")
    parser.add_argument("--server", type=str, default="127.0.0.1",
                        help="server IP address")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help="server UDP port")
    parser.add_argument("--run-id", type=str, required=True,
                        help="run folder name, logs go to <log-dir>/<run-id>/")
    parser.add_argument("--log-dir", type=str, default="logs")
    parser.add_argument("--offset-mode", choices=OFFSET_MODES, default="avg",
                        help="avg: mean of the 4 lowest-RTT samples (default); "
                             "min: single lowest-RTT sample (Phase 1 filter)")
    return parser.parse_args(argv)


def send_packet(sock, log, pkt, addr, msg_type, seq, client_id, note=""):
    """sendto() + one SEND row in the log. Every packet goes through here.
    A failed sendto (unresolvable address, no route, Windows ICMP reset) is
    logged as SENDFAIL and returns False instead of crashing the client."""
    try:
        sock.sendto(pkt, addr)
    except OSError as e:
        log.log("SENDFAIL", msg_type, seq, client_id, addr, len(pkt), f"{note} {e}".strip())
        return False
    log.log("SEND", msg_type, seq, client_id, addr, len(pkt), note)
    return True


def recv_until(sock, deadline_us, local_clock_us):
    """Wait for ONE packet, but never past deadline_us (local clock).
    Returns (data, addr, recv_time_us), or None if the deadline passed first.
    recv_time_us is read the instant recvfrom returns - before any parsing or
    logging - because that work would otherwise be counted as network delay."""
    while True:
        remaining_us = deadline_us - local_clock_us()
        if remaining_us <= 0:
            return None
        sock.settimeout(remaining_us / 1_000_000)   # settimeout wants seconds
        try:
            data, addr = sock.recvfrom(2048)
            return data, addr, local_clock_us()
        except socket.timeout:
            return None
        except ConnectionResetError:
            # Windows only: server port closed -> ICMP "port unreachable" shows up
            # as an error on the next recvfrom. Treat it like "no reply yet" and
            # keep waiting until the deadline, so HELLO retries stay 500 ms apart
            # on Windows exactly as on Linux.
            continue


def check_packet(log, data, addr, server_addr):
    """Validate one received datagram. Returns (msg_type, msg), or None after
    logging a DROP for malformed packets and packets from strangers."""
    if addr != server_addr:
        log.log("DROP", "?", "", "", addr, len(data), "not from server")
        return None
    try:
        msg_type, msg = parse_packet(data)
    except ProtocolError as e:
        log.log("DROP", "?", "", "", addr, len(data), f"malformed: {e}")
        return None
    log.log("RECV", msg_type, msg.seq, 0, addr, len(data))
    return msg_type, msg


def recv_packet(sock, log, deadline_us, local_clock_us, server_addr):
    """Wait for one valid packet from the server, logging everything that arrives.
    Returns (msg_type, msg, recv_time_us), or None if the deadline passed.
    Malformed packets and packets from strangers are logged as DROP and skipped."""
    while True:
        got = recv_until(sock, deadline_us, local_clock_us)
        if got is None:
            return None
        data, addr, recv_time_us = got
        checked = check_packet(log, data, addr, server_addr)
        if checked is not None:
            return (*checked, recv_time_us)


def do_hello(sock, log, server_addr, client_id, seq, local_clock_us):
    """Send HELLO, wait for HELLO_ACK. Retry every 500 ms, max 5 tries.
    Returns EXIT_OK when acknowledged, EXIT_REJECTED when the server answered
    with ERROR (id out of range or already taken), EXIT_NO_HELLO_ACK otherwise."""
    for attempt in range(1, HELLO_MAX_TRIES + 1):
        s = next(seq)
        send_packet(sock, log, build_hello(client_id, s, local_clock_us()),
                    server_addr, MsgType.HELLO, s, client_id,
                    note=f"try {attempt}/{HELLO_MAX_TRIES}")
        print(f"[client {client_id}] HELLO sent (try {attempt}/{HELLO_MAX_TRIES})")

        deadline_us = local_clock_us() + HELLO_RETRY_US
        while True:
            got = recv_packet(sock, log, deadline_us, local_clock_us, server_addr)
            if got is None:
                break                       # 500 ms passed -> resend
            msg_type, msg, _ = got
            if msg_type == MsgType.HELLO_ACK:
                print(f"[client {client_id}] HELLO_ACK received (server seq {msg.seq})")
                return EXIT_OK
            if msg_type == MsgType.ERROR:
                # the server refused us: retrying the same HELLO cannot help
                print(f"[client {client_id}] rejected by server: ERROR code {msg.error_code} "
                      f"(client id {client_id} out of range or already in use)")
                return EXIT_REJECTED
            # any other type before we're registered: ignore and keep waiting
    return EXIT_NO_HELLO_ACK


class Client:
    """After registration, everything runs in ONE event loop (run):
    wait for a packet with a timeout, handle it, then check timers.
    That way a sync exchange, a pending deadline, queued confirm copies and a
    new command can all be in progress at once, and no packet is ever skipped.

    States: SYNCING (window not full yet) -> READY (offset trusted)
            READY -> ARMED (a command is waiting for its deadline) -> READY
            any -> DONE on BYE (or when the server goes silent)
    """

    def __init__(self, args, sock, log, server_addr, seq, local_clock_us):
        self.id = args.id
        self.sock, self.log = sock, log
        self.server_addr = server_addr
        self.seq = seq
        self.clock = local_clock_us
        self.filt = OffsetFilter(mode=args.offset_mode)
        self.true_offset_us = -args.skew_ms * 1000   # ground truth: server - client clock

        self.sync_t1 = None              # t1 of the outstanding SYNC_REQ, if any
        self.sync_deadline = 0
        self.next_sync_at = self.clock() # start the burst immediately
        self.sync_period = SYNC_BURST_GAP_US
        self.sync_round = 0

        self.armed = []                  # heap of (target_server_us, cmd_id, action_cmd)
        self.seen_cmds = set()           # duplicate EXECUTE_AT suppression
        self.confirm_timers = []         # heap of (due_local_us, tiebreak, copy_no, confirm_args)
        self._tiebreak = itertools.count()
        self.last_heard = self.clock()
        self.done = False
        self.executed = 0
        self.duplicates = 0
        self.misses = {r: 0 for r in MISS_REASONS}

        sync_path = os.path.join(log.dir, f"client{self.id}_sync.csv")
        self._sync_file = open(sync_path, "w", newline="", encoding="utf-8")
        self._sync_csv = csv.writer(self._sync_file)
        self._sync_csv.writerow(SYNC_CSV_COLUMNS)
        self._sync_file.flush()

    def close(self):
        if not self._sync_file.closed:
            self._sync_file.close()

    # ---------- state ----------
    def state(self):
        if self.done:
            return "DONE"
        if self.armed:
            return "ARMED"
        return "READY" if self.filt.full() else "SYNCING"

    def offset_us(self):
        return self.filt.offset()

    @property
    def miss_count(self):
        return sum(self.misses.values())

    # ---------- sync ----------
    def start_sync(self):
        s = next(self.seq)
        self.sync_t1 = self.clock()                       # t1: client send time
        send_packet(self.sock, self.log, build_sync_req(self.id, s, self.sync_t1),
                    self.server_addr, MsgType.SYNC_REQ, s, self.id)
        self.sync_deadline = self.sync_t1 + SYNC_TIMEOUT_US

    def on_sync_resp(self, msg, t4):
        """Sign convention: offset = server_clock - client_clock.
        A client whose clock is 137 ms AHEAD gets offset = -137000 us,
        and converts server time to local time with: local = server - offset."""
        if self.sync_t1 is None or msg.t1 != self.sync_t1:
            # reply to an OLDER request (or one we gave up on): pairing it would be garbage
            self.log.log("DROP", MsgType.SYNC_RESP, msg.seq, 0, self.server_addr, 0, "stale SYNC_RESP")
            return
        t1, t2, t3 = self.sync_t1, msg.t2, msg.t3
        self.sync_t1 = None
        rtt_us = (t4 - t1) - (t3 - t2)
        offset_us = ((t2 - t1) + (t3 - t4)) // 2

        was_full = self.filt.full()
        self.filt.add(rtt_us, offset_us)
        best_rtt, _ = self.filt.best()
        filtered = self.filt.offset()
        self.sync_round += 1
        self._sync_csv.writerow([self.sync_round, now_us(), rtt_us, offset_us, filtered,
                                 len(self.filt.samples), self.sync_period // 1000,
                                 self.true_offset_us])
        self._sync_file.flush()
        self.log.log("SYNC", "OFFSET", msg.seq, self.id, self.server_addr, 0,
                     f"rtt={rtt_us} offset={offset_us} filtered_offset={filtered} "
                     f"best_rtt={best_rtt} mode={self.filt.mode}")
        if self.filt.full() and not was_full:
            print(f"[client {self.id}] READY, offset = {filtered / 1000:+.3f} ms "
                  f"({self.filt.mode} mode, min RTT {best_rtt} us)")

    def schedule_next_sync(self, now):
        """Original mechanism #2: adaptive sync rate.
        Burst while filling the window, then resync every 1 s on a calm link,
        or every 250 ms when the RTTs in the window spread out (jitter), so the
        filter gets fresh low-RTT samples exactly when they are hardest to find."""
        if not self.filt.full():
            period = SYNC_BURST_GAP_US
        elif self.filt.rtt_spread_us() > RTT_JITTER_THRESHOLD_US:
            period = SYNC_FAST_PERIOD_US
        else:
            period = SYNC_PERIOD_US
        if period != self.sync_period and self.filt.full():
            self.log.log("SYNC", "RATE", "", self.id, "", 0, f"sync period -> {period // 1000} ms")
        self.sync_period = period
        self.next_sync_at = now + period

    # ---------- commands ----------
    def on_execute_at(self, msg):
        if msg.cmd_id in self.seen_cmds:
            # one of the server's redundant copies (D2): expected, never a miss
            self.duplicates += 1
            self.log.log("DROP", MsgType.EXECUTE_AT, msg.seq, 0, self.server_addr, 0,
                         f"duplicate cmd {msg.cmd_id}", cmd_id=msg.cmd_id)
            return
        self.seen_cmds.add(msg.cmd_id)

        offset = self.offset_us()
        if offset is None:
            # no clock estimate yet: cannot place this deadline at all
            self.drop_late(msg.cmd_id, msg.action_cmd, MISS_NO_OFFSET, "no offset yet")
            return

        target_local = msg.target_time_us - offset      # local = server - offset
        remaining = target_local - self.clock()
        if remaining <= 0:
            # spec: a command whose deadline has already passed is dropped, never executed
            self.drop_late(msg.cmd_id, msg.action_cmd, MISS_LATE,
                           f"deadline passed {-remaining / 1000:.1f} ms ago",
                           target_local=target_local, offset=offset)
            return
        heapq.heappush(self.armed, (msg.target_time_us, msg.cmd_id, msg.action_cmd))
        self.log.log("ARM", MsgType.EXECUTE_AT, msg.seq, self.id, self.server_addr, 0,
                     f"cmd {msg.cmd_id} fires in {remaining / 1000:.1f} ms",
                     cmd_id=msg.cmd_id, action_cmd=msg.action_cmd,
                     target_local_us=target_local, offset_us=offset)

    def drop_late(self, cmd_id, action, reason, why, target_local="", offset=""):
        self.misses[reason] += 1
        print(f"[client {self.id}] cmd {cmd_id} DROPPED: {why}")
        self.log.log("DROP", MsgType.EXECUTE_AT, "", self.id, self.server_addr, 0,
                     f"deadline miss cmd {cmd_id}: {why}",
                     cmd_id=cmd_id, action_cmd=action, target_local_us=target_local,
                     offset_us=offset, miss_reason=reason)
        self.confirm(cmd_id, action, 0, now_us(), STATUS_DROPPED_LATE)

    def fire_due_commands(self):
        """Fire every armed command whose deadline is within SPIN_US.
        The deadline is recomputed with the LATEST offset, so resyncs that
        happened while the command waited are used."""
        while self.armed:
            target_server, cmd_id, action = self.armed[0]
            offset = self.offset_us()
            target_local = target_server - offset
            if target_local - self.clock() > SPIN_US:
                return                                   # not yet: keep sleeping
            heapq.heappop(self.armed)
            while self.clock() < target_local:           # busy-wait the last stretch
                pass
            exec_local = self.clock()
            true_exec = now_us()                         # unskewed: ground truth for divergence
            # --- the "action" itself is simulated: print + log ---
            self.executed += 1
            error_ms = (exec_local - target_local) / 1000
            print(f"[client {self.id}] EXECUTED cmd {cmd_id} (action {action}) "
                  f"{error_ms:+.3f} ms from local target")
            self.log.log("EXEC", "ACTION", "", self.id, "", 0,
                         f"cmd {cmd_id} action {action}",
                         cmd_id=cmd_id, action_cmd=action, target_local_us=target_local,
                         exec_local_us=exec_local, exec_true_us=true_exec,
                         error_ms=f"{error_ms:.3f}", offset_us=offset)
            self.confirm(cmd_id, action, exec_local + offset, true_exec, STATUS_EXECUTED)

    # ---------- redundant confirms (C3) ----------
    def confirm(self, cmd_id, action, exec_server_us, true_exec_us, status):
        """Send copy 1 now and queue copies 2..CONFIRM_COPIES, CONFIRM_GAP_US apart.
        The copies are sent from the event loop (send_due_confirms), never by sleeping.
        Every copy carries the same payload; Action_Cmd is echoed in the header."""
        fields = (cmd_id, action, max(exec_server_us, 0), true_exec_us,
                  self.offset_us() or 0, status)
        self._send_confirm_copy(fields, 1)
        now = self.clock()
        for copy_no in range(2, CONFIRM_COPIES + 1):
            due = now + (copy_no - 1) * CONFIRM_GAP_US
            heapq.heappush(self.confirm_timers, (due, next(self._tiebreak), copy_no, fields))

    def _send_confirm_copy(self, fields, copy_no):
        cmd_id, action, exec_server_us, true_exec_us, offset, status = fields
        s = next(self.seq)
        pkt = build_action_confirm(self.id, s, self.clock(), cmd_id, exec_server_us,
                                   true_exec_us, offset, status, action_cmd=action)
        send_packet(self.sock, self.log, pkt, self.server_addr, MsgType.ACTION_CONFIRM, s,
                    self.id, note=f"cmd {cmd_id} status {status} exec={exec_server_us} "
                                  f"copy {copy_no}/{CONFIRM_COPIES}")

    def send_due_confirms(self, now):
        while self.confirm_timers and self.confirm_timers[0][0] <= now:
            _, _, copy_no, fields = heapq.heappop(self.confirm_timers)
            self._send_confirm_copy(fields, copy_no)

    # ---------- event loop ----------
    def handle(self, msg_type, msg, t_recv):
        self.last_heard = self.clock()
        if msg_type == MsgType.SYNC_RESP:
            self.on_sync_resp(msg, t_recv)
        elif msg_type == MsgType.EXECUTE_AT:
            self.on_execute_at(msg)
        elif msg_type == MsgType.BYE:
            print(f"[client {self.id}] BYE received")
            self.done = True
        elif msg_type == MsgType.ERROR:
            print(f"[client {self.id}] ERROR from server: code {msg.error_code}")
        # HELLO_ACK duplicates and anything else: already logged as RECV, nothing to do

    def read_ready_packet(self):
        """select() said a packet is waiting: read it without blocking."""
        try:
            data, addr = self.sock.recvfrom(2048)
            t_recv = self.clock()        # t4 for SYNC_RESP: stamped before any other work
        except (BlockingIOError, ConnectionResetError):
            # nothing there after all / Windows ICMP "port unreachable": ignore
            return
        checked = check_packet(self.log, data, addr, self.server_addr)
        if checked is not None:
            self.handle(*checked, t_recv)

    def next_wakeup(self, now):
        """How long select() may sleep before some timer needs attention."""
        times = [self.next_sync_at, now + int(MAX_WAIT_S * 1_000_000)]
        if self.sync_t1 is not None:
            times.append(self.sync_deadline)
        if self.armed:
            times.append(self.armed[0][0] - self.offset_us() - SPIN_US)
        if self.confirm_timers:
            times.append(self.confirm_timers[0][0])
        return max(0, min(times) - now)

    def summary(self):
        return (f"{self.executed} executed, {self.miss_count} deadline misses "
                f"(late={self.misses[MISS_LATE]}, no_offset={self.misses[MISS_NO_OFFSET]}), "
                f"{self.duplicates} duplicate EXECUTE_AT ignored")

    def run(self):
        while not self.done:
            now = self.clock()
            wait_s = self.next_wakeup(now) / 1_000_000
            readable, _, _ = select.select([self.sock], [], [], wait_s)
            if readable:
                self.read_ready_packet()

            now = self.clock()
            if self.sync_t1 is not None and now >= self.sync_deadline:
                self.log.log("SYNC", "TIMEOUT", "", self.id, self.server_addr, 0, "SYNC_RESP lost")
                self.sync_t1 = None                       # give up; the next round replaces it
            if self.sync_t1 is None and now >= self.next_sync_at:
                self.start_sync()
                self.schedule_next_sync(now)
            self.fire_due_commands()
            self.send_due_confirms(self.clock())
            if now - self.last_heard > SERVER_SILENT_EXIT_US:
                print(f"[client {self.id}] server silent for "
                      f"{SERVER_SILENT_EXIT_US // 1_000_000} s, exiting (code {EXIT_SERVER_SILENT})")
                self.log_summary()
                return EXIT_SERVER_SILENT
        print(f"[client {self.id}] done: {self.summary()}")
        self.log_summary()
        return EXIT_OK

    def log_summary(self):
        self.log.log("STAT", "SUMMARY", "", self.id, "", 0, self.summary())


def main():
    args = parse_args()
    skew_us = args.skew_ms * 1000          # 137 ms -> 137000 us

    def local_clock_us():
        return now_us() + skew_us          # this client's (deliberately wrong) clock

    server_addr = (args.server, args.port)
    seq = itertools.count(1)               # per-sender Seq_Num, starts at 1

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    log = PacketLogger(args.run_id, node=f"client{args.id}", log_dir=args.log_dir,
                       extra_columns=CLIENT_LOG_COLUMNS)
    client = None
    try:
        result = do_hello(sock, log, server_addr, args.id, seq, local_clock_us)
        if result == EXIT_NO_HELLO_ACK:
            print(f"[client {args.id}] no HELLO_ACK from {args.server}:{args.port} after "
                  f"{HELLO_MAX_TRIES} tries, giving up (code {EXIT_NO_HELLO_ACK}). "
                  f"Is the server running on that address and port?")
            return EXIT_NO_HELLO_ACK
        if result == EXIT_REJECTED:
            print(f"[client {args.id}] giving up (code {EXIT_REJECTED})")
            return EXIT_REJECTED
        print(f"[client {args.id}] registered with server {server_addr}")
        sock.setblocking(False)            # from here on, select() decides when to read
        client = Client(args, sock, log, server_addr, seq, local_clock_us)
        return client.run()
    except KeyboardInterrupt:
        print(f"\n[client {args.id}] stopped by user")
        return EXIT_INTERRUPTED
    finally:
        if client is not None:
            client.close()
        sock.close()
        log.close()


if __name__ == "__main__":
    sys.exit(main())
