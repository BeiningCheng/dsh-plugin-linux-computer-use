"""Pure logic: window geometry, region parsing, coordinate mapping."""

from __future__ import annotations

import os
import pathlib
import sys
import unittest

SERVER_DIR = pathlib.Path(__file__).resolve().parent.parent / "server"
sys.path.insert(0, str(SERVER_DIR))

import linux_desktop_mcp as mcp  # noqa: E402


def xdotool_table(table):
    def runner(*argv, timeout=3.0):
        return table.get(tuple(argv), (1, ""))

    return runner


class WindowGeometryTest(unittest.TestCase):
    def setUp(self):
        self._real = mcp._xdotool

    def tearDown(self):
        mcp._xdotool = self._real

    def test_measures_the_visible_window(self):
        mcp._xdotool = xdotool_table({
            ("search", "--onlyvisible", "--name", "xclock"): (0, "11\n22"),
            ("getwindowgeometry", "--shell", "11"): (0, "WINDOW=11\nX=0\nY=0\nWIDTH=10\nHEIGHT=10\n"),
            ("getwindowgeometry", "--shell", "22"): (0, "WINDOW=22\nX=100\nY=200\nWIDTH=320\nHEIGHT=320\n"),
        })
        rect, source = mcp._window_geometry({"title": "xclock"})
        self.assertEqual(source, "x11")
        self.assertEqual(rect, {"x": 100, "y": 200, "width": 320, "height": 320})

    def test_ignores_helper_windows(self):
        mcp._xdotool = xdotool_table({
            ("search", "--onlyvisible", "--name", "Bitwarden"): (0, "7"),
            ("getwindowgeometry", "--shell", "7"): (0, "X=10\nY=10\nWIDTH=10\nHEIGHT=10\n"),
        })
        self.assertEqual(mcp._window_geometry({"title": "Bitwarden"}), (None, "unknown"))

    def test_hidden_window_is_not_measured(self):
        def runner(*argv, timeout=3.0):
            if argv[:2] == ("search", "--onlyvisible"):
                return (0, "")
            if argv == ("search", "--name", "Bitwarden"):
                return (0, "33")
            return (1, "")

        mcp._xdotool = runner
        self.assertEqual(mcp._window_geometry({"title": "Bitwarden"}), (None, "hidden"))

    def test_unknown_when_x11_has_nothing(self):
        mcp._xdotool = lambda *argv, timeout=3.0: (127, "")
        self.assertEqual(mcp._window_geometry({"title": "Chrome"}), (None, "unknown"))


class RegionTest(unittest.TestCase):
    def test_accepts_a_dict(self):
        self.assertEqual(
            mcp._parse_region({"x": 1, "y": 2, "width": 30, "height": 40}),
            (1, 2, 30, 40),
        )

    def test_accepts_a_sequence(self):
        self.assertEqual(mcp._parse_region([1, 2, 30, 40]), (1, 2, 30, 40))

    def test_rejects_a_short_sequence(self):
        with self.assertRaises(mcp.ToolError):
            mcp._parse_region([1, 2])

    def test_rejects_empty_size(self):
        with self.assertRaises(mcp.ToolError):
            mcp._parse_region({"x": 0, "y": 0, "width": 0, "height": 5})

    def test_none_stays_none(self):
        self.assertIsNone(mcp._parse_region(None))


class CoordinateTest(unittest.TestCase):
    def setUp(self):
        self._saved = dict(mcp.LAST_SHOT)

    def tearDown(self):
        mcp.LAST_SHOT.clear()
        mcp.LAST_SHOT.update(self._saved)

    def test_full_screen_mapping(self):
        mcp.LAST_SHOT.update({"width": 1400, "height": 450, "logical": {"width": 4480, "height": 1440},
                              "origin": (0, 0), "ratio": 3.2})
        self.assertEqual(mcp._to_logical(1400, 450, "screenshot"), (4480, 1440))

    def test_region_mapping_adds_the_origin(self):
        mcp.LAST_SHOT.update({"width": 900, "height": 500, "logical": {"width": 4480, "height": 1440},
                              "origin": (200, 200), "ratio": 1.0})
        self.assertEqual(mcp._to_logical(10, 10, "screenshot"), (210, 210))

    def test_logical_space_is_untouched(self):
        mcp.LAST_SHOT.update({"width": 900, "height": 500, "logical": {"width": 4480, "height": 1440},
                              "origin": (200, 200), "ratio": 1.0})
        self.assertEqual(mcp._to_logical(10, 10, "logical"), (10, 10))


