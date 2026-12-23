"""Chromium `ERR_UNSAFE_PORT`-aware dynamic localhost TCP port allocator."""

from __future__ import annotations

import socket
from typing import Iterable

# Complete Chromium restricted port blacklist (net/base/port_util.cc)
CHROMIUM_UNSAFE_PORTS: frozenset[int] = frozenset(
    {
        1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69,
        77, 79, 87, 95, 101, 102, 103, 104, 109, 110, 111, 113, 115, 117, 119,
        123, 135, 137, 139, 143, 161, 179, 389, 427, 465, 512, 513, 514, 515,
        526, 530, 531, 532, 540, 548, 554, 556, 563, 587, 601, 636, 989, 990,
        993, 995, 1719, 1720, 1723, 2049, 3659, 4045, 5060, 5061, 6000, 6566,
        6665, 6666, 6667, 6668, 6669, 6697, 10080,
    }
)


def is_safe_browser_port(port: int) -> bool:
    return 1024 <= int(port) <= 65535 and int(port) not in CHROMIUM_UNSAFE_PORTS


def is_local_port_free(port: int, host: str = "127.0.0.1") -> bool:
    if not is_safe_browser_port(port):
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, int(port)))
            return True
        except OSError:
            return False


def pick_safe_port(
    preferred: int = 8765,
    *,
    host: str = "127.0.0.1",
    candidates: Iterable[int] = (),
) -> int:
    """Allocate a free, Chromium-safe localhost TCP port."""
    ordered = [preferred, *candidates]
    for port in ordered:
        if is_local_port_free(port, host=host):
            return int(port)
    for _ in range(32):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, 0))
            port = int(sock.getsockname()[1])
        if is_safe_browser_port(port):
            return port
    raise RuntimeError("无法分配可用的本地安全端口")
