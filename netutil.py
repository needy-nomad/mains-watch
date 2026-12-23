"""Network helpers shared by the daemon and the setup page (Linux and Windows)."""

import ipaddress
import platform
import re
import socket
import subprocess
from typing import Optional

IS_WINDOWS = platform.system() == "Windows"


def ping(ip: str) -> bool:
    """One ICMP ping with a 1 s timeout. True only if the host itself replied."""
    cmd = ["ping", "-n", "1", "-w", "1000", ip] if IS_WINDOWS else ["ping", "-c", "1", "-W", "1", ip]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=4)
    except (subprocess.TimeoutExpired, OSError):
        return False
    if IS_WINDOWS:      # Windows returns 0 even for "Destination host unreachable"; a real reply has TTL=
        return r.returncode == 0 and "TTL=" in r.stdout.upper()
    return r.returncode == 0


def parse_gateway(text: str, windows: bool = IS_WINDOWS) -> Optional[str]:
    """Default gateway from `ip route show default` (Linux) or `route print -4 0.0.0.0` (Windows)."""
    if windows:
        best = None
        for m in re.finditer(r"^\s*0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)\s+\S+\s+(\d+)\s*$",
                             text, re.M):
            if best is None or int(m.group(2)) < best[0]:
                best = (int(m.group(2)), m.group(1))
        return best[1] if best else None
    parts = text.split()
    return parts[parts.index("via") + 1] if "via" in parts else None


def default_gateway() -> str:
    cmd = ["route", "print", "-4", "0.0.0.0"] if IS_WINDOWS else ["ip", "-4", "route", "show", "default"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return parse_gateway(out) or ""


def own_ip(gateway: str) -> Optional[str]:
    """This PC's address on the route to `gateway` (a UDP connect sends no packets)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((gateway, 9))
            return s.getsockname()[0]
    except OSError:
        return None


def local_network():
    """(gateway, own_ip, /24 network) or None when not connected."""
    gateway = default_gateway()
    own = own_ip(gateway) if gateway else None
    if not own:
        return None
    return gateway, own, ipaddress.ip_network(f"{own}/24", strict=False)


class IcmpStream:
    """Pings several hosts many times a second from one socket and remembers when each last
    replied. A sub-second "silent for X s" test needs this: spawning `ping` 100 times a
    second is too heavy, and one `ping` waits a whole second before calling it a miss.

    Uses Linux unprivileged ICMP sockets (root always may). start() returns False where they
    are unavailable (Windows, locked-down kernels); the caller then falls back to ping()."""

    def __init__(self, hosts, every: float) -> None:
        import threading
        self.hosts = [h for h in hosts if h]
        self.every = every
        self.last = {h: 0.0 for h in self.hosts}       # monotonic time of last reply
        self.count = {h: 0 for h in self.hosts}        # replies received
        self._stop = threading.Event()
        self._sock = None

    def start(self) -> bool:
        import threading
        if IS_WINDOWS:
            return False
        try:
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
        except OSError:
            return False
        self._sock.settimeout(0.2)
        import time
        now = time.monotonic()                         # a host only goes silent after we have
        self.last = {h: now for h in self.hosts}       # pinged it for a while: no false cut at start
        threading.Thread(target=self._send, daemon=True).start()
        threading.Thread(target=self._receive, daemon=True).start()
        return True

    def stop(self) -> None:
        self._stop.set()

    def alive(self, host: str, within: float) -> bool:
        """Did `host` reply in the last `within` seconds?"""
        import time
        return time.monotonic() - self.last.get(host, 0.0) < within

    def _send(self) -> None:
        import struct
        import time
        seq, due = 0, time.monotonic()
        while not self._stop.is_set():
            seq = (seq + 1) & 0xFFFF
            packet = struct.pack("!BBHHH", 8, 0, 0, 0, seq) + b"mains-watch"   # echo request;
            for host in self.hosts:                     # the kernel fills in id and checksum
                try:
                    self._sock.sendto(packet, (host, 0))
                except OSError:
                    pass                                # no route right now: counts as silence
            due += self.every
            delay = due - time.monotonic()
            if delay < 0:                               # fell behind (suspend etc.): don't burst
                due, delay = time.monotonic(), 0
            self._stop.wait(delay)

    def _receive(self) -> None:
        import time
        while not self._stop.is_set():
            try:
                data, (host, _port) = self._sock.recvfrom(256)
            except socket.timeout:
                continue
            except OSError:
                self._stop.wait(0.05)
                continue
            if data[:1] == b"\x00" and host in self.last:  # type 0 = echo reply
                self.last[host] = time.monotonic()
                self.count[host] += 1
