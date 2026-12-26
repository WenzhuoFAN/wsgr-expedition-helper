"""重复执行录好的操作时，在两次之间让值守收远征。"""
from __future__ import annotations

import itertools
import threading
import time
import types
import unittest
from unittest import mock

import numpy as np

from wsgr_bot import background, inputs
from wsgr_bot import recorder as recorder_mod
from wsgr_bot.parse import norm
from wsgr_bot.recorder import Player
from wsgr_bot.recording import Recording

from tests import test_recorder as base
from tests.test_runner_controls import FakeBot, FakeNotifier, Schedule, base_cfg, runner_mod
from tests.test_sailing import CAMPAIGN, FIGHT, MAP, ONE_FIGHT, SCREENS, W, Sea, at, page, tap

REAL_CHANGED = background.changed
OTHER_TABS = (("演习", .32, .06), ("战役", .57, .06), ("决战", .70, .06))
TOP = page(("出征", .19, .06), ("远征", .44, .06), *OTHER_TABS)
LIST = page(("战舰少女R", .11, .02), *((box.text, box.x / W, box.y / W) for box in TOP), ("第四章", .09, .37), ("第五章", .11, .43),
            ("武装侦察", .31, .23),
            ("需耗时", .76, .23), ("02:00:00", .90, .23), ("派遣舰队", .90, .28), ("航空援护", .31, .45), ("需耗时", .76, .45),
            ("00:59:52", .90, .45), ("撤退", .90, .50))
OTHER_MAP = [box for box in MAP if "9-5" not in box.text] + page(("9-1/南大洋群岛", .82, .24))
RESULT = page(("远征完成", .5, .06), ("升级剩余经验", .3, .3), ("点击继续", .92, .73))
HOME = page(("战舰少女R", .11, .02), ("建造", .30, .72), ("出征", .88, .70), ("任务", .10, .70), ("船坞", .50, .72))
PREPARE = page(("远征准备", .13, .06), ("5队", .11, .22), ("开始远征", .88, .74))


class GuardedHands(inputs.Hands):
    """值守在另一个线程里：让出来以后，过一会儿来做一轮。"""

    def __init__(self, work):
        super().__init__()
        self.work, self.lent = work, 0

    def lend(self, wait):
        self.lent += 1

        def waiting(seconds):
            wait(seconds)
            if self.work is not None and self.wanted.is_set() and self.offered.is_set() and self.acquire(blocking=False):
                self.wanted.clear()
                self.work()
                self.finish_round()
        return super().lend(waiting)


class Picture(tuple):
    def __getitem__(self, rows):
        return self  # 只看中间那一块


class Harbour(Sea):
    """能切换标签的假游戏。"""
    picture, slow, slow_seconds = 0, 0, 4.0  # 画面的样子；第一下点了，过一会儿才换过去
    after_tab = None  # 点回标签以后变成哪张图

    def __init__(self, *args):
        super().__init__(*args)
        self.tab, self.taps, self.dead = "出征", [], 0

    @property
    def img(self):
        return Picture((self.here, self.picture))

    def tab_selected(self, box):
        return norm(box.text) == ("远征" if self.here == "list" else self.tab)

    def pressed(self):
        _, x, y = self.case.presses[-1][1][0]
        x, y = (x - base.GAME.x) / W, (y - base.GAME.y) / W
        word = next((box.text for box in (*TOP, *page(("返回", .031, .061), ("港口出征", .88, .70)))
                     if abs(box.x / W - x) < .03 and abs(box.y / W - y) < .0125), "")
        if self.here not in ("list", "home", "prepare", "settled", "map") or (self.here == "map" and not word):
            return super().pressed()
        self.taps.append((self.here, word))
        self.case.assertTrue(self.case.hands.locked(), "没有归我们操作的时候不能点")
        if self.dead:
            self.dead -= 1
        elif self.slow:
            self.slow, now = 0, self.case.now
            self.until, self.route = now + self.slow_seconds, ["map"]
        elif word == "返回":
            self.go("list" if self.here == "prepare" else "home")
        elif word in ("出征", "战役", "港口出征"):
            self.tab = "出征" if word == "港口出征" else word
            self.place = self.after_tab or self.place
            self.go("map")


