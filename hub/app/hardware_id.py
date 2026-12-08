"""0.8.0: installation ID calculated from the hardware (never stored).

The ID is recomputed on every start from the machine itself, so it survives uninstalling and reinstalling
CANE-IT (and reinstalling Windows when the anchor is readable), and a backup restored on another machine
never carries it along: that machine computes its own.

Components (only salted SHA-256 hashes ever leave this module; serial numbers are never shown or sent):
  anchor   SMBIOS system UUID + motherboard (baseboard) serial number.
  support  system serial number, processor ID, Windows MachineGuid and the MAC addresses of physical
           network adapters (virtual, VPN, Bluetooth and USB adapters are ignored).

Matching a license (``matches``):
  * the anchor is readable on both sides and equal  -> same machine (network card, disk, RAM may change);
  * the anchor is readable on both sides and differs -> another machine (motherboard change = transfer);
  * otherwise at least 3 of the 4 support components must match (all of them if fewer than 3 are readable).

Values written by manufacturers as placeholders («To be filled by O.E.M.», all-zero UUIDs, «Default
string», …) are discarded so that generic boards do not all share one ID.

On Windows the values are read with documented Win32 APIs through ctypes (GetSystemFirmwareTable for
SMBIOS, GetAdaptersAddresses for network adapters, the registry for MachineGuid): no WMI, no PowerShell,
no console windows.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
import struct
import sys
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path

LOGGER = logging.getLogger("caneit.attendance.hardware")
SALT = "CANEIT-HW-1"
SUPPORT = ("system_serial", "cpu_id", "machine_guid", "macs")

_JUNK = re.compile(
    r"^(|0+|f+|none|null|n/?a|na|unknown|default( string)?|system serial number|serial number|base board serial number|"
    r"to be filled by o\.?e\.?m\.?|o\.?e\.?m\.?|not (applicable|available|specified)|chassis serial number|"
    r"123456789|1234567890|x+|empty|invalid|not settable|system product name|\.+|-+)$",
    re.IGNORECASE,
)
_JUNK_UUIDS = {
    "00000000-0000-0000-0000-000000000000", "ffffffff-ffff-ffff-ffff-ffffffffffff",
    "03000200-0400-0500-0006-000700080009",  # common placeholder on generic boards
    "12345678-1234-5678-90ab-cddeefaabbcc",
}
_VIRTUAL_NIC = re.compile(
    r"virtual|hyper-v|vmware|virtualbox|vbox|tap-|tap |tun|vpn|wireguard|openvpn|fortinet|cisco anyconnect|zerotier|tailscale|"
    r"hamachi|loopback|bluetooth|wi-?fi direct|wan miniport|teredo|isatap|6to4|kernel debug|npcap|docker|wsl|vethernet|"
    r"remote ndis|rndis|usb|android|iphone|bridge|team|multiplexor|pseudo|microsoft kernel|ras async",
    re.IGNORECASE,
)


def clean(value: str | None) -> str:
    value = (value or "").strip().strip("\x00").strip()
    if _JUNK.match(value) or value.lower() in _JUNK_UUIDS:
        return ""
    if len(set(value.replace("-", "").replace(":", ""))) <= 1:  # «000000», «FFFFFF», «------»
        return ""
    return value


def _h(name: str, value: str) -> str:
    return hashlib.sha256(f"{SALT}|{name}|{value.strip().upper()}".encode("utf-8")).hexdigest()[:32]


@dataclass
class Fingerprint:
    anchor: str = ""
    system_serial: str = ""
    cpu_id: str = ""
    machine_guid: str = ""
    macs: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"anchor": self.anchor, "system_serial": self.system_serial, "cpu_id": self.cpu_id,
                "machine_guid": self.machine_guid, "macs": sorted(self.macs)}

    @classmethod
    def from_dict(cls, data: dict | None) -> "Fingerprint":
        data = data or {}
        return cls(anchor=str(data.get("anchor") or ""), system_serial=str(data.get("system_serial") or ""),
                   cpu_id=str(data.get("cpu_id") or ""), machine_guid=str(data.get("machine_guid") or ""),
                   macs=[str(m) for m in (data.get("macs") or []) if m])

    def known_support(self) -> int:
        return sum(1 for name in SUPPORT if getattr(self, name))

    @property
    def installation_id(self) -> str:
        source = self.anchor or "|".join(f"{n}={getattr(self, n) if n != 'macs' else ','.join(sorted(self.macs))}" for n in SUPPORT)
        digest = hashlib.sha256(f"CANEIT-ID-1|{source}".encode()).digest()
        text = base64.b32encode(digest).decode().replace("=", "")
        return "CANE-" + "-".join(text[i:i + 4] for i in range(0, 16, 4))


def from_raw(raw: dict) -> Fingerprint:
    """Build the hashed fingerprint from raw component values (also used by tests)."""
    system_uuid = clean(raw.get("system_uuid")).lower()
    board = clean(raw.get("board_serial"))
    anchor_parts = [p for p in (f"uuid={system_uuid}" if system_uuid else "", f"board={board.upper()}" if board else "") if p]
    macs = sorted({_h("mac", m.replace("-", ":").upper()) for m in raw.get("macs") or [] if clean(m)})
    return Fingerprint(
        anchor=_h("anchor", "|".join(anchor_parts)) if anchor_parts else "",
        system_serial=_h("system_serial", s) if (s := clean(raw.get("system_serial"))) else "",
        cpu_id=_h("cpu_id", c) if (c := clean(raw.get("cpu_id"))) else "",
        machine_guid=_h("machine_guid", g.lower()) if (g := clean(raw.get("machine_guid"))) else "",
        macs=macs,
    )


def matches(licensed: Fingerprint, current: Fingerprint) -> bool:
    if licensed.anchor and current.anchor:
        return licensed.anchor == current.anchor
    hits = 0
    for name in ("system_serial", "cpu_id", "machine_guid"):
        a, b = getattr(licensed, name), getattr(current, name)
        if a and b and a == b:
            hits += 1
    if licensed.macs and current.macs and set(licensed.macs) & set(current.macs):
        hits += 1
    # Few readable components (rare: some VMs): then every one of them must match.
    needed = min(3, licensed.known_support())
    return needed >= 1 and hits >= needed


# ------------------------------------------------------------------ readers
def _parse_smbios(data: bytes) -> dict:
    """Parse the raw SMBIOS table (types 1, 2 and 4)."""
    out: dict = {}
    i = 0
    while i + 4 <= len(data):
        stype, length = data[i], data[i + 1]
        if length < 4 or i + length > len(data):
            break
        formatted = data[i:i + length]
        end = data.find(b"\x00\x00", i + length)
        if end < 0:
            break
        strings = data[i + length:end].split(b"\x00")

        def s(offset: int) -> str:
            if offset >= len(formatted):
                return ""
            index = formatted[offset]
            if index == 0 or index > len(strings):
                return ""
            return strings[index - 1].decode("latin-1", "replace").strip()

        if stype == 1 and length >= 0x19:
            out.setdefault("system_serial", s(0x07))
            u = formatted[0x08:0x18]
            if len(u) == 16:
                out.setdefault("system_uuid", str(uuid.UUID(bytes_le=bytes(u))))
        elif stype == 2 and length >= 0x08:
            out.setdefault("board_serial", s(0x07))
        elif stype == 4 and length >= 0x10:
            pid = formatted[0x08:0x10]
            if any(pid):
                out.setdefault("cpu_id", pid.hex().upper())
        elif stype == 127:
            break
        i = end + 2
    return out


def _windows_raw() -> dict:
    import ctypes
    from ctypes import wintypes
    raw: dict = {}
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    provider = struct.unpack(">I", b"RSMB")[0]
    size = kernel32.GetSystemFirmwareTable(provider, 0, None, 0)
    if size:
        buf = ctypes.create_string_buffer(size)
        if kernel32.GetSystemFirmwareTable(provider, 0, buf, size) == size:
            table_len = struct.unpack_from("<I", buf.raw, 4)[0]
            raw.update(_parse_smbios(buf.raw[8:8 + table_len]))
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            raw["machine_guid"] = str(winreg.QueryValueEx(key, "MachineGuid")[0])
    except OSError:
        pass
    raw["macs"] = _windows_macs(ctypes, wintypes)
    return raw


def _windows_macs(ctypes, wintypes) -> list[str]:
    class IP_ADAPTER_ADDRESSES(ctypes.Structure):
        pass
    IP_ADAPTER_ADDRESSES._fields_ = [
        ("Length", wintypes.ULONG), ("IfIndex", wintypes.DWORD),
        ("Next", ctypes.POINTER(IP_ADAPTER_ADDRESSES)), ("AdapterName", ctypes.c_char_p),
        ("FirstUnicastAddress", ctypes.c_void_p), ("FirstAnycastAddress", ctypes.c_void_p),
        ("FirstMulticastAddress", ctypes.c_void_p), ("FirstDnsServerAddress", ctypes.c_void_p),
        ("DnsSuffix", ctypes.c_wchar_p), ("Description", ctypes.c_wchar_p), ("FriendlyName", ctypes.c_wchar_p),
        ("PhysicalAddress", ctypes.c_ubyte * 8), ("PhysicalAddressLength", wintypes.ULONG),
        ("Flags", wintypes.ULONG), ("Mtu", wintypes.DWORD), ("IfType", wintypes.DWORD),
    ]
    iphlpapi = ctypes.WinDLL("iphlpapi")
    size = wintypes.ULONG(32 * 1024)
    for _ in range(3):
        buf = ctypes.create_string_buffer(size.value)
        # AF_UNSPEC, GAA_FLAG_INCLUDE_ALL_INTERFACES (0x100): include adapters that are currently down.
        rc = iphlpapi.GetAdaptersAddresses(0, 0x100, None, buf, ctypes.byref(size))
        if rc == 0:
            break
        if rc != 111:  # ERROR_BUFFER_OVERFLOW
            return []
    else:
        return []
    macs: list[str] = []
    node = ctypes.cast(buf, ctypes.POINTER(IP_ADAPTER_ADDRESSES))
    while node:
        a = node.contents
        description = f"{a.Description or ''} {a.FriendlyName or ''}"
        # 6 = Ethernet, 71 = IEEE 802.11 (Wi-Fi). Everything else (loopback, tunnels, PPP…) is ignored.
        if a.IfType in (6, 71) and a.PhysicalAddressLength == 6 and not _VIRTUAL_NIC.search(description):
            mac = bytes(a.PhysicalAddress[:6])
            if not (mac[0] & 0x02):  # locally administered (random / virtual) addresses are not hardware
                macs.append(":".join(f"{b:02X}" for b in mac))
        node = a.Next
    return macs


def _linux_raw() -> dict:
    def read(path: str) -> str:
        try:
            return Path(path).read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return ""
    raw = {"system_uuid": read("/sys/class/dmi/id/product_uuid"), "board_serial": read("/sys/class/dmi/id/board_serial"),
           "system_serial": read("/sys/class/dmi/id/product_serial"), "machine_guid": read("/etc/machine-id")}
    macs = []
    for nic in Path("/sys/class/net").glob("*"):
        if "/virtual/" in str(nic.resolve()) or _VIRTUAL_NIC.search(nic.name):
            continue
        mac = read(str(nic / "address")).upper()
        if mac and not (int(mac[:2], 16) & 0x02):
            macs.append(mac)
    raw["macs"] = macs
    return raw


def read_raw() -> dict:
    try:
        return _windows_raw() if sys.platform == "win32" else _linux_raw()
    except Exception as exc:  # noqa: BLE001 - never stop the service because a component can't be read
        LOGGER.warning("No se pudo leer el hardware para el ID de instalación: %s", exc)
        return {}


_LOCK = threading.Lock()
_CACHE: Fingerprint | None = None


def current(refresh: bool = False) -> Fingerprint:
    """The hashed fingerprint of this machine (computed once per process)."""
    global _CACHE
    with _LOCK:
        if _CACHE is None or refresh:
            override = os.environ.get("CANEIT_HW_OVERRIDE")  # containers only: a fixed identity for the host
            raw = {"system_uuid": override} if override else read_raw()
            _CACHE = from_raw(raw)
            if not _CACHE.anchor and _CACHE.known_support() < 2:
                LOGGER.error("Este equipo no expone suficientes datos de hardware para un ID estable.")
        return _CACHE


def describe() -> dict:
    fp = current()
    return {"installation_id": fp.installation_id, "anchor": bool(fp.anchor), "support_components": fp.known_support(),
            "stable": bool(fp.anchor) or fp.known_support() >= 3}
