"""Unit tests for src/protocol.py framing and serialization."""

import os
import socket
import sys
import threading
import unittest

SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from config import MAX_HEADER_BYTES  # noqa: E402
from protocol import (  # noqa: E402
    pack_bye,
    pack_file_err,
    pack_file_header,
    pack_file_ok,
    pack_hello,
    pack_intro,
    pack_msg,
    recv_exact,
    recv_line,
    unpack_hello,
)


class TestProtocol(unittest.TestCase):
    def test_coalesced_messages_in_single_send(self):
        s_send, s_recv = socket.socketpair()
        try:
            payload = pack_msg("Hello one") + pack_msg("Hello two")
            s_send.sendall(payload)
            s_send.close()

            messages = []
            for _ in range(2):
                header = recv_line(s_recv, MAX_HEADER_BYTES)
                self.assertIsNotNone(header)
                length = int(header.split("|", 1)[1])
                messages.append(recv_exact(s_recv, length).decode("utf-8"))

            self.assertEqual(messages, ["Hello one", "Hello two"])
            self.assertIsNone(recv_line(s_recv, MAX_HEADER_BYTES))
        finally:
            s_send.close()
            s_recv.close()

    def test_fragmented_one_byte_at_a_time(self):
        s_send, s_recv = socket.socketpair()
        text = "Tiếng Việt có dấu | emoji 🚀\nvà xuống dòng"
        packet = pack_msg(text)

        def _drip_send():
            for i in range(len(packet)):
                s_send.sendall(packet[i : i + 1])
            s_send.close()

        sender = threading.Thread(target=_drip_send, daemon=True)
        sender.start()
        try:
            header = recv_line(s_recv, MAX_HEADER_BYTES)
            self.assertIsNotNone(header)
            cmd, length_str = header.split("|", 1)
            self.assertEqual(cmd, "MSG")
            body = recv_exact(s_recv, int(length_str)).decode("utf-8")
            self.assertEqual(body, text)
        finally:
            sender.join(timeout=2.0)
            s_recv.close()

    def test_recv_line_exceeds_max_bytes_raises(self):
        s_send, s_recv = socket.socketpair()
        try:
            s_send.sendall(b"A" * 100 + b"\n")
            with self.assertRaises(ValueError):
                recv_line(s_recv, max_bytes=32)
        finally:
            s_send.close()
            s_recv.close()

    def test_recv_exact_negative_or_eof(self):
        s_send, s_recv = socket.socketpair()
        try:
            with self.assertRaises(ValueError):
                recv_exact(s_recv, -1)
            self.assertEqual(recv_exact(s_recv, 0), b"")

            s_send.sendall(b"abc")
            s_send.close()
            with self.assertRaises(ConnectionError):
                recv_exact(s_recv, 5)
        finally:
            s_send.close()
            s_recv.close()

    def test_hello_pack_and_unpack(self):
        raw = pack_hello("abcd1234", "Quân", 5001, "online")
        self.assertEqual(raw, b"HELLO|abcd1234|Qu\xc3\xa2n|5001|online")
        parsed = unpack_hello(raw)
        self.assertEqual(
            parsed,
            {
                "peer_id": "abcd1234",
                "name": "Quân",
                "tcp_port": 5001,
                "status": "online",
            },
        )

    def test_hello_invalid_inputs(self):
        with self.assertRaises(ValueError):
            pack_hello("id1", "Bad|Name", 5000, "online")
        with self.assertRaises(ValueError):
            pack_hello("id1", "Quan", 70000, "online")
        with self.assertRaises(ValueError):
            pack_hello("id1", "Quan", 5000, "busy")

        for bad in [
            b"HI|id1|Quan|5000|online",
            b"HELLO|id1|Quan|5000",
            b"HELLO|id1|Quan|notaport|online",
            b"HELLO|id1|Quan|0|online",
            b"HELLO|id1|Quan|5000|offline",
        ]:
            with self.assertRaises(ValueError):
                unpack_hello(bad)

    def test_other_frame_packers(self):
        self.assertEqual(pack_intro("p1", "Minh", 5002), b"INTRO|p1|Minh|5002\n")
        self.assertEqual(pack_bye(), b"BYE\n")
        self.assertEqual(
            pack_file_header("Quan", "slides.pdf", 1024, "deadbeef"),
            b"FILE|Quan|slides.pdf|1024|deadbeef\n",
        )
        self.assertEqual(pack_file_ok(), b"FILE_OK\n")
        self.assertEqual(pack_file_err("bad\nhash|oops"), b"FILE_ERR|bad hash/oops\n")


if __name__ == "__main__":
    unittest.main()
