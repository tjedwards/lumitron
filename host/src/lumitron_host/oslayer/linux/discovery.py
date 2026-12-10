"""Linux LAN neighbour hints: the kernel ARP table in /proc/net/arp (zero subprocesses)."""

from __future__ import annotations

from pathlib import Path

from ..base import LanDiscovery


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


class ProcArpLan(LanDiscovery):
    def neighbour_ips(self) -> list[str]:
        return read_arp_peers()
