"""KDE Plasma (KWin Wayland) equivalents for the GNOME-specific probes.

The server was written against GNOME and reads three things from its D-Bus
services:

================================  ===============================================
org.gnome.Mutter.DisplayConfig    monitor layout (`cu_display.read_layout`)
org.gnome.ScreenSaver.GetActive   lock state (`cu_sys.screen_locked`)
org.gnome.Mutter.IdleMonitor      idle time (`cu_sys.idle_ms`)
================================  ===============================================

None of them exist on Plasma, so every tool that needs the layout (screenshot,
click, key, type_text, display_info, ...) failed with "The name is not
activatable" even though the desktop supports everything the server needs:
KWin exports the freedesktop ScreenSaver interface, xdg-desktop-portal serves
the same capture interfaces, and /dev/uinput injection is compositor-neutral.

This module supplies the Plasma versions. Each probe returns `None` when the
service is absent, which tells the caller to keep using the GNOME path: a
machine where both work keeps behaving exactly as before, and a non-Plasma
session never reaches this code at all.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time

PROBE_TIMEOUT = 5.0

SCREENSAVER_DEST = "org.freedesktop.ScreenSaver"
SCREENSAVER_PATH = "/ScreenSaver"
SCREENSAVER_IFACE = "org.freedesktop.ScreenSaver"


def _run(argv: list[str], timeout: float = PROBE_TIMEOUT):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def detected() -> bool:
    """True on a Plasma Wayland session, i.e. where the GNOME probes are absent."""
    desktop = (os.environ.get("XDG_CURRENT_DESKTOP") or "").upper()
    session = (os.environ.get("XDG_SESSION_TYPE") or "").lower()
    return "KDE" in desktop and session == "wayland"


# --------------------------------------------------------------------------- #
# display geometry
# --------------------------------------------------------------------------- #
def describe_layout() -> list[dict]:
    """Enabled, connected outputs from `kscreen-doctor -j`.

    The dicts are shaped like the server's Monitor dataclass so that
    `cu_display.read_layout` can convert them without importing its own caller
    (which would be a cycle). Logical sizes are already divided by the output
    scale, because every coordinate the server exposes is logical.
    """
    if not shutil.which("kscreen-doctor"):
        return []
    completed = _run(["kscreen-doctor", "-j"])
    if completed is None or completed.returncode != 0 or not completed.stdout.strip():
        return []
    try:
        payload = json.loads(completed.stdout)
    except ValueError:
        return []

    described: list[dict] = []
    for output in payload.get("outputs") or []:
        if not (output.get("enabled") and output.get("connected")):
            continue
        position = output.get("pos") or {}
        size = output.get("size") or {}
        scale = float(output.get("scale") or 1.0) or 1.0
        modes = {str(mode.get("id")): mode for mode in output.get("modes") or []}
        current = modes.get(str(output.get("currentModeId"))) or {}
        physical_width = int(size.get("width") or 0)
        physical_height = int(size.get("height") or 0)
        if not (physical_width and physical_height):
            continue
        described.append({
            "connector": str(output.get("name") or "unknown"),
            "vendor": str(output.get("manufacturer") or ""),
            "product": str(output.get("model") or ""),
            "x": int(position.get("x") or 0),
            "y": int(position.get("y") or 0),
            "width": max(1, round(physical_width / scale)),
            "height": max(1, round(physical_height / scale)),
            "scale": scale,
            "primary": int(output.get("priority") or 99) == 1,
            "refresh": float(current.get("refreshRate") or 0.0),
        })
    return described


# --------------------------------------------------------------------------- #
# session state
# --------------------------------------------------------------------------- #
def _call(dest: str, path: str, iface: str, method: str, signature: str):
    import gi

    gi.require_version("Gio", "2.0")
    gi.require_version("GLib", "2.0")
    from gi.repository import Gio, GLib

    connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    reply = connection.call_sync(
        dest, path, iface, method, None,
        GLib.VariantType.new(signature), Gio.DBusCallFlags.NONE,
        int(PROBE_TIMEOUT * 1000), None,
    )
    return reply.unpack()


def screen_locked() -> bool | None:
    """Lock state from the freedesktop ScreenSaver interface KWin exports."""
    try:
        (active,) = _call(SCREENSAVER_DEST, SCREENSAVER_PATH, SCREENSAVER_IFACE, "GetActive", "(b)")
    except Exception:  # noqa: BLE001 - an absent service is not an error here
        return None
    return bool(active)


def idle_ms() -> int | None:
    """Milliseconds since the seat went idle, or `None` when Plasma cannot say.

    Plasma has no Mutter-style idle monitor, and its ScreenSaver interface
    leaves GetSessionIdleTime unimplemented, so logind's IdleHint is the only
    cheap signal. It is coarse: IdleHint=no means "not completely idle", not
    "the user is typing right now", so it must be reported as *unknown* rather
    than 0 — 0 would make the input guard refuse every injection for the full
    60 second window.
    """
    session_id = os.environ.get("XDG_SESSION_ID")
    if not session_id:
        return None
    completed = _run(
        ["loginctl", "show-session", session_id, "-p", "IdleHint", "-p", "IdleSinceHint"],
        timeout=3,
    )
    if completed is None or completed.returncode != 0:
        return None
    fields = {}
    for line in completed.stdout.splitlines():
        key, _, value = line.partition("=")
        fields[key.strip()] = value.strip()
    if fields.get("IdleHint") != "yes":
        return None
    try:
        since_microseconds = int(fields.get("IdleSinceHint") or 0)
    except ValueError:
        return None
    if since_microseconds <= 0:
        return None
    return max(0, int(time.time() * 1_000_000) - since_microseconds) // 1000
