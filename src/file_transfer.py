"""Dedicated-TCP binary file transfer with chunking, SHA-256 verification, and .part safety."""

from __future__ import annotations

import hashlib
import os
import re
import socket
from typing import Callable

from config import CHUNK_SIZE, DOWNLOAD_DIR, MAX_HEADER_BYTES
from protocol import pack_file_err, pack_file_header, pack_file_ok, recv_line

_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _sanitize_filename(raw_name: str) -> str:
    """Strip directory traversal components and OS-forbidden characters."""
    # Handle both Windows ('\') and POSIX ('/') separators regardless of host OS.
    base = raw_name.replace("\\", "/").split("/")[-1].strip()
    cleaned = _INVALID_FILENAME_CHARS.sub("_", base).strip(". ")
    if not cleaned or cleaned in (".", ".."):
        return "received_file"
    return cleaned


def _resolve_unique_path(directory: str, filename: str) -> str:
    """Return a non-colliding path in directory, appending _(1), _(2), ... if needed."""
    candidate = os.path.join(directory, filename)
    if not os.path.exists(candidate) and not os.path.exists(f"{candidate}.part"):
        return candidate

    stem, ext = os.path.splitext(filename)
    counter = 1
    while True:
        numbered = os.path.join(directory, f"{stem}_({counter}){ext}")
        if not os.path.exists(numbered) and not os.path.exists(f"{numbered}.part"):
            return numbered
        counter += 1


def _compute_sha256(file_path: str) -> str:
    """Stream a file in CHUNK_SIZE blocks to compute its SHA-256 hex digest."""
    hasher = hashlib.sha256()
    with open(file_path, "rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def send_file(
    peer_ip: str,
    peer_tcp_port: int,
    sender_name: str,
    file_path: str,
    on_ui_print: Callable[[str], None] | None = None,
    *,
    timeout: float = 15.0,
) -> bool:
    """
    Send a file to a peer over a dedicated TCP connection.

    Returns True if the peer acknowledges with FILE_OK, False otherwise.
    """
    ui_print = on_ui_print or print

    if not os.path.isfile(file_path):
        ui_print(f"[!] File not found: {file_path}")
        return False

    safe_name = _sanitize_filename(file_path)
    try:
        file_size = os.path.getsize(file_path)
        sha256 = _compute_sha256(file_path)
    except OSError as exc:
        ui_print(f"[!] Cannot read '{file_path}': {exc}")
        return False

    ui_print(f"[*] Sending {safe_name} ({_format_size(file_size)}) ...")
    sock: socket.socket | None = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect((peer_ip, int(peer_tcp_port)))

        header = pack_file_header(sender_name, safe_name, file_size, sha256)
        sock.sendall(header)

        if file_size == 0:
            ui_print(f"[*] Sending {safe_name} ... 100%")
        else:
            sent = 0
            next_milestone = 25
            with open(file_path, "rb") as fh:
                while sent < file_size:
                    chunk = fh.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    sock.sendall(chunk)
                    sent += len(chunk)
                    pct = (sent * 100) // file_size
                    while next_milestone <= 100 and pct >= next_milestone:
                        ui_print(f"[*] Sending {safe_name} ... {next_milestone}%")
                        next_milestone += 25

        ack = recv_line(sock, MAX_HEADER_BYTES)
        if ack == "FILE_OK":
            ui_print(f"[*] Sent {safe_name} (100% Done, SHA-256 verified).")
            return True

        reason = ack.split("|", 1)[1] if ack and ack.startswith("FILE_ERR|") else (ack or "No acknowledgment")
        ui_print(f"[!] File transfer failed for {safe_name}: {reason}")
        return False
    except (OSError, ConnectionError, ValueError) as exc:
        ui_print(f"[!] File transfer interrupted for {safe_name}: {exc}")
        return False
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def receive_file(
    conn: socket.socket,
    header_line: str,
    on_ui_print: Callable[[str], None] | None = None,
    download_dir: str = DOWNLOAD_DIR,
) -> str | None:
    """
    Receive an incoming file on an already-accepted TCP connection.

    Writes to a temporary .part file, verifies SHA-256, and renames atomically on success.
    Returns the saved file path on success, or None on failure.
    """
    ui_print = on_ui_print or print
    part_path: str | None = None

    try:
        parts = header_line.split("|", 4)
        if len(parts) != 5 or parts[0] != "FILE":
            raise ValueError("Invalid FILE header")

        _, sender_name, raw_name, size_str, expected_sha256 = parts
        file_size = int(size_str)
        if file_size < 0:
            raise ValueError("Negative file size")

        safe_name = _sanitize_filename(raw_name)
        os.makedirs(download_dir, exist_ok=True)
        dest_path = _resolve_unique_path(download_dir, safe_name)
        part_path = f"{dest_path}.part"
        final_name = os.path.basename(dest_path)

        ui_print(f"[*] Receiving {final_name} ({_format_size(file_size)}) from {sender_name} ...")

        hasher = hashlib.sha256()
        received = 0
        next_milestone = 25

        conn.settimeout(30.0)
        with open(part_path, "wb") as fh:
            while received < file_size:
                to_read = min(CHUNK_SIZE, file_size - received)
                chunk = conn.recv(to_read)
                if not chunk:
                    raise ConnectionError("Sender disconnected before transfer completed")
                fh.write(chunk)
                hasher.update(chunk)
                received += len(chunk)

                pct = (received * 100) // file_size
                while next_milestone <= 100 and pct >= next_milestone:
                    ui_print(f"[*] Receiving {final_name} ... {next_milestone}%")
                    next_milestone += 25

        if file_size == 0:
            ui_print(f"[*] Receiving {final_name} ... 100%")

        actual_sha256 = hasher.hexdigest()
        if actual_sha256 != expected_sha256:
            raise ValueError("SHA-256 checksum mismatch")

        os.replace(part_path, dest_path)
        part_path = None

        try:
            conn.sendall(pack_file_ok())
        except OSError:
            pass

        ui_print(f"[*] Saved file from {sender_name} to {dest_path} (SHA-256 OK).")
        return dest_path
    except (OSError, ConnectionError, ValueError, UnicodeError) as exc:
        ui_print(f"[!] Failed to receive file: {exc}")
        try:
            conn.sendall(pack_file_err(str(exc)))
        except OSError:
            pass
        return None
    finally:
        if part_path and os.path.exists(part_path):
            try:
                os.remove(part_path)
            except OSError:
                pass
        try:
            conn.close()
        except OSError:
            pass
