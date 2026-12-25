"""录好的操作：整理鼠标事件、换算坐标、随机微调和存取。"""
import json
import random
import tempfile
import types
import unittest
from pathlib import Path

from wsgr_bot.recording import (
    LAST_WAIT_SECONDS, MAX_TIMES, TITLE_BAR, Recording, RecordingStore, Step, Tracker, parse_times, same_shape,
    to_recorded, to_screen, vary_hold, vary_place, vary_wait,
)

SIZE = (1051.0, 820.0)


def window(x=0.0, y=0.0, width=1051.0, height=820.0):
    return types.SimpleNamespace(x=x, y=y, width=width, height=height)


def tap(wait=1.0, x=500.0, y=400.0, hold=0.1):
    return Step(wait, hold, ((0.0, x, y),))


class TrackerTests(unittest.TestCase):
    def test_clicks_keep_their_pace(self):
        tracker = Tracker(100.0)
        for pressed, released in ((104.0, 104.1), (106.5, 106.6)):
            tracker.press(pressed, 10, 40)
            tracker.release(released, 11, 41)
        first, second = tracker.steps
        self.assertEqual(first.wait, 1.0)  # 第一下之前是在把鼠标移过去，不用等那么久
        self.assertAlmostEqual(second.wait, 2.4)
        self.assertAlmostEqual(second.hold, 0.1)
        self.assertEqual([step.path for step in tracker.steps], [((0.0, 10, 40),)] * 2)  # 手抖不算拖动

    def test_dragging_keeps_the_whole_path(self):
        tracker = Tracker(0.0)
        tracker.press(1.0, 300, 600)
        for index in range(1, 101):  # 每 4 毫秒一个事件，只留约 16 毫秒一个
            tracker.move(1.0 + index * 0.004, 300, 600 - index)
        tracker.release(1.5, 300, 490)
        (step,) = tracker.steps
        self.assertEqual((step.path[0], step.path[-1]), ((0.0, 300, 600), (0.5, 300, 490)))
        self.assertTrue(20 <= len(step.path) <= 30, len(step.path))
        self.assertEqual(sorted(step.path), list(step.path))

    def test_drag_that_returns_to_the_start_is_still_a_drag(self):
        tracker = Tracker(0.0)
        tracker.press(1.0, 300, 600)
        tracker.move(1.2, 300, 500)
        tracker.release(1.5, 300, 600)
        self.assertEqual(len(tracker.steps[0].path), 3)

    def test_events_without_a_press_are_ignored(self):
        tracker = Tracker(0.0)
        tracker.move(1.0, 5, 5)
        tracker.release(1.1, 5, 5)
        self.assertEqual((tracker.steps, tracker.pressing), ([], False))


class PlaceTests(unittest.TestCase):
    def test_position_follows_the_window(self):
        spot = to_recorded(917, 506, SIZE, window(417, 106))
        self.assertEqual(spot, (500, 400))
        self.assertEqual(to_screen(*spot, SIZE, window(10, 20)), (510, 420))

    def test_title_bar_does_not_grow_with_the_window(self):
        double = window(0, 0, 2102, TITLE_BAR + 2 * (820 - TITLE_BAR))
        self.assertEqual(to_screen(500, 400, SIZE, double), (1000, TITLE_BAR + 2 * (400 - TITLE_BAR)))
        self.assertEqual(to_recorded(*to_screen(500, 400, SIZE, double), SIZE, double), (500, 400))
        self.assertTrue(same_shape(SIZE, double))

    def test_other_proportions_are_not_the_same_shape(self):
        self.assertTrue(same_shape(SIZE, window(5, 5)))
        self.assertFalse(same_shape(SIZE, window(width=1400)))


