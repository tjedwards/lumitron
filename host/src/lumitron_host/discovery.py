"""Shared LAN discovery helpers for Lumitron panels (unicast, ufw-friendly).

Broadcast replies get dropped by ufw, so panels are found with unicast probes:
first to the neighbours already in /proc/net/arp, then (when nothing answered)
with a paced sweep of the local /24. A unicast request creates the conntrack
entry that lets the panel's reply back in.
"""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path
from typing import Callable, Iterable


def local_ipv4() -> str:
    """Return the primary LAN IPv4 address without sending any packets."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 80))  # RFC 5737; picks the default route, sends nothing
            return str(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        return ""


def read_arp_peers() -> list[str]:
    """Read active LAN neighbor IPv4 addresses from /proc/net/arp (zero subprocesses)."""
    ips: list[str] = []
    try:
        lines = Path("/proc/net/arp").read_text(encoding="utf-8").splitlines()
        for line in lines[1:]:
            parts = line.split()
            if len(parts) < 4:
                continue
            ip, _hw_type, flags, mac = parts[0], parts[1], parts[2], parts[3]
            if flags == "0x0" or mac == "00:00:00:00:00:00":
                continue
            if ip.startswith("127.") or ip.endswith(".255"):
                continue
            ips.append(ip)
    except Exception:
        pass
    return ips


def is_broadcast_or_auto(host: str) -> bool:
    h = (host or "").strip().lower()
    return (not h) or h == "auto" or h.endswith(".255")


def subnet_hosts(local_ip: str) -> list[str]:
    """Every host address of local_ip's /24 except local_ip itself ([] if unusable)."""
    parts = local_ip.split(".")
    if len(parts) != 4 or local_ip.startswith("127."):
        return []
    prefix = f"{parts[0]}.{parts[1]}.{parts[2]}."
    return [f"{prefix}{i}" for i in range(1, 255) if f"{prefix}{i}" != local_ip]


async def paced_sweep(
    send: Callable[[str], None],
    skip: Iterable[str] = (),
    should_stop: Callable[[], bool] = lambda: False,
    batch: int = 32,
    pause_s: float = 0.015,
) -> None:
    """Unicast-probe the local /24 in small paced batches (gentle on the WiFi airtime).

    ``send(ip)`` sends one probe; ``should_stop()`` is checked between batches.
    """
    skipped = set(skip)
    hosts = [ip for ip in subnet_hosts(local_ipv4()) if ip not in skipped]
    try:
        for i in range(0, len(hosts), batch):
            if should_stop():
                return
            for ip in hosts[i:i + batch]:
                try:
                    send(ip)
                except OSError:
                    pass
            await asyncio.sleep(pause_s)
    except asyncio.CancelledError:
        pass
