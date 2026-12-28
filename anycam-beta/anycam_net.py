"""The add-on's own network addresses (4.2.0, B92 and B93).

Read from the network interfaces with `ip -j addr`; nothing is sent.

go2rtc offers these addresses to a viewer for WebRTC. go2rtc hides every
address from 172.16.0.0 to 172.31.255.255 as a Docker address, and home
networks and VPNs use that range too, so AnyCam gives go2rtc the list itself
(B93) and names the hidden ones a second time (4.7.3, B95). Only private addresses go on it: the video then uses only the routes
the network gives, never a public address (B92, CrystalHeeler, 2026-10-30).
"""

import ipaddress
import json
import logging
import subprocess
import time

log = logging.getLogger("anycam")

# Interfaces of Docker and Home Assistant's own containers: no viewer reaches them.
_INTERNAL_IFACES = ("docker", "hassio", "veth", "br-")
# Home Assistant OS's own networks (hassio 172.30.32.0/23, docker0 172.30.232.0/23),
# in case an interface has another name.
_INTERNAL_NETS = (ipaddress.ip_network("172.30.32.0/23"),
                  ipaddress.ip_network("172.30.232.0/23"))
# Shared address space (RFC 6598): carrier and VPN networks; Python does not call it private.
_SHARED_NET = ipaddress.ip_network("100.64.0.0/10")
# go2rtc takes this whole range for Docker and does not offer it (4.7.3, B95).
_GO2RTC_HIDDEN_NET = ipaddress.ip_network("172.16.0.0/12")

ADDR_MAX_AGE_S = 30.0
_CACHE: dict = {"t": 0.0, "pairs": []}


def parse_ip_addr_json(text: str) -> list[tuple[str, str]]:
    """(interface, address) pairs from the output of `ip -j addr show up`."""
    try:
        rows = json.loads(text or "[]")
    except ValueError:
        return []
    pairs: list[tuple[str, str]] = []
    for row in rows if isinstance(rows, list) else []:
        name = str(row.get("ifname") or "")
        for info in row.get("addr_info") or []:
            if info.get("family") in ("inet", "inet6") and info.get("local"):
                pairs.append((name, str(info["local"])))
    return pairs


# 4.3.2 (B101): the add-on runs on the host network, so its web server is on
# every network the Pi has. Only Home Assistant's ingress proxy (the
# Supervisor, always 172.30.32.2) and programs on the Pi itself may use it;
# Home Assistant's login protects only the ingress path.
INGRESS_PROXY = ipaddress.ip_address("172.30.32.2")


def is_internal(ip: str) -> bool:
    """5.0.0-rc2: an address on one of Home Assistant's own container networks."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in net for net in _INTERNAL_NETS)


def is_allowed_client(remote: str | None) -> bool:
    """True for Home Assistant's ingress proxy and for the Pi itself (loopback)."""
    try:
        ip = ipaddress.ip_address((remote or "").split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip == INGRESS_PROXY


def is_private_address(addr: str) -> bool:
    """A private, reachable unicast address: no loopback, link-local or public one."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return False
    return ip.is_private or (ip.version == 4 and ip in _SHARED_NET)


def is_hidden_by_go2rtc(addr: str) -> bool:
    """True for an address go2rtc keeps from the viewer unless it is named (B95)."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return ip.version == 4 and ip in _GO2RTC_HIDDEN_NET


def private_addresses(pairs: list[tuple[str, str]]) -> list[str]:
    """The private addresses a viewer can reach, in interface order, no repeats."""
    out: list[str] = []
    for name, addr in pairs:
        if name == "lo" or name.startswith(_INTERNAL_IFACES):
            continue
        if not is_private_address(addr):
            continue
        ip = ipaddress.ip_address(addr)
        if any(ip in net for net in _INTERNAL_NETS):
            continue
        if addr not in out:
            out.append(addr)
    return out


def interface_addresses(max_age: float = ADDR_MAX_AGE_S) -> list[tuple[str, str]]:
    """Every (interface, address) pair of the interfaces that are up. Blocking.

    Kept for max_age seconds, because the scan asks once for each host.
    """
    now = time.monotonic()
    if now - _CACHE["t"] < max_age:
        return list(_CACHE["pairs"])
    try:
        r = subprocess.run(["ip", "-j", "addr", "show", "up"],
                           capture_output=True, text=True, timeout=5)
        pairs = parse_ip_addr_json(r.stdout)
    except (OSError, subprocess.SubprocessError) as ex:
        log.warning(f"Network: could not read the interface addresses ({ex})")
        pairs = []
    _CACHE["t"], _CACHE["pairs"] = now, pairs
    return list(pairs)


def own_private_addresses(max_age: float = ADDR_MAX_AGE_S) -> list[str]:
    """The add-on's private addresses, IPv4 first. Blocking."""
    addrs = private_addresses(interface_addresses(max_age))
    return sorted(addrs, key=lambda a: ipaddress.ip_address(a).version)


def first_private_ipv4() -> str | None:
    """The first private IPv4 address of the add-on, or None. Blocking."""
    for addr in own_private_addresses():
        if ipaddress.ip_address(addr).version == 4:
            return addr
    return None
