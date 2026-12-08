"""Probe a stock Deco web endpoint without authenticating."""

import re
import socket
import time


def probe(target, source, port=80, timeout=2):
    """Report TCP setup and HTTP time to headers independently."""
    started = time.perf_counter()
    deadline = started + timeout
    tcp_ms = None
    status = None
    error = None
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            if source:
                connection.bind((source, 0))
            connection.connect((target, port))
            tcp_ms = round((time.perf_counter() - started) * 1000, 2)
            connection.settimeout(remaining(deadline))
            connection.sendall(
                f"GET / HTTP/1.1\r\nHost: {target}\r\nConnection: close\r\n\r\n".encode("ascii")
            )
            status = read_status(connection, deadline)
    except (OSError, ValueError) as exc:
        error = type(exc).__name__
    return (
        time.time(), tcp_ms,
        round((time.perf_counter() - started) * 1000, 2) if status is not None else None,
        status, error,
    )


def remaining(deadline):
    seconds = deadline - time.perf_counter()
    if seconds <= 0:
        raise TimeoutError("HTTP response deadline exceeded")
    return seconds


def read_status(connection, deadline):
    header = bytearray()
    limit = 32 * 1024
    while b"\r\n\r\n" not in header and len(header) < limit:
        connection.settimeout(remaining(deadline))
        data = connection.recv(min(4096, limit - len(header)))
        if not data:
            break
        header.extend(data)
    status_line = header.partition(b"\r\n")[0]
    match = re.fullmatch(rb"HTTP/1\.[01] ([1-5][0-9]{2})(?: [^\r\n]*)?", status_line)
    if not match or b"\r\n\r\n" not in header:
        raise ValueError("Incomplete or invalid HTTP response")
    return int(match[1])