class VaryTests(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(7)

    def test_wait_is_never_shorter(self):
        for wait, longest in ((0.0, 0.0), (0.2, 0.25), (4.0, 5.0), (60.0, 62.0)):
            waits = [vary_wait(wait, self.rng) for _ in range(500)]
            self.assertGreaterEqual(min(waits), wait)
            self.assertLessEqual(max(waits), longest)
            self.assertEqual(len(set(waits)) > 400, wait > 0)

    def test_place_moves_at_most_three_points_and_does_not_drift(self):
        spots = [vary_place(tap(), SIZE, self.rng).path[0] for _ in range(1000)]
        self.assertGreater(len(set(spots)), 900)
        for _, x, y in spots:
            self.assertLessEqual(max(abs(x - 500), abs(y - 400)), 3.0 + 1e-9)
        self.assertLess(abs(sum(x for _, x, _ in spots) / 1000 - 500), 0.2)

    def test_place_never_leaves_the_picture(self):
        for x, y in ((0.0, TITLE_BAR), (1051.0, 820.0), (1.0, 819.0)):
            for _ in range(200):
                _, moved_x, moved_y = vary_place(tap(x=x, y=y), SIZE, self.rng).path[0]
                self.assertTrue(0 <= moved_x <= 1051 and TITLE_BAR <= moved_y <= 820, (moved_x, moved_y))
                self.assertLessEqual(max(abs(moved_x - x), abs(moved_y - y)), 3.0 + 1e-9)

    def test_a_drag_moves_as_a_whole(self):
        step = Step(1.0, 0.5, ((0.0, 300, 600), (0.2, 310, 550), (0.5, 300, 490)))
        moved = vary_place(step, SIZE, self.rng)
        shifts = {(round(b[1] - a[1], 6), round(b[2] - a[2], 6)) for a, b in zip(step.path, moved.path)}
        self.assertEqual(len(shifts), 1)
        self.assertEqual([at for at, _, _ in moved.path], [0.0, 0.2, 0.5])

    def test_no_part_of_a_drag_leaves_the_picture(self):
        """终点在屏幕边上时再往外偏，光标到不了，会被当成你动了鼠标。"""
        for path in (((0.0, 300, 600), (0.5, 0, 600)), ((0.0, 0, 600), (0.5, 1051, 820))):
            for _ in range(200):
                moved = vary_place(Step(1.0, 0.5, path), SIZE, self.rng)
                for _, x, y in moved.path:
                    self.assertTrue(0 <= x <= 1051 and TITLE_BAR <= y <= 820, (x, y))

    def test_only_plain_clicks_are_held_differently(self):
        flick = Step(1.0, 0.1, ((0.0, 300, 600), (0.1, 300, 500)))
        for step, varied in ((Step(1.0, 0.1, ((0.0, 5, 50),)), True), (Step(1.0, 0.8, ((0.0, 5, 50),)), False), (flick, False)):
            holds = {vary_hold(step, self.rng) for _ in range(50)}
            self.assertEqual(len(holds) > 40, varied)
            self.assertTrue(varied or holds == {step.hold})


class RecordingTests(unittest.TestCase):
    def test_describe(self):
        recording = Recording("日常", (tap(2.0), tap(3.0)), 1.8, SIZE, "home")
        self.assertEqual(recording.describe(), "2 步 · 一次约 7 秒 · 从港口开始")
        recording.page = ""
        self.assertIn("不核对开始画面", recording.describe())

    def test_times(self):
        self.assertEqual([parse_times(value) for value in (3, " 12 ", str(MAX_TIMES))], [3, 12, MAX_TIMES])
        for value in ("", "0", "-1", "1.5", "三", MAX_TIMES + 1, None):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "执行次数"):
                parse_times(value)


class StoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "recordings.json"

    def test_everything_comes_back(self):
        store = RecordingStore(self.path)
        self.assertEqual((store.items, store.realistic), ([], True))
        drag = Step(0.5, 0.4, ((0.0, 300.0, 600.0), (0.4, 300.0, 500.0)))
        edge = Step(0.5, 0.1, ((0.0, 1050.996, 400.0),))  # 存成 1051 就出了窗口，点不到了
        store.items = [Recording("收邮件", (tap(), drag, edge), LAST_WAIT_SECONDS, SIZE, "home", 5)]
        store.realistic = False
        store.save()
        again = RecordingStore(self.path)
        self.assertEqual((again.items, again.realistic), (store.items, False))
        self.assertEqual([item.name for item in self.path.parent.iterdir()], ["recordings.json"])

    def test_new_names_do_not_repeat(self):
        store = RecordingStore(self.path)
        for expected in ("操作 1", "操作 2", "操作 3"):
            name = store.new_name()
            self.assertEqual(name, expected)
            store.items.append(Recording(name, (tap(),), 1.0, SIZE))
        store.items.pop(0)
        self.assertEqual(store.new_name(), "操作 1")

    def test_damaged_file_is_kept_aside(self):
        good = Recording("好的", (tap(),), 1.0, SIZE).to_dict()
        for number, text in enumerate((
            "{", "[]", "{}", "null", json.dumps({"recordings": [{**good, "steps": []}]}),
            json.dumps({"recordings": [good, {**good, "size": [0, 0]}]}),
            json.dumps({"recordings": [{**good, "last_wait": float("nan")}]}),
            json.dumps({"recordings": [{**good, "steps": [{"wait": -1, "hold": 0, "path": [[0, 1, 2]]}]}]}),
            json.dumps({"recordings": [{**good, "steps": [{"wait": 1, "hold": 0, "path": []}]}]}),
        ), 1):
            with self.subTest(text=text), self.assertLogs("wsgr_gui", "WARNING"):
                self.path.write_text(text, encoding="utf-8")
                self.assertEqual(RecordingStore(self.path).items, [])
                self.assertFalse(self.path.exists())
                kept = list(self.path.parent.glob("recordings.json.bad-*"))
                self.assertEqual([item.read_text(encoding="utf-8") for item in kept], [text])
                kept[0].unlink()


if __name__ == "__main__":
    unittest.main()
