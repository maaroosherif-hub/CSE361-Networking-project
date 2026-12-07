"""Client behaviour tests for Phase 2 tasks C2 (metric logging), C3 (redundant
ACTION_CONFIRM) and C4 (exit codes).

C2/C3 drive Client with a fake socket and a fake clock (no network, no sleeps).
C4 uses real UDP sockets on 127.0.0.1 with a tiny fake server.
Run:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import csv
import itertools
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import unittest.mock
from types import SimpleNamespace

from cddap import client as C
from cddap import protocol as P
from cddap.logger import PacketLogger
from cddap.protocol import MsgType

SERVER = ("127.0.0.1", 59999)
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeSock:
    def __init__(self):
        self.sent = []

    def sendto(self, data, addr):
        self.sent.append((data, addr))


class FakeClock:
    def __init__(self, t=1_000_000_000):
        self.t = t

    def __call__(self):
        return self.t


def make_client(tmp, skew_ms=0, mode="avg"):
    args = SimpleNamespace(id=1, offset_mode=mode, skew_ms=skew_ms)
    log = PacketLogger("run", "client1", log_dir=tmp, extra_columns=C.CLIENT_LOG_COLUMNS)
    clock = FakeClock()
    cl = C.Client(args, FakeSock(), log, SERVER, itertools.count(1), clock)
    return cl, log, clock


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def confirms_sent(cl):
    return [P.parse_action_confirm(d) for d, _ in cl.sock.sent
            if P.parse_packet(d)[0] == MsgType.ACTION_CONFIRM]


class ClientTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.cl, self.log, self.clock = make_client(self.tmp, skew_ms=-137)

    def tearDown(self):
        self.cl.close()
        self.log.close()
        self._tmp.cleanup()

    def give_offset(self, offset_us=0):
        self.cl.filt.add(100, offset_us)

    def execute_at(self, cmd_id, target_server_us, action=7):
        return P.parse_execute_at(P.build_execute_at(cmd_id, 0, cmd_id, target_server_us, action))


class TestSyncCsv(ClientTestCase):
    def test_sync_round_written_with_d1_columns(self):
        self.cl.start_sync()                    # t1 = 1_000_000_000 on the local clock
        t1 = self.cl.sync_t1
        resp = P.parse_sync_resp(P.build_sync_resp(1, 0, t1, t1 + 600, t1 + 700))
        self.clock.t = t1 + 1000                # t4
        self.cl.on_sync_resp(resp, self.clock.t)
        self.cl.close()

        rows = read_csv(os.path.join(self.tmp, "run", "client1_sync.csv"))
        self.assertEqual(list(rows[0].keys()), list(C.SYNC_CSV_COLUMNS))
        r = rows[0]
        self.assertEqual(r["round"], "1")
        self.assertEqual(r["rtt_us"], "900")              # (1000) - (100)
        self.assertEqual(r["raw_offset_us"], "150")       # (600 + -300) / 2
        self.assertEqual(r["filtered_offset_us"], "150")
        self.assertEqual(r["window_len"], "1")
        self.assertEqual(r["sync_period_ms"], "50")       # burst period while filling
        self.assertEqual(r["true_offset_us"], "137000")   # -skew


class TestExecLogging(ClientTestCase):
    def test_execution_lands_in_separate_columns(self):
        self.give_offset(0)
        target = self.clock.t + C.SPIN_US // 2           # inside the spin margin
        self.cl.on_execute_at(self.execute_at(5, target, action=42))
        self.clock.t = target                            # busy-wait ends immediately
        self.cl.fire_due_commands()
        self.log.close()

        rows = read_csv(os.path.join(self.tmp, "run", "client1.csv"))
        exec_rows = [r for r in rows if r["direction"] == "EXEC"]
        self.assertEqual(len(exec_rows), 1)
        e = exec_rows[0]
        self.assertEqual(e["cmd_id"], "5")
        self.assertEqual(e["action_cmd"], "42")
        self.assertEqual(e["target_local_us"], str(target))
        self.assertEqual(e["exec_local_us"], str(target))
        self.assertEqual(e["error_ms"], "0.000")
        self.assertNotEqual(e["exec_true_us"], "")

    def test_miss_reasons_and_duplicates_are_not_misses(self):
        # no offset yet -> no_offset miss
        self.cl.on_execute_at(self.execute_at(1, self.clock.t + 500_000))
        self.give_offset(0)
        # deadline already passed -> late miss
        self.cl.on_execute_at(self.execute_at(2, self.clock.t - 1))
        # redundant copies of both: never misses
        self.cl.on_execute_at(self.execute_at(1, self.clock.t + 500_000))
        self.cl.on_execute_at(self.execute_at(2, self.clock.t - 1))

        self.assertEqual(self.cl.misses, {"late": 1, "no_offset": 1})
        self.assertEqual(self.cl.miss_count, 2)
        self.assertEqual(self.cl.duplicates, 2)
        self.log.close()
        rows = read_csv(os.path.join(self.tmp, "run", "client1.csv"))
        reasons = [r["miss_reason"] for r in rows if r["miss_reason"]]
        self.assertEqual(reasons, ["no_offset", "late"])


class TestRedundantConfirms(ClientTestCase):
    def test_three_copies_at_0_100_200_ms(self):
        self.give_offset(0)
        self.cl.confirm(9, 33, 123, 456, P.STATUS_EXECUTED)
        self.assertEqual(len(confirms_sent(self.cl)), 1)          # copy 1 immediately

        start = self.clock.t
        self.cl.send_due_confirms(start + 99_999)
        self.assertEqual(len(confirms_sent(self.cl)), 1)
        self.cl.send_due_confirms(start + 100_000)
        self.assertEqual(len(confirms_sent(self.cl)), 2)
        self.cl.send_due_confirms(start + 200_000)
        self.assertEqual(len(confirms_sent(self.cl)), 3)
        self.cl.send_due_confirms(start + 10_000_000)
        self.assertEqual(len(confirms_sent(self.cl)), 3)          # never more than 3

        copies = confirms_sent(self.cl)
        self.assertEqual({c.cmd_id for c in copies}, {9})
        self.assertEqual({c.action_cmd for c in copies}, {33})    # echoed in the header
        self.assertEqual({(c.exec_time_us, c.true_exec_us) for c in copies}, {(123, 456)})
        self.assertEqual(len({c.seq for c in copies}), 3)         # fresh Seq_Num per datagram

    def test_late_drop_confirm_is_also_tripled_and_echoes_action(self):
        self.give_offset(0)
        self.cl.on_execute_at(self.execute_at(4, self.clock.t - 1, action=99))
        self.cl.send_due_confirms(self.clock.t + 1_000_000)
        copies = confirms_sent(self.cl)
        self.assertEqual(len(copies), 3)
        self.assertTrue(all(c.status == P.STATUS_DROPPED_LATE for c in copies))
        self.assertTrue(all(c.action_cmd == 99 for c in copies))

    def test_event_loop_wakes_up_for_queued_copy(self):
        self.cl.next_sync_at = self.clock.t + 10_000_000
        self.cl.confirm(1, 0, 0, 0, P.STATUS_EXECUTED)
        self.assertEqual(self.cl.next_wakeup(self.clock.t), min(C.CONFIRM_GAP_US,
                                                                int(C.MAX_WAIT_S * 1e6)))


class FakeServer(threading.Thread):
    """Answers the first HELLO it gets with `reply` (an ERROR packet), then stops."""

    def __init__(self, reply):
        super().__init__(daemon=True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(5)
        self.port = self.sock.getsockname()[1]
        self.reply = reply

    def run(self):
        try:
            _, addr = self.sock.recvfrom(2048)
            self.sock.sendto(self.reply, addr)
        except OSError:
            pass
        finally:
            self.sock.close()


def run_client(port, tmp, timeout=15):
    return subprocess.run(
        [sys.executable, "-m", "cddap.client", "--id", "1", "--port", str(port),
         "--run-id", "err", "--log-dir", tmp],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=timeout)


def free_udp_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class TestExitCodes(unittest.TestCase):
    def test_exit_code_values(self):
        self.assertEqual((C.EXIT_OK, C.EXIT_NO_HELLO_ACK, C.EXIT_SERVER_SILENT, C.EXIT_REJECTED,
                          C.EXIT_BAD_ARGS), (0, 1, 2, 3, 4))

    def test_bad_arguments_exit_4_not_2(self):
        for bad_id in ("0", "256", "abc"):
            with self.assertRaises(SystemExit) as cm, \
                    unittest.mock.patch("sys.stderr"):
                C.parse_args(["--id", bad_id, "--run-id", "x"])
            self.assertEqual(cm.exception.code, C.EXIT_BAD_ARGS, bad_id)

    def test_any_one_byte_id_accepted(self):
        self.assertEqual(C.parse_args(["--id", "5", "--run-id", "x"]).id, 5)
        self.assertEqual(C.parse_args(["--id", "255", "--run-id", "x"]).id, 255)

    def test_no_server_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = run_client(free_udp_port(), tmp)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("no HELLO_ACK", r.stdout)

    def test_error_during_registration_exits_3(self):
        srv = FakeServer(P.build_error(1, 1, 0, P.ERR_UNKNOWN_CLIENT))
        srv.start()
        with tempfile.TemporaryDirectory() as tmp:
            r = run_client(srv.port, tmp)
        srv.join(timeout=5)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("rejected by server", r.stdout)

    def test_garbage_during_registration_is_ignored(self):
        srv = FakeServer(b"garbage\n")          # malformed reply: dropped, then HELLO retries
        srv.start()
        with tempfile.TemporaryDirectory() as tmp:
            r = run_client(srv.port, tmp)
            rows = read_csv(os.path.join(tmp, "err", "client1.csv"))
        srv.join(timeout=5)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue(any(x["direction"] == "DROP" and "malformed" in x["note"] for x in rows))


if __name__ == "__main__":
    unittest.main()