class WatchConditionTest(unittest.TestCase):
    """screenshot_stable has to remember the previous poll, so it is pure logic."""

    def setUp(self):
        self._real = mcp._region_signature

    def tearDown(self):
        mcp._region_signature = self._real

    def _grids(self, *grids):
        queue = list(grids)

        def reader(region, cells=12):
            return queue.pop(0) if queue else grids[-1]

        mcp._region_signature = reader

    def test_needs_a_baseline_first(self):
        self._grids([10, 10, 10])
        state: dict = {}
        satisfied, detail = mcp._watch_condition({"screenshot_stable": {"frames": 1}}, state)
        self.assertFalse(satisfied)
        self.assertTrue(detail["baseline"])

    def test_counts_consecutive_identical_frames(self):
        self._grids([10, 10], [10, 10], [10, 10], [10, 10])
        state: dict = {}
        mcp._watch_condition({"screenshot_stable": {"frames": 2}}, state)   # baseline
        first, detail = mcp._watch_condition({"screenshot_stable": {"frames": 2}}, state)
        self.assertFalse(first)
        self.assertEqual(detail["stable_frames"], 1)
        second, detail = mcp._watch_condition({"screenshot_stable": {"frames": 2}}, state)
        self.assertTrue(second)
        self.assertEqual(detail["stable_frames"], 2)

    def test_a_change_resets_the_counter(self):
        self._grids([0, 0], [0, 0], [255, 255], [255, 255], [255, 255])
        state: dict = {}
        condition = {"screenshot_stable": {"frames": 1, "threshold": 0.02}}
        mcp._watch_condition(condition, state)          # baseline 0
        settled, _ = mcp._watch_condition(condition, state)
        self.assertTrue(settled)                        # 0 -> 0
        changed, detail = mcp._watch_condition(condition, state)
        self.assertFalse(changed)                       # jumped to 255
        self.assertEqual(detail["stable_frames"], 0)

    def test_stable_and_other_conditions_do_not_mix(self):
        # Without the key it must behave exactly like _check_condition. A file that
        # exists is true on a headless runner too, unlike idle_at_least.
        satisfied, detail = mcp._watch_condition({"file": {"path": __file__}}, {})
        self.assertTrue(satisfied)
        self.assertIn("bytes", detail)


class ReadCacheTest(unittest.TestCase):
    """Reads are memoised until the next input action."""

    def setUp(self):
        self._ttl = mcp.READ_CACHE_MS
        mcp._read_cache_clear()

    def tearDown(self):
        mcp.READ_CACHE_MS = self._ttl
        mcp._read_cache_clear()

    def test_second_read_comes_from_the_cache(self):
        mcp.READ_CACHE_MS = 5000
        calls = []

        def factory():
            calls.append(1)
            return {"nodes": [{"ref": "e1"}]}

        first, cached_first = mcp._read_cached("k", factory)
        second, cached_second = mcp._read_cached("k", factory)
        self.assertEqual(len(calls), 1)
        self.assertFalse(cached_first)
        self.assertTrue(cached_second)
        self.assertEqual(first, second)

    def test_a_different_key_is_not_shared(self):
        mcp.READ_CACHE_MS = 5000
        calls = []
        mcp._read_cached("a", lambda: calls.append("a") or {"v": 1})
        mcp._read_cached("b", lambda: calls.append("b") or {"v": 2})
        self.assertEqual(calls, ["a", "b"])

    def test_input_invalidates_the_cache(self):
        mcp.READ_CACHE_MS = 5000
        mcp._read_cached("k", lambda: {"v": 1})
        mcp._read_cache_clear()
        _, cached = mcp._read_cached("k", lambda: {"v": 1})
        self.assertFalse(cached)

    def test_zero_ttl_disables_the_cache(self):
        mcp.READ_CACHE_MS = 0
        calls = []
        for _ in range(2):
            _, cached = mcp._read_cached("k", lambda: calls.append(1) or {"v": 1})
            self.assertFalse(cached)
        self.assertEqual(len(calls), 2)

    def test_the_cached_payload_is_a_copy(self):
        mcp.READ_CACHE_MS = 5000
        payload, _ = mcp._read_cached("k", lambda: {"nodes": [{"ref": "e1"}]})
        payload["nodes"].append({"ref": "e2"})
        again, _ = mcp._read_cached("k", lambda: {"nodes": []})
        self.assertEqual(len(again["nodes"]), 1)



