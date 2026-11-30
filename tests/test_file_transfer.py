"""Unit tests for src/file_transfer.py (0-byte, SHA-256, duplicates, traversal, cleanup)."""

import hashlib
import os
import socket
import sys
import tempfile
import threading
import unittest

SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from config import MAX_HEADER_BYTES  # noqa: E402
from file_transfer import receive_file, send_file  # noqa: E402
from protocol import recv_line  # noqa: E402


class TestFileTransfer(unittest.TestCase):
    def _run_transfer(self, src_path: str, download_dir: str):
        logs: list[str] = []
        result_holder: dict[str, object] = {}

        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]

        def _receiver():
            conn, _ = server.accept()
            header = recv_line(conn, MAX_HEADER_BYTES)
            result_holder["saved_path"] = receive_file(
                conn,
                header,
                on_ui_print=logs.append,
                download_dir=download_dir,
            )

        t = threading.Thread(target=_receiver, daemon=True)
        t.start()
        try:
            ok = send_file("127.0.0.1", port, "Quan", src_path, on_ui_print=logs.append)
            t.join(timeout=5.0)
            return ok, result_holder.get("saved_path"), logs
        finally:
            server.close()

    def test_zero_byte_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_file = os.path.join(tmp, "empty.txt")
            dl_dir = os.path.join(tmp, "downloads")
            with open(src_file, "wb"):
                pass

            ok, saved_path, _ = self._run_transfer(src_file, dl_dir)
            self.assertTrue(ok)
            self.assertEqual(saved_path, os.path.join(dl_dir, "empty.txt"))
            self.assertTrue(os.path.isfile(saved_path))
            self.assertEqual(os.path.getsize(saved_path), 0)

    def test_binary_file_sha256_and_duplicate_rename(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_file = os.path.join(tmp, "sample.bin")
            dl_dir = os.path.join(tmp, "downloads")
            payload = os.urandom(300 * 1024)
            expected_hash = hashlib.sha256(payload).hexdigest()
            with open(src_file, "wb") as fh:
                fh.write(payload)

            ok1, path1, _ = self._run_transfer(src_file, dl_dir)
            ok2, path2, _ = self._run_transfer(src_file, dl_dir)

            self.assertTrue(ok1)
            self.assertTrue(ok2)
            self.assertEqual(path1, os.path.join(dl_dir, "sample.bin"))
            self.assertEqual(path2, os.path.join(dl_dir, "sample_(1).bin"))

            with open(path1, "rb") as fh1, open(path2, "rb") as fh2:
                self.assertEqual(hashlib.sha256(fh1.read()).hexdigest(), expected_hash)
                self.assertEqual(hashlib.sha256(fh2.read()).hexdigest(), expected_hash)

    def test_path_traversal_is_sanitized(self):
        with tempfile.TemporaryDirectory() as tmp:
            dl_dir = os.path.join(tmp, "downloads")
            s_send, s_recv = socket.socketpair()
            payload = b"safe-content"
            digest = hashlib.sha256(payload).hexdigest()
            header = f"FILE|Attacker|../../evil\\..\\secret.txt|{len(payload)}|{digest}"

            def _send():
                s_send.sendall(payload)
                s_send.shutdown(socket.SHUT_WR)

            t = threading.Thread(target=_send, daemon=True)
            t.start()
            try:
                saved = receive_file(
                    s_recv,
                    header,
                    on_ui_print=lambda _: None,
                    download_dir=dl_dir,
                )
                self.assertEqual(saved, os.path.join(dl_dir, "secret.txt"))
                self.assertTrue(os.path.isfile(saved))
            finally:
                t.join(timeout=2.0)
                s_send.close()
                s_recv.close()

    def test_interrupted_transfer_cleans_part_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            dl_dir = os.path.join(tmp, "downloads")
            s_send, s_recv = socket.socketpair()
            partial = b"incomplete"
            digest = hashlib.sha256(b"incomplete-data-missing").hexdigest()
            header = f"FILE|Peer|broken.zip|1024|{digest}"

            def _send_and_drop():
                s_send.sendall(partial)
                s_send.close()

            t = threading.Thread(target=_send_and_drop, daemon=True)
            t.start()
            try:
                saved = receive_file(
                    s_recv,
                    header,
                    on_ui_print=lambda _: None,
                    download_dir=dl_dir,
                )
                self.assertIsNone(saved)
                self.assertFalse(os.path.exists(os.path.join(dl_dir, "broken.zip")))
                self.assertFalse(os.path.exists(os.path.join(dl_dir, "broken.zip.part")))
            finally:
                t.join(timeout=2.0)
                s_recv.close()

    def test_sha256_mismatch_rejects_file_and_cleans_part(self):
        with tempfile.TemporaryDirectory() as tmp:
            dl_dir = os.path.join(tmp, "downloads")
            s_send, s_recv = socket.socketpair()
            payload = b"corrupted-bytes"
            wrong_digest = "0" * 64
            header = f"FILE|Peer|corrupt.dat|{len(payload)}|{wrong_digest}"

            def _send():
                s_send.sendall(payload)
                s_send.shutdown(socket.SHUT_WR)

            t = threading.Thread(target=_send, daemon=True)
            t.start()
            try:
                saved = receive_file(
                    s_recv,
                    header,
                    on_ui_print=lambda _: None,
                    download_dir=dl_dir,
                )
                ack = recv_line(s_send, MAX_HEADER_BYTES)
                self.assertIsNone(saved)
                self.assertTrue(ack.startswith("FILE_ERR|"))
                self.assertFalse(os.path.exists(os.path.join(dl_dir, "corrupt.dat")))
                self.assertFalse(os.path.exists(os.path.join(dl_dir, "corrupt.dat.part")))
            finally:
                t.join(timeout=2.0)
                s_send.close()
                s_recv.close()


if __name__ == "__main__":
    unittest.main()