class PlayerSideTests(base.PlayCase):
    def setUp(self):
        super().setUp()
        for target, name, value in ((SCREENS, "list", LIST), (SCREENS, "home", HOME), (SCREENS, "prepare", PREPARE),
                                    (SCREENS, "settled", RESULT)):
            target[name] = value
            self.addCleanup(target.pop, name)
        self.shrink, self.count = background.shrink, REAL_CHANGED
        self.enterContext(mock.patch.object(background, "shrink", lambda img: img))
        self.enterContext(mock.patch.object(background, "changed", self.changed))
        self.sea = None
        self.cells = 500

    def changed(self, before, after):
        return self.cells * (before != after)

    def collect(self):
        """值守的一轮：点到远征页，收完停在那里。"""
        self.rounds.append(sum(here == "fleet" for here, _ in self.sea.clicked))
        self.now += 40
        self.sea.go("list")

    def sail(self, times, *, work=None, wanted=True, ready=lambda sea: None, steps=ONE_FIGHT, page="sortie", prepare=lambda player: None):
        self.now, self.presses[:], self.events[:], self.rounds = 1000.0, [], [], []
        self.game = self.sea = Harbour(self, *[[*FIGHT, "advance"] for _ in range(times)])
        ready(self.sea)
        self.hands = GuardedHands(self.collect if work is None else work or None)
        if wanted:
            self.hands.wanted.set()
        with mock.patch.object(inputs, "hands", self.hands):
            result = self.play(*steps, page=page, times=times, prepare=prepare)
        return result

    def said(self, text):
        return [data["message"] for kind, data in self.events if kind == "progress" and text in data["message"]]

    STEPS = (*ONE_FIGHT, at("advance", "回港"))

    def test_collects_after_the_current_run_and_goes_on(self):
        self.assertEqual(self.sail(3, steps=self.STEPS), ("done", "共执行 3 次"))
        self.assertEqual((self.rounds, self.hands.lent), ([1], 1))  # 打完第一次才收，只收一次
        self.assertEqual(self.sea.taps, [("list", "出征")])
        self.assertEqual(self.said("先收远征"), ["第 2/3 次之前先收远征，收完自动接着执行"])
        self.assertEqual(sum(click == ("fleet", "开始出征") for click in self.sea.clicked), 3)
        self.assertFalse(self.hands.locked() or self.hands.lends or self.hands.offered.is_set())

    def test_does_not_let_go_when_nothing_is_due(self):
        self.assertEqual(self.sail(3, steps=self.STEPS, wanted=False), ("done", "共执行 3 次"))
        self.assertEqual((self.hands.lent, self.sea.taps), (0, []))
        self.assertEqual(self.sail(1, steps=self.STEPS)[0], "done")  # 只做一次：做完就结束了，值守自己会来
        self.assertEqual(self.hands.lent, 0)

    def test_tells_the_guard_whether_there_will_be_a_break(self):
        seen = []
        real = Harbour.go

        def go(sea, here=None):
            seen.append(self.hands.lends)
            return real(sea, here)
        with mock.patch.object(Harbour, "go", go):
            self.sail(2, steps=self.STEPS, wanted=False)
        self.assertEqual((seen[0], seen[-1]), (True, False))  # 最后一次之后不会再让
        with mock.patch.object(Harbour, "go", go):
            seen.clear()
            def prepare(player):
                wait = player._wait_until
                player._wait_until = lambda deadline: (seen.append(self.hands.lends), wait(deadline))
            self.sail(2, steps=(tap(1, 100, 700),), page="expedition", wanted=False, ready=lambda sea: sea.go("list"), prepare=prepare)
        self.assertGreater(len(seen), 5)
        self.assertNotIn(True, seen)
        self.sail(3, steps=self.STEPS, wanted=False, prepare=lambda player: self.enterContext(
            mock.patch.object(player, "_sail", side_effect=recorder_mod.Halted("停了"))))
        self.assertFalse(self.hands.lends)

    def test_guard_that_never_comes_is_not_waited_for_long(self):
        self.assertEqual(self.sail(4, steps=self.STEPS, work=False), ("done", "共执行 4 次"))
        self.assertEqual((self.hands.lent, self.sea.taps), (1, []))  # 没有来就不再每次都等
        self.sail(2, steps=self.STEPS, work=False)
        with mock.patch.object(inputs, "PICK_UP_SECONDS", 200.0):
            began = self.now
            self.sail(2, steps=self.STEPS, work=False)
        self.assertGreater(self.now - 1000.0, began - 1000.0 + 170.0)

    def test_presses_the_tab_again_when_nothing_happens(self):
        result = self.sail(2, steps=self.STEPS, ready=lambda sea: setattr(sea, "dead", 2))
        self.assertEqual((result[0], self.sea.taps), ("done", [("list", "出征")] * 3))

    def test_goes_out_from_the_harbour_with_the_right_button(self):
        """港口上面也可能有「出征」两个字，要点的是下面那个。"""
        busy = [*HOME, *page(("出征", .5, .3))]
        with mock.patch.dict(SCREENS, home=busy):
            self.assertEqual(self.sail(2, steps=self.STEPS, work=lambda: self.sea.go("home"))[0], "done")
        self.assertEqual(self.sea.taps, [("home", "港口出征")])

    def test_finds_the_way_back_from_other_pages(self):
        for here, taps in (("home", [("home", "港口出征")]), ("prepare", [("prepare", "返回"), ("list", "出征")]),
                           ("map", [("map", "出征")])):
            def collect():
                self.sea.go(here)
                self.sea.tab = "战役"
            with self.subTest(here=here):
                self.assertEqual(self.sail(2, steps=self.STEPS, work=collect)[0], "done")
                self.assertEqual(self.sea.taps, taps)

    def test_stops_on_a_page_it_does_not_know(self):
        def lost():
            self.sea.go("nothing")
        result, message = self.sail(2, steps=self.STEPS, work=lost)
        self.assertEqual((result, message), ("failed", "收完远征，没能回到出征页，现在停在认不出的画面。停在第 2/2 次"))
        self.assertEqual((self.sea.taps, self.hands.locked(), "sortie-stopped" in self.sea.saved), ([], False, True))
        self.assertEqual(self.hands.lent, 3)

    def test_settlement_left_open_is_finished_by_the_guard(self):
        """网络慢，值守的结算没点完：它下一轮会接着点，我们不去点，也不能因为等不到就停。"""
        for tries, expected in ((2, "done"), (3, "done"), (4, "failed")):
            def collect():
                self.collect()
                if self.hands.lent < tries:
                    self.sea.go("settled")
            with self.subTest(tries=tries):
                result, message = self.sail(3, steps=self.STEPS, work=collect)
                self.assertEqual((result, self.hands.lent), (expected, min(tries, 3)))
                self.assertEqual(self.sea.taps, [("list", "出征")] if expected == "done" else [])
        self.assertIn("现在停在远征结算画面", message)
        self.assertFalse(self.hands.wanted.is_set())

    def test_guard_that_has_stopped_is_not_asked_for_ever(self):
        """值守收到一半看到危险对话框，自己停了：没有人会来，早点告诉你。"""
        def collect():
            self.sea.go("nothing")
            self.hands.work, self.stopped = None, self.now
        self.assertEqual(self.sail(2, steps=self.STEPS, work=collect)[0], "failed")
        self.assertEqual(self.hands.lent, 2)
        self.assertLess(self.now - self.stopped, 75)

    def test_unknown_page_that_goes_away_by_itself(self):
        def collect():
            self.collect()
            self.sea.go(("nothing", 8))
            self.sea.route = ["list"]
        self.assertEqual(self.sail(2, steps=self.STEPS, work=collect)[0], "done")
        self.assertEqual(self.hands.lent, 1)

    def test_time_without_the_game_does_not_count(self):
        """收完正好断线重连，或者你把游戏最小化了：等回来再点，不能马上说回不去。"""
        for status, seconds in (("reconnecting", 100), ("window_missing", 300)):
            def collect():
                self.collect()
                until, real, window = self.now + seconds, self.sea.probe, self.window
                self.sea.probe = lambda: (status, None, "") if self.now < until else real()
                if status == "window_missing":
                    self.enterContext(mock.patch.object(
                        recorder_mod, "find_game_window", lambda bundle: None if self.now < until else window))
            with self.subTest(status=status):
                self.assertEqual(self.sail(2, steps=self.STEPS, work=collect)[0], "done")
                self.assertEqual(self.sea.taps, [("list", "出征")])

    def test_long_wait_on_an_unknown_page_leaves_time_to_go_back(self):
        """第三次收完，过了 70 秒才离开认不出的画面：这时才开始往回走，不能马上说回不去。"""
        def collect():
            self.collect()
            self.sea.go(("nothing", 70 if self.hands.lent == 3 else 1000))
            self.sea.route = ["list"]
        self.assertEqual(self.sail(2, steps=self.STEPS, work=collect)[0], "done")
        self.assertEqual((self.hands.lent, self.sea.taps), (3, [("list", "出征")]))

    def test_reconnecting_on_an_unknown_page(self):
        def collect():
            self.collect()
            began, real = self.now, self.sea.probe
            self.sea.go("nothing")

            def probe():
                if 5 < self.now - began < 65:
                    return "reconnecting", None, ""
                if self.now - began > 68 and self.sea.here == "nothing":
                    self.sea.go("list")
                return real()
            self.sea.probe = probe
        self.assertEqual(self.sail(2, steps=self.STEPS, work=collect)[0], "done")
        self.assertEqual((self.hands.lent, self.sea.taps), (1, [("list", "出征")]))

    def test_window_that_goes_away_before_the_click(self):
        """刚看完画面、还没点，你把游戏最小化了：等它回来再点。"""
        def collect():
            self.collect()
            until, window = self.now + 90, self.window
            self.enterContext(mock.patch.object(
                recorder_mod, "find_game_window", lambda bundle: None if self.now < until else window))
        self.assertEqual(self.sail(2, steps=self.STEPS, work=collect)[0], "done")
        self.assertEqual(self.sea.taps, [("list", "出征")])

    def test_time_on_pages_it_can_leave_adds_up(self):
        """一会儿认得出、一会儿认不出，点了又没有用：不能永远试下去。"""
        def collect():
            self.collect()
            real = self.sea.probe

            def probe():
                self.sea.here = "nothing" if self.now % 10 < 5 else "list"
                return real()
            self.sea.probe, self.sea.dead, self.collected = probe, 10 ** 6, self.now
        self.assertEqual(self.sail(2, steps=self.STEPS, work=collect)[0], "failed")
        self.assertLess(self.now - self.collected, 200)

    def test_map_that_loads_slowly(self):
        def collect():
            self.collect()
            self.sea.after_tab, now, real = [box for box in MAP if "9-5" not in box.text], self.now, self.sea.probe

            def probe():
                if self.sea.here == "map" and self.now > now + 40:
                    self.sea.place = MAP
                return real()
            self.sea.probe = probe
        self.assertEqual(self.sail(2, steps=self.STEPS, work=collect)[0], "done")

    def test_network_retry_after_collecting(self):
        """收完提示网络不通：点「重试」花的时间也不算。"""
        def collect():
            self.collect()
            self.sea.here, self.sea.route = "retry", ["retry"] * 17 + ["list"]
        self.assertEqual(self.sail(2, steps=self.STEPS, work=collect)[0], "done")
        self.assertEqual(self.sea.taps, [("list", "出征")])

    def test_other_start_pages_neither_lend_nor_lose_time(self):
        for start, here in (("expedition", "list"), ("prepare", "prepare"), ("", "list")):
            took = []
            for wanted in (False, True):
                with self.subTest(start=start, wanted=wanted):
                    result = self.sail(3, steps=(tap(1, 900, 700),), page=start, wanted=wanted, ready=lambda sea: sea.go(here))
                    self.assertEqual((result[0], self.hands.lent), ("done", 0))
                    took.append((round(self.now, 3), self.sea.looks))
            self.assertEqual(took[0], took[1])

    def test_your_click_while_the_guard_collects_stops_the_run(self):
        def prepare(player):
            self.player = player
            player.clicks.switching = lambda now: False
            player.clicks.on_game = lambda x, y: True

        def collect():
            self.collect()
            self.player._clicked(0, self.now, 1, 1)
        result, message = self.sail(2, steps=self.STEPS, work=collect, prepare=prepare)
        self.assertEqual((result, "你在游戏里点了鼠标" in message), ("failed", True))

    def test_never_sails_to_another_map(self):
        result, message = self.sail(3, steps=self.STEPS, ready=lambda sea: setattr(sea, "after_tab", OTHER_MAP))
        self.assertEqual((result, message), ("failed", "收完远征回来，地图停在 9-1，不是 9-5。选回 9-5 再执行。停在第 2/3 次"))
        self.assertEqual(sum(click == ("fleet", "开始出征") for click in self.sea.clicked), 1)

    def test_map_number_is_enough_when_the_page_never_stands_still(self):
        moving = itertools.count()
        with mock.patch.object(Harbour, "img", property(lambda sea: Picture((next(moving),)))):
            self.assertEqual(self.sail(2, steps=self.STEPS)[0], "done")
        self.assertEqual(self.hands.lent, 1)

    def test_unreadable_map_number_is_not_guessed(self):
        unread = [box for box in MAP if "9-5" not in box.text]
        result, message = self.sail(2, steps=self.STEPS, ready=lambda sea: setattr(sea, "after_tab", unread))
        self.assertEqual((result, message), (
            "failed", "收完远征回来，画面和原来的不一样，没有接着点。选回原来的关卡再执行。停在第 2/2 次"))

    def test_waits_for_the_slow_page_without_pressing_again(self):
        result = self.sail(2, steps=self.STEPS, ready=lambda sea: setattr(sea, "slow", 1))
        self.assertEqual((result[0], self.sea.taps), ("done", [("list", "出征")]))

    def test_other_map_shown_for_a_moment_is_not_final(self):
        def collect():
            self.collect()
            self.sea.after_tab = OTHER_MAP
            now = self.now
            real = self.sea.probe

            def probe():
                if self.sea.here == "map" and self.now > now + 6:
                    self.sea.place = MAP
                return real()
            self.sea.probe = probe
        self.assertEqual(self.sail(2, steps=self.STEPS, work=collect)[0], "done")

    def test_other_difficulty_is_another_place(self):
        """难度换了，画面几乎没变，看字。"""
        steps = (at("sortie", "", x=772, y=447), *self.STEPS[1:])
        hard = [box for box in CAMPAIGN if box.text != "普通难度"] + page(("困难难度", .79, .21))
        hint = [box for box in CAMPAIGN if "当日连续" not in box.text] + page(("换了一句提示，每次都不一样", .31, .75))
        for after, expected in ((hard, "failed"), (hint, "done")):
            with self.subTest(expected=expected):
                result = self.sail(2, steps=steps, ready=lambda sea: (
                    setattr(sea, "place", CAMPAIGN), setattr(sea, "tab", "战役"), setattr(sea, "after_tab", after)))
                self.assertEqual(result[0], expected)

    def test_page_that_moves_by_itself_is_allowed_to(self):
        steps = (at("sortie", "", x=772, y=447), *self.STEPS[1:])

        def collect():
            self.collect()
            self.sea.picture += 1
        for cells, expected in ((60, "done"), (61, "failed")):
            self.cells = cells

            def prepare(player):
                player._watch_idle = lambda: setattr(player, "_idle", 10)
            with self.subTest(cells=cells):
                result = self.sail(2, steps=steps, work=collect, prepare=prepare, ready=lambda sea: (
                    setattr(sea, "place", CAMPAIGN), setattr(sea, "tab", "战役")))
                self.assertEqual(result[0], expected)

    def test_compares_the_middle_of_a_real_picture(self):
        """最上面的舰船数量、最下面的提示每次都不一样，只看中间；很短的字常认错，也不看。"""
        def look(img, *texts):
            player.ctl = types.SimpleNamespace(img=img, width=W, boxes=page(*texts))
            return player._middle()
        player = Player(Recording("战役", (tap(1, 5, 5),), 1.0, (1051.0, 820.0)), self.game, realistic=False, on_event=None)
        img = np.zeros((int(.78 * W), int(W), 3), np.uint8)
        other, moved = img.copy(), img.copy()
        other[:int(.09 * W)] = other[int(.72 * W):] = 255
        moved[int(.2 * W):int(.6 * W), int(.3 * W):int(.7 * W)] = 255
        with mock.patch.object(background, "shrink", self.shrink), mock.patch.object(background, "changed", self.count):
            before = look(img, ("9/500", .93, .06), ("普通难度", .79, .21), ("一句提示", .3, .75), ("s", .5, .5))
            self.assertEqual(before[1], {"普通难度"})
            self.assertTrue(player._same(before, look(other, ("普通难度", .79, .21), ("另一句提示", .3, .75))))
            self.assertFalse(player._same(before, look(moved, ("普通难度", .79, .21))))

    def test_campaign_page_has_to_look_the_same(self):
        """战役没有「9-5」这样的编号，看画面是不是和走之前一样。"""
        steps = (at("sortie", "", x=772, y=447), *self.STEPS[1:])

        def ready(sea):
            sea.place, sea.tab = CAMPAIGN, "战役"

        def collect():
            self.collect()
            self.sea.picture += self.differs
        for differs, cells, expected in ((0, 500, "done"), (1, 40, "done"), (1, 41, "failed"), (1, 500, "failed")):
            self.differs, self.cells = differs, cells
            with self.subTest(differs=differs, cells=cells):
                result, message = self.sail(2, steps=steps, work=collect, ready=ready)
                self.assertEqual((result, self.sea.taps), (expected, [("list", "战役")]))
        self.assertIn("画面和原来的不一样", message)

    def test_remembers_the_page_only_when_it_stands_still(self):
        """刚回到出征页时画面还在动，那时记下来的，回来以后对不上。"""
        steps = (at("sortie", "", x=772, y=447), *self.STEPS[1:])
        moving = []

        class Moving(Harbour):
            @property
            def img(sea):
                moving.append(sea.here)
                return Picture((min(len(moving), 4),))
        with mock.patch(f"{__name__}.Harbour", Moving):
            result = self.sail(2, steps=steps, ready=lambda sea: (setattr(sea, "place", CAMPAIGN), setattr(sea, "tab", "战役")))
        self.assertEqual((result[0], self.hands.lent), ("done", 1))

    def test_together_with_the_real_guard(self):
        """真的值守在另一个线程里跑：执行到一半，它想收远征，做完这一次就轮到它。"""
        case = self

        class Bot(FakeBot):
            def run_once(self):
                case.assertTrue(case.hands.locked())
                case.collect()
                return 3600

        class Quick:
            """真的停一下，只是很短。"""
            def __init__(self):
                self.event = threading.Event()
                self.set, self.clear, self.is_set = self.event.set, self.event.clear, self.event.is_set

            def wait(self, seconds):
                return self.event.wait(min(seconds, 0.002))

        def start(sea):
            self.enterContext(mock.patch.object(inputs, "PICK_UP_SECONDS", 1000.0))
            self.enterContext(mock.patch.object(runner_mod, "ExpeditionBot", Bot))
            self.runner = runner_mod.Runner(base_cfg(), Schedule(None), notifier=FakeNotifier())
            self.runner._stop = Quick()
            self.addCleanup(self.runner.join, 5)
            self.addCleanup(self.runner.stop)

        def prepare(player):
            wait = player._wait_until

            def slower(deadline):
                if self.runner._thread is None:
                    self.runner.start()
                    self.assertTrue(self.hands.wanted.wait(5))
                if self.hands.offered.is_set():
                    time.sleep(0.001)
                wait(deadline)
            player._wait_until = slower
        with mock.patch(f"{__name__}.GuardedHands", lambda work: inputs.Hands()):
            self.assertEqual(self.sail(3, steps=self.STEPS, wanted=False, ready=start, prepare=prepare), ("done", "共执行 3 次"))
        self.assertEqual((self.rounds, self.sea.taps), ([1], [("list", "出征")]))

    def test_waits_for_another_time_when_the_tab_cannot_be_read(self):
        """不知道该回哪个标签，就先不让：值守还等着，下一次再说。"""
        def ready(sea):
            sea.tab_selected = lambda box: False
        self.assertEqual(self.sail(3, steps=self.STEPS, ready=ready), ("done", "共执行 3 次"))
        self.assertEqual((self.hands.lent, self.hands.wanted.is_set()), (0, True))

    def test_page_that_has_just_changed_is_not_left(self):
        """核对过开始的画面，再看时已经在别的页：回来不知道回哪里，先不让。"""
        def prepare(player):
            check = player._check_start

            def checked(looks):
                check(looks)
                if self.hands.wanted.is_set() and self.sea.looks > 20:
                    self.sea.go("list")
            player._check_start = checked
        self.sail(2, steps=self.STEPS, prepare=prepare)
        self.assertEqual(self.hands.lent, 0)

    def test_two_tabs_that_both_look_chosen(self):
        def ready(sea):
            sea.tab_selected = lambda box: norm(box.text) in ("出征", "战役")
        self.sail(2, steps=self.STEPS, ready=ready)
        self.assertEqual(self.hands.lent, 0)

    def test_recording_that_starts_in_the_harbour(self):
        steps = (tap(1, 100, 700),)

        def ready(sea):
            sea.go("home")
        moving = itertools.count()  # 港口的背景一直在动
        for where, taps in (("list", [("list", "返回")]), ("map", [("map", "返回")]), ("home", [])):
            with self.subTest(where=where), mock.patch.object(Harbour, "img", property(lambda sea: Picture((next(moving),)))):
                result = self.sail(2, steps=steps, page="home", ready=ready, work=lambda: self.sea.go(where))
                self.assertEqual((result[0], self.sea.taps), ("done", [("home", ""), *taps, ("home", "")]))

    def test_stopping_while_the_guard_collects(self):
        """值守还在做它的那一轮，不能替它把手松开。"""
        def prepare(player):
            self.player = player

        def collect():
            self.player.stop()
            raise recorder_mod.Interrupted("已停止")
        result, message = self.sail(3, steps=self.STEPS, work=collect, prepare=prepare)
        self.assertEqual((result, message), ("stopped", "已停止。停在第 2/3 次"))
        self.assertTrue(self.hands.locked())
        self.hands.finish_round()


