"""Finding and opening controllers, with a plain explanation when it fails."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field

import hid

from .system import PollBenchError

KNOWN_PADS = {
    (0x054C, 0x0CE6): "Sony DualSense",
    (0x054C, 0x0DF2): "Sony DualSense Edge",
    (0x054C, 0x05C4): "Sony DualShock 4",
    (0x054C, 0x09CC): "Sony DualShock 4 v2",
    (0x045E, 0x02FD): "Xbox One S Controller",
    (0x045E, 0x0B12): "Xbox Series Controller",
}

USAGE_PAGE_GENERIC = 0x01
USAGE_JOYSTICK = 0x04
USAGE_GAMEPAD = 0x05

CONNECTIONS = {1: "USB", 2: "Bluetooth"}  # hidapi's bus_type

# Programs that often take a controller for themselves or hide it.
GRABBERS = {
    "ds4windows.exe": "DS4Windows (turn off 'Hide DS4 Controller', or close it)",
    "rewasd.exe": "reWASD (turn off remapping for this controller, or close it)",
    "rewasdservice.exe": "reWASD service (turn off remapping for this controller)",
    "hidhideclient.exe": "HidHide (un-hide the controller there)",
    "steam.exe": "Steam (turn off Steam Input for this controller, or close Steam)",
    "dualsensex.exe": "DualSenseX (close it)",
    "dsx.exe": "DSX (close it)",
}


class DeviceOpenError(PollBenchError):
    pass


@dataclass
class DeviceInfo:
    path: bytes = field(repr=False)
    vid: int
    pid: int
    name: str
    usage_page: int
    usage: int
    is_known_pad: bool
    connection: str = ""
    # Only used to find the same controller again after it was unplugged.
    # Never shown and never saved.
    serial: str = field(default="", repr=False)
    other_paths: tuple[bytes, ...] = field(default=(), repr=False)
    note: str = ""  # e.g. "2 controllers found, measuring number 0"

    @property
    def label(self) -> str:
        return f"{self.name} ({self.vid:04X}:{self.pid:04X})"


def _name_for(d: dict) -> str:
    key = (d["vendor_id"], d["product_id"])
    if key in KNOWN_PADS:
        return KNOWN_PADS[key]
    manu = (d.get("manufacturer_string") or "").strip()
    prod = (d.get("product_string") or "").strip()
    return (f"{manu} {prod}").strip() or "Unknown HID device"


def is_gamepad(info: DeviceInfo) -> bool:
    return (info.usage_page == USAGE_PAGE_GENERIC
            and info.usage in (USAGE_JOYSTICK, USAGE_GAMEPAD))


def find_gamepads(include_all: bool = False) -> list[DeviceInfo]:
    """Game controllers, well-known ones first. include_all: every HID device."""
    out: list[DeviceInfo] = []
    for d in hid.enumerate():
        vid, pid = d["vendor_id"], d["product_id"]
        info = DeviceInfo(
            path=d["path"],
            vid=vid,
            pid=pid,
            name=_name_for(d),
            usage_page=d.get("usage_page", 0),
            usage=d.get("usage", 0),
            is_known_pad=(vid, pid) in KNOWN_PADS,
            connection=CONNECTIONS.get(d.get("bus_type", 0), ""),
            serial=(d.get("serial_number") or "").strip(),
        )
        if include_all or is_gamepad(info):
            out.append(info)
    # The path settles ties, so two equal controllers keep their numbers.
    out.sort(key=lambda x: (not is_gamepad(x), not x.is_known_pad, x.name, x.path))
    return out


def find_again(info: DeviceInfo, pads: list[DeviceInfo]) -> DeviceInfo | None:
    """The controller `info` among `pads`, or None if it isn't there (yet).

    Its path can change when it is plugged in again, and an identical second
    controller must never be mistaken for it.
    """
    same = [p for p in pads if (p.vid, p.pid) == (info.vid, info.pid)]
    for p in same:
        if p.path == info.path:
            return p
    new = [p for p in same if p.path not in info.other_paths]
    if info.serial:
        for p in new:
            if p.serial == info.serial:
                return p
        new = [p for p in new if not p.serial]
    return new[0] if len(new) == 1 else None


def running_grabbers() -> list[str]:
    """Known controller tools that are running now (asks Windows' own tasklist)."""
    try:
        res = subprocess.run(
            ["tasklist", "/fo", "csv", "/nh"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
        )
        running = res.stdout.lower()
    except Exception:
        return []
    return [hint for exe, hint in GRABBERS.items() if f'"{exe}"' in running]


def diagnose_open_failure(info: DeviceInfo, err: Exception) -> str:
    lines = [f"Could not open {info.label}: {err}."]
    culprits = running_grabbers()
    if culprits:
        lines.append("These programs are running and may be holding it:")
        lines += [f"  - {c}" for c in culprits]
    else:
        lines.append(
            "Another program may be holding it (DS4Windows, Steam Input, reWASD, "
            "HidHide), or it was just unplugged. Plug it in again and retry."
        )
    return "\n".join(lines)


def open_device(info: DeviceInfo) -> "hid.device":
    dev = hid.device()
    try:
        dev.open_path(info.path)
    except (OSError, ValueError) as e:
        raise DeviceOpenError(diagnose_open_failure(info, e)) from e
    return dev


def pick_device(selector: str | None) -> DeviceInfo:
    """The controller to measure: by --device (number or VID:PID), else the first."""
    pads = find_gamepads()
    if not pads:
        raise DeviceOpenError(
            "No controller found.\n"
            "  - Is it plugged in with a USB cable that carries data, and switched on?\n"
            "  - DS4Windows or HidHide can hide the real controller. Un-hide it or "
            "close them.\n"
            "  - 'pollbench list --all' shows every input device Windows reports."
        )
    if selector is None:
        chosen = pads[0]
        if len(pads) > 1:
            chosen.note = (
                f"{len(pads)} controllers found, measuring number 0. "
                "'pollbench list' shows them; choose with --device."
            )
    elif ":" in selector:
        try:
            vid, pid = (int(part, 16) for part in selector.split(":", 1))
        except ValueError:
            raise DeviceOpenError(_bad_selector(selector)) from None
        matches = [p for p in pads if (p.vid, p.pid) == (vid, pid)]
        if not matches:
            raise DeviceOpenError(
                f"No controller with ID {vid:04X}:{pid:04X}. "
                "'pollbench list' shows what is connected."
            )
        chosen = matches[0]
        if len(matches) > 1:
            chosen.note = (
                f"{len(matches)} controllers have this ID, measuring number "
                f"{pads.index(chosen)}. Use the number to choose."
            )
    else:
        try:
            idx = int(selector)
        except ValueError:
            raise DeviceOpenError(_bad_selector(selector)) from None
        if not 0 <= idx < len(pads):
            raise DeviceOpenError(
                f"There is no controller number {idx}. "
                "'pollbench list' shows what is connected."
            )
        chosen = pads[idx]
    chosen.other_paths = tuple(p.path for p in pads if p is not chosen)
    return chosen


def _bad_selector(selector: str) -> str:
    return (
        f"--device {selector}: use a number from 'pollbench list' (for example 0) "
        "or an ID such as 054C:0CE6."
    )
