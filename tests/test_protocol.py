"""Unit tests for cddap/protocol.py (Protocol v2 + error-handling rules).

Run:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import struct
import tempfile
import unittest
from unittest.mock import patch

from cddap import protocol as P
from cddap import server as server_mod
from cddap.protocol import MsgType, ProtocolError


class TestHeader(unittest.TestCase):
    def test_version_is_2_and_header_is_18_bytes(self):
        self.assertEqual(P.VERSION, 2)
        self.assertEqual(P.HEADER_SIZE, 18)

    def test_exact_hello_bytes(self):
        # catches any accidental change to the 18-byte v2 header layout
        pkt = P.build_hello(client_id=1, seq_num=1, timestamp=0)
        self.assertEqual(
            pkt,
            bytes.fromhex("cd 20 01 00 00000001 0000000000000000 0000"),
        )

    def test_exact_execute_at_wire_layout(self):
        # Action_Cmd sits in header bytes 16..17; payload is 12 B (cmd_id, target_time_us)
        pkt = P.build_execute_at(seq_num=2, timestamp=10, cmd_id=3,
                                 target_time_us=500_010, action_cmd=0xBEEF)
        self.assertEqual(len(pkt), 30)
        self.assertEqual(pkt[16:18], bytes.fromhex("beef"))
        self.assertEqual(pkt[18:], struct.pack("!IQ", 3, 500_010))

    def test_non_command_messages_zero_action_cmd_in_header(self):
        packets = [
            P.build_hello(1, 1, 100),
            P.build_hello_ack(2, 100),
            P.build_sync_req(1, 3, 100),
            P.build_sync_resp(4, 100, 90, 95, 100),
            P.build_error(0, 5, 100, P.ERR_UNKNOWN_CLIENT),
            P.build_bye(6, 100),
        ]
        for pkt in packets:
            self.assertEqual(pkt[16:18], b"\x00\x00")

    def test_version_and_type_share_one_byte(self):
        pkt = P.build_execute_at(1, 0, 1, 0, 0)
        self.assertEqual(pkt[1] >> 4, P.VERSION)
        self.assertEqual(pkt[1] & 0x0F, MsgType.EXECUTE_AT)

    def test_64bit_timestamp_round_trip(self):
        big = 2**63 + 12345                       # needs all 64 bits
        _, msg = P.parse_packet(P.build_sync_req(2, 7, big))
        self.assertEqual(msg.ts, big)

    def test_action_cmd_uint16_boundaries(self):
        for code in (0x0000, 0x0001, 0x7FFF, 0xFFFF):
            _, msg = P.parse_packet(P.build_execute_at(1, 10, 1, 20, code))
            self.assertEqual(msg.action_cmd, code)

    def test_now_us_is_monotonic(self):
        a = P.now_us()
        b = P.now_us()
        self.assertGreaterEqual(b, a)


class TestRoundTrips(unittest.TestCase):
    """Every message type: build -> parse gives back the same values and v2 byte sizes."""

    def check(self, pkt, expected_type, expected_size, **fields):
        self.assertEqual(len(pkt), expected_size)
        msg_type, msg = P.parse_packet(pkt)
        self.assertEqual(msg_type, expected_type)
        for name, value in fields.items():
            self.assertEqual(getattr(msg, name), value, name)

    def test_hello(self):
        self.check(P.build_hello(3, 5, 111), MsgType.HELLO, 18,
                   client_id=3, seq=5, ts=111)

    def test_hello_ack(self):
        self.check(P.build_hello_ack(6, 222), MsgType.HELLO_ACK, 18,
                   seq=6, ts=222)

    def test_sync_req(self):
        self.check(P.build_sync_req(4, 9, 333), MsgType.SYNC_REQ, 18,
                   client_id=4, seq=9, ts=333)

    def test_sync_resp(self):
        self.check(P.build_sync_resp(10, 444, 1, 2, 3), MsgType.SYNC_RESP, 42,
                   seq=10, ts=444, t1=1, t2=2, t3=3)

    def test_execute_at(self):
        self.check(P.build_execute_at(11, 555, 7, 999_999, 0xBEEF), MsgType.EXECUTE_AT, 30,
                   seq=11, ts=555, cmd_id=7, target_time_us=999_999, action_cmd=0xBEEF)

    def test_action_confirm_negative_offset_default_action(self):
        self.check(
            P.build_action_confirm(2, 12, 666, 7, 1000, 1001, -137_000, P.STATUS_EXECUTED),
            MsgType.ACTION_CONFIRM, 47,
            client_id=2, seq=12, ts=666, cmd_id=7, exec_time_us=1000,
            true_exec_us=1001, offset_us=-137_000, status=P.STATUS_EXECUTED, action_cmd=0,
        )

    def test_action_confirm_echoes_action_cmd_in_header(self):
        pkt = P.build_action_confirm(
            4, 15, 700, 9, 2000, 2002, 45_000, P.STATUS_EXECUTED, action_cmd=0xCAFE
        )
        self.assertEqual(pkt[16:18], bytes.fromhex("cafe"))
        self.check(
            pkt, MsgType.ACTION_CONFIRM, 47,
            client_id=4, seq=15, ts=700, cmd_id=9, exec_time_us=2000,
            true_exec_us=2002, offset_us=45_000, status=P.STATUS_EXECUTED, action_cmd=0xCAFE,
        )

    def test_action_confirm_dropped_late(self):
        self.check(
            P.build_action_confirm(1, 16, 800, 10, 0, 805, -5_000,
                                   P.STATUS_DROPPED_LATE, action_cmd=0x1234),
            MsgType.ACTION_CONFIRM, 47,
            client_id=1, cmd_id=10, exec_time_us=0, status=P.STATUS_DROPPED_LATE,
            action_cmd=0x1234,
        )

    def test_error(self):
        self.check(P.build_error(0, 13, 777, P.ERR_UNKNOWN_CLIENT), MsgType.ERROR, 20,
                   seq=13, ts=777, error_code=P.ERR_UNKNOWN_CLIENT)

    def test_bye(self):
        self.check(P.build_bye(14, 888), MsgType.BYE, 18, seq=14, ts=888)

    def test_all_payloads_within_limit(self):
        self.assertEqual(P.SYNC_RESP_SIZE, 24)
        self.assertEqual(P.EXECUTE_AT_SIZE, 12)
        self.assertEqual(P.ACTION_CONFIRM_SIZE, 29)
        self.assertEqual(P.ERROR_SIZE, 2)
        for size in (P.SYNC_RESP_SIZE, P.EXECUTE_AT_SIZE, P.ACTION_CONFIRM_SIZE, P.ERROR_SIZE):
            self.assertLessEqual(size, P.MAX_PAYLOAD)


class TestMalformed(unittest.TestCase):
    """Bad input must raise ProtocolError with the right error code, never crash."""

    def assertRejected(self, data: bytes, expected_code: int | None = None):
        with self.assertRaises(ProtocolError) as ctx:
            P.parse_packet(data)
        if expected_code is not None:
            self.assertEqual(ctx.exception.code, expected_code)

    def test_empty_packet(self):
        self.assertRejected(b"", P.ERR_BAD_LENGTH)

    def test_too_short_including_16_byte_packet(self):
        self.assertRejected(b"\xcd\x20\x01", P.ERR_BAD_LENGTH)
        self.assertRejected(b"\xcd\x20" + b"\x00" * 14, P.ERR_BAD_LENGTH)  # 16 B (< 18 B)
        self.assertRejected(b"\xcd\x20" + b"\x00" * 15, P.ERR_BAD_LENGTH)  # 17 B (< 18 B)

    def test_bad_magic(self):
        pkt = bytearray(P.build_hello(1, 1, 0))
        pkt[0] = 0xAB
        self.assertRejected(bytes(pkt), P.ERR_BAD_MAGIC)

    def test_v1_packets_rejected(self):
        # 1) Authentic 30-byte v1 EXECUTE_AT (16 B v1 header + 14 B v1 payload)
        v1_exec = struct.pack("!BBBBIQIQH", 0xCD, (1 << 4) | MsgType.EXECUTE_AT,
                              0, 0, 49, 323_892_628, 1, 324_392_581, 0xA3B2)
        self.assertEqual(len(v1_exec), 30)
        self.assertRejected(v1_exec, P.ERR_BAD_VERSION)

        # 2) 18-byte packet carrying version = 1
        pkt = bytearray(P.build_hello(1, 1, 0))
        pkt[1] = (1 << 4) | MsgType.HELLO
        self.assertRejected(bytes(pkt), P.ERR_BAD_VERSION)

        # 3) Authentic 16-byte v1 bare HELLO (fails length gate first)
        v1_hello = bytes.fromhex("cd 10 01 00 00000001 0000000000000000")
        self.assertRejected(v1_hello, P.ERR_BAD_LENGTH)

    def test_other_bad_versions_rejected(self):
        for bad_ver in (0, 3, 15):
            pkt = bytearray(P.build_hello(1, 1, 0))
            pkt[1] = (bad_ver << 4) | MsgType.HELLO
            self.assertRejected(bytes(pkt), P.ERR_BAD_VERSION)

    def test_unknown_type(self):
        for bad_type in (8, 9, 0x0F):
            pkt = bytearray(P.build_hello(1, 1, 0))
            pkt[1] = (P.VERSION << 4) | bad_type
            self.assertRejected(bytes(pkt), P.ERR_UNKNOWN_TYPE)

    def test_extra_payload_on_empty_messages(self):
        for pkt in (P.build_hello(1, 1, 0), P.build_hello_ack(1, 0),
                    P.build_sync_req(1, 1, 0), P.build_bye(1, 0)):
            self.assertRejected(pkt + b"x", P.ERR_BAD_LENGTH)

    def test_short_payload_on_typed_messages(self):
        for pkt in (
            P.build_sync_resp(1, 0, 1, 2, 3),
            P.build_execute_at(1, 0, 1, 100, 0x1111),
            P.build_action_confirm(1, 1, 0, 1, 10, 10, 0, P.STATUS_EXECUTED),
            P.build_error(0, 1, 0, P.ERR_UNKNOWN_CLIENT),
        ):
            self.assertRejected(pkt[:-1], P.ERR_BAD_LENGTH)

    def test_extra_payload_on_typed_messages(self):
        # Includes a v2 EXECUTE_AT carrying an extra 2 bytes (old 14 B v1 payload size)
        for pkt in (
            P.build_sync_resp(1, 0, 1, 2, 3) + b"\x00",
            P.build_execute_at(1, 0, 1, 100, 0x1111) + b"\x00\x00",
            P.build_action_confirm(1, 1, 0, 1, 10, 10, 0, P.STATUS_EXECUTED) + b"\x00",
            P.build_error(0, 1, 0, P.ERR_UNKNOWN_CLIENT) + b"\x00",
        ):
            self.assertRejected(pkt, P.ERR_BAD_LENGTH)

    def test_oversized_payload(self):
        self.assertRejected(
            P.build_hello(1, 1, 0) + b"\x00" * (P.MAX_PAYLOAD + 1),
            P.ERR_BAD_LENGTH,
        )

    def test_parser_rejects_wrong_type(self):
        # HELLO and BYE have identical 18 B layouts: the type check must tell them apart
        with self.assertRaises(ProtocolError):
            P.parse_hello(P.build_bye(1, 0))
        with self.assertRaises(ProtocolError):
            P.parse_execute_at(P.build_error(0, 1, 0, P.ERR_UNKNOWN_CLIENT))

    def test_garbage(self):
        self.assertRejected(struct.pack("!Q", 0xDEADBEEF) * 4, P.ERR_BAD_MAGIC)


class _FakeSocket:
    def __init__(self):
        self.sent: list[tuple[bytes, tuple[str, int]]] = []

    def sendto(self, data: bytes, addr: tuple[str, int]):
        self.sent.append((data, addr))

    def close(self):
        pass


class TestErrorPolicyD5(unittest.TestCase):
    """D5: malformed packets are silently dropped; ERROR is only for registration faults."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        argv = ["cddap.server", "--port", "0", "--run-id", "test_d5", "--log-dir", tmp.name]
        with patch("sys.argv", argv):
            args = server_mod.parse_args()
        self.server = server_mod.Server(args)
        self.addCleanup(self.server.log.close)
        self.server.sock.close()
        self.fake_sock = _FakeSocket()
        self.server.sock = self.fake_sock
        self.sent = self.fake_sock.sent

    def test_malformed_packets_never_trigger_error_reply(self):
        addr = ("127.0.0.1", 55555)
        v1_pkt = bytearray(P.build_hello(1, 1, 0))
        v1_pkt[1] = (1 << 4) | MsgType.HELLO
        bad_inputs = [
            b"",
            b"garbage",
            b"\xab" + P.build_hello(1, 1, 0)[1:],                  # bad magic
            bytes(v1_pkt),                                         # bad version (v1)
            bytes([0xCD, (P.VERSION << 4) | 0x0F]) + b"\x00" * 16, # unknown type
            P.build_hello(1, 1, 0) + b"extra",                     # bad length
            P.build_hello(1, 1, 0) + b"\x00" * (P.MAX_PAYLOAD + 1),# oversized
        ]
        for raw in bad_inputs:
            self.server.handle_packet(raw, addr, P.now_us())
        self.assertEqual(self.sent, [], "Server must never reply with ERROR to malformed packets")

    def test_registration_violations_do_send_error(self):
        addr1 = ("127.0.0.1", 55551)
        addr2 = ("127.0.0.1", 55552)

        # 1) SYNC_REQ before HELLO -> ERROR(ERR_UNKNOWN_CLIENT)
        self.server.handle_packet(P.build_sync_req(1, 1, 100), addr1, 105)
        # 2) ACTION_CONFIRM before HELLO -> ERROR(ERR_UNKNOWN_CLIENT)
        self.server.handle_packet(
            P.build_action_confirm(1, 2, 110, 1, 110, 110, 0, P.STATUS_EXECUTED), addr1, 115
        )
        # 3) client_id out of range (5 > 4) -> ERROR(ERR_UNKNOWN_CLIENT)
        self.server.handle_packet(P.build_hello(5, 1, 120), addr1, 125)
        self.assertEqual(len(self.sent), 3)
        for pkt, dest in self.sent:
            self.assertEqual(dest, addr1)
            msg_type, err = P.parse_packet(pkt)
            self.assertEqual(msg_type, MsgType.ERROR)
            self.assertEqual(err.error_code, P.ERR_UNKNOWN_CLIENT)

        # 4) Register client 1 from addr1, then duplicate client_id 1 from addr2 -> ERROR
        self.sent.clear()
        self.server.handle_packet(P.build_hello(1, 3, 130), addr1, 135)
        self.assertEqual(P.parse_packet(self.sent[0][0])[0], MsgType.HELLO_ACK)
        self.sent.clear()
        self.server.handle_packet(P.build_hello(1, 1, 140), addr2, 145)

        self.assertEqual(len(self.sent), 1)
        pkt, dest = self.sent[0]
        self.assertEqual(dest, addr2)
        msg_type, err = P.parse_packet(pkt)
        self.assertEqual(msg_type, MsgType.ERROR)
        self.assertEqual(err.error_code, P.ERR_UNKNOWN_CLIENT)


if __name__ == "__main__":
    unittest.main()