class SyncFromSourceTest(unittest.TestCase):
    def test_running_from_the_package_copies_nothing(self):
        # There is no .source breadcrumb inside the package itself: the server
        # must not try to copy files over the tree it is running from.
        self.assertEqual(mcp._sync_from_source(), [])


class FakeA11y:
    """Stands in for the singleton bus so tool_* can be exercised directly."""

    def __init__(self, apps=None, node=None, people=None):
        self._apps = apps or []
        self._node = node or {"ref": "e1"}

    def apps(self, max_age=2.0):
        return self._apps

    def describe(self, ref):
        return dict(self._node, ref=ref)

    def resolve(self, ref):
        return object()


class DisabledClickTest(unittest.TestCase):
    def test_blocked_widgets_are_named(self):
        self.assertEqual(mcp._click_blocked({"states": ["enabled"]}), "")
        self.assertEqual(mcp._click_blocked({"states": ["sensitive"]}), "")
        self.assertEqual(mcp._click_blocked({}), "")
        # Sparse toolkits publish neither flag for healthy widgets: stay quiet.
        self.assertEqual(mcp._click_blocked({"states": ["visible", "showing"]}), "")
        message = mcp._click_blocked({"states": ["disabled", "visible"]})
        self.assertIn("disabled", message)
        self.assertIn("visible", message)

    def test_rank_prefers_enabled_actionable_visible(self):
        dead = {"ref": "e1", "states": ["disabled"], "actions": ["click"], "center": [1, 1]}
        live = {"ref": "e2", "states": ["enabled"], "actions": ["click"], "center": [2, 2]}
        bare = {"ref": "e3", "states": ["enabled"]}
        ranked = sorted([dead, bare, live], key=mcp._click_rank, reverse=True)
        self.assertEqual([item["ref"] for item in ranked], ["e2", "e3", "e1"])

    def test_click_ref_reports_a_greyed_out_widget(self):
        node = {"role": "push button", "name": "Undo", "states": ["disabled", "visible"],
                "center": [10, 20], "actions": ["click"]}
        original_bus, original_guard = mcp.A11Y, mcp._guard_input
        mcp.A11Y = FakeA11y(node=node)
        mcp._guard_input = lambda *args, **kwargs: None
        try:
            reply = mcp.tool_click_ref({"ref": "e9"})
        finally:
            mcp.A11Y, mcp._guard_input = original_bus, original_guard
        self.assertFalse(reply["clicked"])
        self.assertEqual(reply["name"], "Undo")
        self.assertIn("disabled", reply["reason"])

    def test_window_list_drops_processes_that_are_gone(self):
        apps = [
            {"name": "ghost", "ref": "e1", "pid": 999999},
            {"name": "live", "ref": "e2", "pid": os.getpid()},
        ]
        original_bus, original_frame = mcp.A11Y, mcp._first_frame_obj
        mcp.A11Y = FakeA11y(apps=apps)
        mcp._first_frame_obj = lambda acc: None
        try:
            reply = mcp.tool_window_list({})
        finally:
            mcp.A11Y, mcp._first_frame_obj = original_bus, original_frame
        self.assertEqual(reply["count"], 1)
        self.assertEqual(reply["stale_filtered"], 1)
        self.assertEqual(reply["windows"][0]["app"], "live")

if __name__ == "__main__":
    unittest.main()
