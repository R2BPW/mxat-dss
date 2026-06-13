"""Сторож через systemd sd_notify (ТЗ §8). No-op, если процесс запущен не под systemd."""

from __future__ import annotations

import os
import socket

_ADDR = os.environ.get("NOTIFY_SOCKET")


def _send(msg: str) -> None:
    if not _ADDR:
        return
    addr = "\0" + _ADDR[1:] if _ADDR.startswith("@") else _ADDR
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(msg.encode(), addr)
    except OSError:
        pass


def ready() -> None:
    _send("READY=1")


def notify_alive() -> None:
    """Периодический сигнал «жив» из цикла опроса (WatchdogSec в юните)."""
    _send("WATCHDOG=1")
