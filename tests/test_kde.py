"""KDE Plasma fallbacks: layout parsing, lock state, idle time, clipboard.

Nothing here needs a live Plasma session: the probes are driven through
patched subprocess calls and through the modules' own dispatch, which is the
same shape the other unit tests use for xdotool.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import time
import unittest
from unittest import mock

SERVER_DIR = pathlib.Path(__file__).resolve().parent.parent / "server"
sys.path.insert(0, str(SERVER_DIR))

import cu_display  # noqa: E402
import cu_kde  # noqa: E402
import cu_sys  # noqa: E402


def completed(stdout: str = "", returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


KSCREEN_JSON = json.dumps({
    "outputs": [
        {
            "name": "DP-1",
            "connected": True,
            "enabled": True,
            "priority": 1,
            "pos": {"x": 0, "y": 0},
            "size": {"width": 1920, "height": 1080},
            "scale": 1,
            "currentModeId": 2,
            "modes": [{"id": 1, "refreshRate": 60.0}, {"id": 2, "refreshRate": 75.0}],
        },
        {
            "name": "eDP-1",
            "connected": True,
            "enabled": True,
            "priority": 2,
            "pos": {"x": 1920, "y": 54},
            "size": {"width": 2560, "height": 1600},
            "scale": 1.6,
            "currentModeId": 9,
            "modes": [{"id": 9, "refreshRate": 165.0}],
        },
        {
            "name": "HDMI-1",
            "connected": False,
            "enabled": False,
            "priority": 3,
            "pos": {"x": 0, "y": 0},
            "size": {"width": 0, "height": 0},
            "scale": 1,
            "currentModeId": 0,
            "modes": [],
        },
    ],
})


class PlasmaSessionTest(unittest.TestCase):
    """``detected`` must be the only gate that reaches the Plasma probes."""

    def setUp(self):
        self._env = dict(os.environ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)

    def test_detects_plasma_wayland(self):
        os.environ["XDG_CURRENT_DESKTOP"] = "KDE"
        os.environ["XDG_SESSION_TYPE"] = "wayland"
        self.assertTrue(cu_kde.detected())

    def test_ignores_plasma_on_x11(self):
        os.environ["XDG_CURRENT_DESKTOP"] = "KDE"
        os.environ["XDG_SESSION_TYPE"] = "x11"
        self.assertFalse(cu_kde.detected())

    def test_ignores_other_desktops(self):
        os.environ["XDG_CURRENT_DESKTOP"] = "GNOME"
        os.environ["XDG_SESSION_TYPE"] = "wayland"
        self.assertFalse(cu_kde.detected())


class DescribeLayoutTest(unittest.TestCase):
    def setUp(self):
        self._run = cu_kde._run
        self._which = cu_kde.shutil.which
        cu_kde.shutil.which = lambda name: "/usr/bin/" + name

    def tearDown(self):
        cu_kde._run = self._run
        cu_kde.shutil.which = self._which

    def test_reads_enabled_outputs_and_divides_by_scale(self):
        cu_kde._run = lambda argv, timeout=5.0: completed(KSCREEN_JSON)
        described = cu_kde.describe_layout()
        self.assertEqual([entry["connector"] for entry in described], ["DP-1", "eDP-1"])
        primary, secondary = described
        self.assertTrue(primary["primary"])
        self.assertEqual((primary["x"], primary["y"], primary["width"], primary["height"]), (0, 0, 1920, 1080))
        self.assertAlmostEqual(primary["refresh"], 75.0)
        # 2560x1600 at scale 1.6 is a 1600x1000 logical surface.
        self.assertEqual((secondary["x"], secondary["y"]), (1920, 54))
        self.assertEqual((secondary["width"], secondary["height"]), (1600, 1000))
        self.assertFalse(secondary["primary"])
        self.assertAlmostEqual(secondary["refresh"], 165.0)

    def test_disconnected_output_is_not_offered(self):
        cu_kde._run = lambda argv, timeout=5.0: completed(KSCREEN_JSON)
        self.assertNotIn("HDMI-1", [entry["connector"] for entry in cu_kde.describe_layout()])

    def test_missing_tool_is_not_an_error(self):
        cu_kde.shutil.which = lambda name: None
        self.assertEqual(cu_kde.describe_layout(), [])

    def test_broken_json_is_not_an_error(self):
        cu_kde._run = lambda argv, timeout=5.0: completed("not json")
        self.assertEqual(cu_kde.describe_layout(), [])

    def test_failed_command_is_not_an_error(self):
        cu_kde._run = lambda argv, timeout=5.0: completed("", returncode=1)
        self.assertEqual(cu_kde.describe_layout(), [])


class LayoutDispatchTest(unittest.TestCase):
    """read_layout must prefer the Plasma answer and fall back to Mutter."""

    def setUp(self):
        self._described = cu_kde.describe_layout
        self._detected = cu_kde.detected
        self._mutter = cu_display._read_layout_mutter

    def tearDown(self):
        cu_kde.describe_layout = self._described
        cu_kde.detected = self._detected
        cu_display._read_layout_mutter = self._mutter

    def test_logical_extent_spans_every_monitor(self):
        cu_kde.detected = lambda: True
        cu_kde.describe_layout = lambda: [
            {"connector": "DP-1", "vendor": "", "product": "", "x": 0, "y": 0,
             "width": 1920, "height": 1080, "scale": 1.0, "primary": True, "refresh": 75.0},
            {"connector": "eDP-1", "vendor": "", "product": "", "x": 1920, "y": 54,
             "width": 1600, "height": 1000, "scale": 1.6, "primary": False, "refresh": 165.0},
        ]
        layout = cu_display.read_layout()
        self.assertEqual((layout.x, layout.y), (0, 0))
        self.assertEqual((layout.width, layout.height), (3520, 1080))
        self.assertEqual([m.connector for m in layout.monitors], ["DP-1", "eDP-1"])
        self.assertTrue(layout.monitors[0].primary)
        self.assertAlmostEqual(layout.monitors[1].scale, 1.6)

    def test_serial_is_stable_for_the_same_geometry(self):
        cu_kde.detected = lambda: True
        described = [
            {"connector": "DP-1", "vendor": "", "product": "", "x": 0, "y": 0,
             "width": 1920, "height": 1080, "scale": 1.0, "primary": True, "refresh": 75.0},
        ]
        cu_kde.describe_layout = lambda: described
        first = cu_display.read_layout().serial
        second = cu_display.read_layout().serial
        self.assertEqual(first, second)

    def test_falls_back_to_mutter_when_plasma_says_nothing(self):
        cu_kde.detected = lambda: True
        cu_kde.describe_layout = lambda: []
        sentinel = cu_display.Layout(x=0, y=0, width=1280, height=720, monitors=[], serial=42)
        cu_display._read_layout_mutter = lambda timeout_ms=4000: sentinel
        self.assertIs(cu_display.read_layout(), sentinel)

    def test_never_asks_plasma_outside_plasma(self):
        cu_kde.detected = lambda: False

        def explode():
            raise AssertionError("kscreen-doctor must not be called on GNOME")

        cu_kde.describe_layout = explode
        sentinel = cu_display.Layout(x=0, y=0, width=1280, height=720, monitors=[], serial=7)
        cu_display._read_layout_mutter = lambda timeout_ms=4000: sentinel
        self.assertIs(cu_display.read_layout(), sentinel)


class SessionStateDispatchTest(unittest.TestCase):
    def setUp(self):
        self._detected = cu_kde.detected
        self._locked = cu_kde.screen_locked
        self._idle = cu_kde.idle_ms
        self._gnome_locked = cu_sys._screen_locked_gnome
        self._gnome_idle = cu_sys._idle_ms_gnome

    def tearDown(self):
        cu_kde.detected = self._detected
        cu_kde.screen_locked = self._locked
        cu_kde.idle_ms = self._idle
        cu_sys._screen_locked_gnome = self._gnome_locked
        cu_sys._idle_ms_gnome = self._gnome_idle

    def test_lock_state_comes_from_plasma_when_it_answers(self):
        cu_kde.detected = lambda: True
        cu_kde.screen_locked = lambda: True
        cu_sys._screen_locked_gnome = lambda: (_ for _ in ()).throw(AssertionError("mutter asked"))
        self.assertTrue(cu_sys.screen_locked())

    def test_lock_state_falls_back_when_plasma_cannot_say(self):
        cu_kde.detected = lambda: True
        cu_kde.screen_locked = lambda: None
        cu_sys._screen_locked_gnome = lambda: False
        self.assertFalse(cu_sys.screen_locked())

    def test_idle_uses_plasma_when_it_reports_a_value(self):
        cu_kde.detected = lambda: True
        cu_kde.idle_ms = lambda: 4200
        cu_sys._idle_ms_gnome = lambda: (_ for _ in ()).throw(AssertionError("mutter asked"))
        self.assertEqual(cu_sys.idle_ms(), 4200)

    def test_unknown_idle_is_not_zero(self):
        cu_kde.detected = lambda: True
        cu_kde.idle_ms = lambda: None
        cu_sys._idle_ms_gnome = lambda: None
        self.assertIsNone(cu_sys.idle_ms())


class IdleHintTest(unittest.TestCase):
    def setUp(self):
        self._run = cu_kde._run
        self._session = os.environ.get("XDG_SESSION_ID")
        os.environ["XDG_SESSION_ID"] = "2"

    def tearDown(self):
        cu_kde._run = self._run
        if self._session is None:
            os.environ.pop("XDG_SESSION_ID", None)
        else:
            os.environ["XDG_SESSION_ID"] = self._session

    def test_active_seat_is_unknown_not_zero(self):
        cu_kde._run = lambda argv, timeout=3: completed("IdleHint=no\nIdleSinceHint=0\n")
        self.assertIsNone(cu_kde.idle_ms())

    def test_idle_seat_reports_elapsed_time(self):
        now_microseconds = int(time.time() * 1_000_000)
        cu_kde._run = lambda argv, timeout=3: completed(
            "IdleHint=yes\nIdleSinceHint=%d\n" % (now_microseconds - 5_000_000),
        )
        reported = cu_kde.idle_ms()
        self.assertIsNotNone(reported)
        self.assertGreaterEqual(reported, 4900)
        self.assertLess(reported, 6000)

    def test_zero_idle_timestamp_carries_no_information(self):
        cu_kde._run = lambda argv, timeout=3: completed("IdleHint=yes\nIdleSinceHint=0\n")
        self.assertIsNone(cu_kde.idle_ms())

    def test_missing_logind_is_not_an_error(self):
        cu_kde._run = lambda argv, timeout=3: None
        self.assertIsNone(cu_kde.idle_ms())


class ClipboardSetTest(unittest.TestCase):
    """wl-copy must daemonize: both streams disconnected, no inherited pipe."""

    def setUp(self):
        self._available = cu_sys.clipboard_available
        cu_sys.clipboard_available = lambda: True

    def tearDown(self):
        cu_sys.clipboard_available = self._available

    def test_does_not_hand_wl_copy_a_pipe_it_could_hold_open(self):
        seen = {}

        def fake_run(argv, **kwargs):
            seen.update(kwargs)
            seen["argv"] = argv
            return completed()

        with mock.patch.object(cu_sys.subprocess, "run", fake_run):
            result = cu_sys.clipboard_set("hello")
        self.assertEqual(result, {"ok": True, "length": 5})
        self.assertIs(seen["stdout"], subprocess.DEVNULL)
        self.assertNotIsInstance(seen["stderr"], int, "stderr must not be a raw fd")
        self.assertIsNotNone(seen["stderr"], "stderr must be redirected somewhere")

    def test_reports_the_exit_code_when_wl_copy_fails(self):
        def failing(argv, **kwargs):
            kwargs["stderr"].write("no selection owner\n")
            return completed(returncode=1)

        with mock.patch.object(cu_sys.subprocess, "run", failing):
            with self.assertRaises(cu_sys.SysError) as caught:
                cu_sys.clipboard_set("hello")
        self.assertIn("no selection owner", str(caught.exception))


if __name__ == "__main__":
    unittest.main()