class HandsTests(unittest.TestCase):
    def test_lend_waits_for_the_whole_round(self):
        hands, order = inputs.Hands(), []
        hands.acquire()

        def guard():
            hands.offered.wait(5)
            with_lock = hands.acquire(timeout=5)
            order.append(("值守", with_lock))
            time.sleep(0.05)
            order.append("做完")
            hands.finish_round()
        thread = threading.Thread(target=guard)
        thread.start()
        self.assertTrue(hands.lend(lambda seconds: time.sleep(0.005)))
        order.append("回来")
        thread.join()
        self.assertEqual(order, [("值守", True), "做完", "回来"])
        self.assertFalse(hands.locked() or hands.offered.is_set())

    def test_lend_can_be_interrupted(self):
        hands = inputs.Hands()
        hands.acquire()
        with self.assertRaises(KeyError):
            hands.lend(mock.Mock(side_effect=KeyError))
        self.assertFalse(hands.locked() or hands.offered.is_set())
        hands.acquire()
        naps = []

        def nap(seconds):
            naps.append(seconds)
            if len(naps) == 5:
                hands.acquire(blocking=False)
            if len(naps) == 500:  # 收了 100 秒
                hands.finish_round()
        self.assertTrue(hands.lend(nap))
        self.assertEqual(len(naps), 500)
        hands.acquire()
        naps = []
        self.assertFalse(hands.lend(naps.append))
        self.assertAlmostEqual(sum(naps), inputs.PICK_UP_SECONDS, delta=0.5)


if __name__ == "__main__":
    unittest.main()
