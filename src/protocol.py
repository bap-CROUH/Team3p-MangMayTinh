"""Application-layer protocol helpers and safe TCP stream framing."""

from __future__ import annotations

import socket

from config import MAX_HEADER_BYTES


def recv_exact(sock: socket.socket, n_bytes: int) -> bytes:
    """Read exactly n_bytes from a TCP socket or raise ConnectionError on EOF."""
    if n_bytes < 0:
        raise ValueError("n_bytes must be non-negative")
    if n_bytes == 0:
        return b""

    chunks: list[bytes] = []
    received = 0
    while received < n_bytes:
        chunk = sock.recv(n_bytes - received)
        if not chunk:
            raise ConnectionError("Connection closed before receiving expected bytes")
        chunks.append(chunk)
        received += len(chunk)
    return b"".join(chunks)


def recv_line(sock: socket.socket, max_bytes: int = MAX_HEADER_BYTES) -> str | None:
    """
    Read a newline-terminated UTF-8 header line from a TCP socket.

    Returns None on clean EOF before any byte is read.
    Raises ValueError if the line exceeds max_bytes, or ConnectionError on mid-line EOF.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")

    buf = bytearray()
    while True:
        chunk = sock.recv(1)
        if not chunk:
            if not buf:
                return None
            raise ConnectionError("Connection closed mid-header")
        if chunk == b"\n":
            break
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise ValueError(f"Header line exceeds {max_bytes} bytes")

    return bytes(buf).rstrip(b"\r").decode("utf-8")


def _validate_field(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty")
    if any(ch in cleaned for ch in ("|", "\n", "\r")):
        raise ValueError(f"{field_name} must not contain '|', '\\n', or '\\r'")
    return cleaned


def pack_hello(peer_id: str, name: str, tcp_port: int, status: str) -> bytes:
    """Pack a 5-field UDP presence beacon: HELLO|<peer_id>|<name>|<tcp_port>|<status>."""
    pid = _validate_field(peer_id, "peer_id")
    display_name = _validate_field(name, "name")
    port = int(tcp_port)
    if not 1 <= port <= 65535:
        raise ValueError("tcp_port must be between 1 and 65535")
    if status not in ("online", "away"):
        raise ValueError("status must be 'online' or 'away'")
    return f"HELLO|{pid}|{display_name}|{port}|{status}".encode("utf-8")


def unpack_hello(data: bytes) -> dict:
    """Parse and validate a UDP HELLO beacon into a peer metadata dictionary."""
    text = data.decode("utf-8").strip("\r\n")
    parts = text.split("|")
    if len(parts) != 5 or parts[0] != "HELLO":
        raise ValueError("Invalid HELLO packet format")

    _, peer_id, name, port_str, status = parts
    pid = _validate_field(peer_id, "peer_id")
    display_name = _validate_field(name, "name")
    port = int(port_str)
    if not 1 <= port <= 65535:
        raise ValueError("tcp_port out of range")
    if status not in ("online", "away"):
        raise ValueError("Invalid peer status")

    return {
        "peer_id": pid,
        "name": display_name,
        "tcp_port": port,
        "status": status,
    }


def pack_intro(peer_id: str, name: str, tcp_port: int) -> bytes:
    """Pack a TCP chat handshake line: INTRO|<peer_id>|<name>|<tcp_port>\\n."""
    pid = _validate_field(peer_id, "peer_id")
    display_name = _validate_field(name, "name")
    port = int(tcp_port)
    if not 1 <= port <= 65535:
        raise ValueError("tcp_port must be between 1 and 65535")
    return f"INTRO|{pid}|{display_name}|{port}\n".encode("utf-8")


def pack_msg(text: str) -> bytes:
    """Pack a length-prefixed UTF-8 chat message: MSG|<byte_len>\\n<utf8_bytes>."""
    payload = text.encode("utf-8")
    header = f"MSG|{len(payload)}\n".encode("utf-8")
    return header + payload


def pack_bye() -> bytes:
    """Pack a clean chat disconnect frame."""
    return b"BYE\n"


def pack_file_header(sender_name: str, safe_filename: str, file_size: int, sha256: str) -> bytes:
    """Pack a file transfer header: FILE|<sender>|<filename>|<size>|<sha256>\\n."""
    sender = _validate_field(sender_name, "sender_name")
    filename = _validate_field(safe_filename, "safe_filename")
    size = int(file_size)
    if size < 0:
        raise ValueError("file_size must be non-negative")
    digest = _validate_field(sha256, "sha256")
    return f"FILE|{sender}|{filename}|{size}|{digest}\n".encode("utf-8")


def pack_file_ok() -> bytes:
    """Pack a positive file integrity acknowledgment."""
    return b"FILE_OK\n"


def pack_file_err(reason: str) -> bytes:
    """Pack a negative file transfer acknowledgment."""
    cleaned = reason.replace("\r", " ").replace("\n", " ").replace("|", "/").strip()
    if not cleaned:
        cleaned = "Unknown file transfer error"
    return f"FILE_ERR|{cleaned}\n".encode("utf-8")
