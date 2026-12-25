"""ExpeditionBot 收取 / 继续远征 / 章节滚动的离线流程测试。

全部使用替身 Controller（不截图、不移动真实鼠标、不依赖 macOS 框架）。
如果当前 Python 环境缺少 cv2 / numpy / Quartz / Vision / AppKit，
只在导入 wsgr_bot.bot 的瞬间临时注入空模块，导入后立刻还原 sys.modules，
保证不影响同一进程里的其他测试。
"""
import importlib
import sys
import tempfile
import time
import types
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

from wsgr_bot.parse import (
    classify,
    find_result_continue,
    is_danger,
    parse_rows,
)
from wsgr_bot.stats import StatsStore

_OPTIONAL_DEPS = ("cv2", "numpy", "Quartz", "Vision", "AppKit")


def _load_bot_module():
    snapshot = dict(sys.modules)
    pkg = sys.modules.get("wsgr_bot")
    pkg_attrs = (
        {name: value for name, value in vars(pkg).items()
         if isinstance(value, types.ModuleType)}
        if pkg is not None else {}
    )

    def restore():
        # 清掉首次失败导入可能留下的半成品模块，恢复调用前的 sys.modules
        for name in list(sys.modules):
            if name not in snapshot:
                del sys.modules[name]
        sys.modules.update(snapshot)
        current = sys.modules.get("wsgr_bot")
        if current is not None:
            for name, value in list(vars(current).items()):
                if isinstance(value, types.ModuleType) and name not in pkg_attrs:
                    delattr(current, name)
            for name, value in pkg_attrs.items():
                setattr(current, name, value)

    try:
        return importlib.import_module("wsgr_bot.bot")
    except ModuleNotFoundError:
        restore()
        try:
            for name in _OPTIONAL_DEPS:
                if name not in sys.modules:
                    sys.modules[name] = types.ModuleType(name)
            return importlib.import_module("wsgr_bot.bot")
        finally:
            # 清掉临时桩模块以及本次导入新产生的模块，恢复调用前的 sys.modules
            restore()


_MISSING_OPTIONAL_AT_LOAD = tuple(
    name for name in _OPTIONAL_DEPS if name not in sys.modules)
bot_mod = _load_bot_module()
BotError = bot_mod.BotError
SafetyStop = bot_mod.SafetyStop
TransientBlock = bot_mod.TransientBlock
Controller = bot_mod.Controller
ExpeditionBot = bot_mod.ExpeditionBot
TextBox = bot_mod.TextBox


@dataclass
class B:
    text: str
    x: float
    y: float
    conf: float = 1.0
    w: float = 50
    h: float = 20


W = 2102  # 实测窗口截图宽度


TOP = [B("远征", 932, 122), B("出征", 394, 119), B("战役", 1204, 121)]

# 实测：第二章完成页（护航任务：已完成 + 00:00:00 + 收获奖励；选中第二章左凸 x=165）
EXP_DONE = TOP + [
    B("第一章", 202, 773), B("第二章", 165, 910), B("第三章", 202, 1052),
    B("护航任务", 645, 476), B("奖励", 626, 598), B("¥150", 726, 600),
    B("3 175", 857, 601), B("已完成", 1601, 488), B("00:00:00", 1896, 496),
    B("收获奖励", 1902, 582),
    B("远航训练", 651, 710), B("需耗时", 1601, 724), B("00:45:00", 1893, 730),
    B("派遣舰队", 1899, 817),
]

# 实测：第二章派遣后正计时中（护航任务漏识「远征中」，只剩 01:59:59）
EXP_RUNNING = TOP + [
    B("第一章", 202, 773), B("第二章", 165, 910), B("第三章", 202, 1052),
    B("护航任务", 651, 476), B("01:59:59", 1894, 496),
    B("远航训练", 651, 710), B("需耗时", 1601, 724), B("00:45:00", 1893, 730),
    B("派遣舰队", 1899, 817),
]

# 第二章完成页但按钮仍是 idle（点击确认后仍未进入正计时）
EXP_IDLE = TOP + [
    B("第一章", 202, 773), B("第二章", 165, 910), B("第三章", 202, 1052),
    B("护航任务", 651, 476), B("需耗时", 1601, 488), B("00:45:00", 1893, 496),
    B("派遣舰队", 1899, 582),
    B("远航训练", 651, 710), B("需耗时", 1601, 724), B("00:45:00", 1893, 730),
    B("派遣舰队", 1899, 817),
]

# 点击确认后仍是 00:00:00 + 已完成（无收获按钮，状态 unknown）
EXP_ZERO_DONE = TOP + [
    B("第一章", 202, 773), B("第二章", 165, 910), B("第三章", 202, 1052),
    B("护航任务", 645, 476), B("已完成", 1601, 488), B("00:00:00", 1896, 496),
    B("远航训练", 651, 710), B("需耗时", 1601, 724), B("00:45:00", 1893, 730),
    B("派遣舰队", 1899, 817),
]

# 实测：远征完成结算页
RESULT = [
    B("远征完成", 1053, 150), B("第八舰队", 428, 379), B("获得资源：", 1150, 450),
    B("远征大成功！", 1599, 771), B("点击继续.", 1945, 1360),
]

# 实测：继续远征弹窗（背景仍是结算页）
CONTINUE_DIALOG = RESULT + [
    B("继续远征》>", 750, 599), B("是否使用该编队继续远征", 1056, 802),
    B("确认", 810, 1011), B("取消", 1298, 1009),
]

# 第四章「突破封锁线」（第 7 舰队）完成页：第四章选中（x=165）
CH4_DONE = TOP + [
    B("第一章", 229, 484), B("第二章", 212, 631), B("第三章", 202, 773),
    B("第四章", 165, 910),
    B("突破封锁线", 660, 476), B("已完成", 1601, 488), B("00:00:00", 1896, 496),
    B("收获奖励", 1902, 582),
]

# 从第二章滚动章节后：第四章进入可见列表但尚未选中
CH4_VISIBLE_LIST = TOP + [
    B("第一章", 229, 484), B("第二章", 212, 631), B("第三章", 165, 910),
    B("第四章", 202, 1052), B("第五章", 202, 1186),
    B("00:45:00", 1893, 730),
]

# 切回第四章后「突破封锁线」正计时中
CH4_RUNNING = TOP + [
    B("第一章", 229, 484), B("第二章", 212, 631), B("第三章", 202, 773),
    B("第四章", 165, 910),
    B("突破封锁线", 660, 476), B("远征中…", 1619, 490),
    B("01:59:59", 1894, 496),
]

# 切回第四章后「突破封锁线」仍是 idle（点击确认后仍未进入正计时）
CH4_IDLE = TOP + [
    B("第一章", 229, 484), B("第二章", 212, 631), B("第三章", 202, 773),
    B("第四章", 165, 910),
    B("突破封锁线", 660, 476), B("需耗时", 1601, 488), B("00:45:00", 1893, 496),
    B("派遣舰队", 1899, 582),
]

# 第四章结算页与继续远征弹窗（第 7 舰队）
RESULT_CH4 = [
    B("远征完成", 1053, 150), B("第七舰队", 428, 379), B("获得资源：", 1150, 450),
    B("远征大成功！", 1599, 771), B("点击继续.", 1945, 1360),
]
CONTINUE_DIALOG_CH4 = RESULT_CH4 + [
    B("继续远征》>", 750, 599), B("是否使用该编队继续远征", 1056, 802),
    B("确认", 810, 1011), B("取消", 1298, 1009),
]

# 实测顶号画面：
# 第二章完成列表背景上叠加「您的账号已经在别的设备上登录」与「确定」。
DISCONNECTED = EXP_DONE + [
    B("您的账号已经在别的设备上登录", 1052, 700),
    B("确定", 1052, 860),
]
DISCONNECTED_NETWORK = EXP_DONE + [
    B("网络异常，连接已断开", 1052, 700),
    B("重新登录", 1052, 860),
]
RECONNECTING = EXP_DONE + [B("正在重新连接服务器...", 1052, 700)]


def without(boxes, text):
    return [b for b in boxes if b.text != text]


def replace(boxes, text, new_text):
    return [B(new_text, b.x, b.y, b.conf, b.w, b.h) if b.text == text else b
            for b in boxes]


_UNSET = object()


class _FakeCrop:
    def __init__(self, h, w, coords):
        self.shape = (h, w, 3)
        self.size = h * w
        self.coords = coords


class _FakeImage:
    """最小假图：支持 .shape 与切片，用来验证裁剪坐标而不依赖 numpy/cv2。"""

    def __init__(self, h, w):
        self.shape = (h, w, 3)
        self.size = h * w
        self.slices = []

    def __getitem__(self, key):
        self.slices.append(key)
        if not (isinstance(key, tuple) and len(key) >= 2):
            raise AssertionError(f"意外的图像索引：{key!r}")
        ys, xs = key[0], key[1]
        y0 = ys.start or 0
        y1 = self.shape[0] if ys.stop is None else ys.stop
        x0 = xs.start or 0
        x1 = self.shape[1] if xs.stop is None else xs.stop
        return _FakeCrop(y1 - y0, x1 - x0, (y0, y1, x0, x1))


class FakeController:
    """替身 Controller：按脚本返回截图识别的结果，并记录所有点击/保存动作。"""

    def __init__(self, width=W, shots_dir=None):
        self.width = float(width)
        self.dry_run = False
        self.shots_dir = Path(shots_dir) if shots_dir else None
        self.boxes = []
        self.screen = None
        self.img = None
        self._script = []
        self._last = []
        self.clicks = []
        self.saved = []
        self.looked = 0
        self.continue_calls = 0
        self.continue_override = _UNSET
        self.recheck_calls = []
        self.before_tap = None
        self.sequence_active = False
        self.followed = 0
        self.touched = False  # 用户碰过鼠标键盘
        self.active = False  # 用户此刻正在动
        self.enlarged = None  # 放大一行之后认到的整张结果；None 表示和整图认到的一样
        self.rereads = []

    background, game_use = False, None
    doing, idle_seconds, retry_background = Controller.doing, Controller.idle_seconds, Controller.retry_background
    unexpected = Controller.unexpected
    check_page = Controller.check_page

    def user_touched(self):
        return self.touched

    def user_active(self):
        return self.active

    def follow_user(self):
        self.followed += 1

    def reread_row(self, name_box):
        self.rereads.append(name_box.text)
        return self.boxes if self.enlarged is None else self.enlarged

    def set_screen(self, boxes):
        self._last = list(boxes)
        self.boxes = list(boxes)
        self.screen = classify(self.boxes, self.width)
        return self.screen

    def script(self, *screens):
        self._script = [list(s) for s in screens]

    def look(self, tag=None):
        self.looked += 1
        if self._script:
            self._last = self._script.pop(0)
        self.boxes = list(self._last)
        self.screen = classify(self.boxes, self.width)
        if tag:
            self.save(tag)
        return self.screen

    def save(self, tag):
        self.saved.append(tag)
        if self.shots_dir is not None:
            self.shots_dir.mkdir(parents=True, exist_ok=True)
            (self.shots_dir / f"{tag}.png").write_bytes(b"")

    def tap_box(self, box, why, settle=1.5, *, recheck=True, expected_page=None,
                recheck_fn=None):
        if is_danger(box.text):
            raise AssertionError(f"测试中试图点击危险按钮：{box.text}")
        if self.before_tap is not None:
            self.before_tap(why)
        if self.screen is not None and self.screen.page == "danger":
            raise self.unexpected(bot_mod.DANGER_TEXT)
        changed = bot_mod.PageChanged if self.sequence_active else BotError
        if (expected_page is not None and self.screen is not None
                and self.screen.page != expected_page):
            raise self.unexpected("画面变了", changed)
        if recheck_fn is not None:
            self.recheck_calls.append(recheck_fn)
            fresh = recheck_fn()
            if fresh is None:
                raise self.unexpected("画面变了", changed)
            if is_danger(fresh.text):
                raise SafetyStop(f"复核后拒绝点击危险按钮「{fresh.text}」。")
            box = fresh
        self.clicks.append({
            "text": box.text,
            "why": why,
            "recheck": recheck,
            "recheck_fn": recheck_fn,
            "expected_page": expected_page,
            "box": box,
        })

    def tap_word(self, word, why, *, exact=True, region=None, settle=1.5):
        return Controller.tap_word(self, word, why, exact=exact, region=region,
                                   settle=settle)

    def find_result_continue_box(self):
        self.continue_calls += 1
        if self.continue_override is not _UNSET:
            return self.continue_override
        return find_result_continue(self.boxes, self.width)


class FlowTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cfg = {
            "bundle_id": "com.example.test",
            "expeditions": [
                {"chapter": "第二章", "name": "护航任务", "fleet": 8},
                {"chapter": "第四章", "name": "突破封锁线", "fleet": 7},
                {"chapter": "第八章", "name": "特遣舰队巡航", "fleet": 5},
            ],
            "ui": {"done_words": ["收获奖励", "收获", "领取"]},
            "_base_dir": self._tmp.name,
            "require_user_idle_seconds": 0,
        }
        self.bot = ExpeditionBot(self.cfg)
        self.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
        self.bot.ctl = self.ctl
        self.exp_all = {e.name: e for e in self.bot.exps}
        self.exp = self.exp_all["护航任务"]
        patcher = mock.patch.object(bot_mod.time, "sleep", return_value=None)  # 测试里不真的等
        patcher.start()
        self.addCleanup(patcher.stop)

    def done_row(self, boxes, name="护航任务"):
        row = parse_rows(boxes, [name], W, self.bot.done_words)[name]
        return row

    def click_texts(self):
        return [c["text"] for c in self.ctl.clicks]


class CollectFlowTests(FlowTestBase):
    def test_collect_full_flow(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        self.assertEqual(row.state, "done")
        self.assertEqual(row.button.text, "收获奖励")
        self.ctl.script(RESULT, CONTINUE_DIALOG, EXP_RUNNING)

        result = self.bot.collect(self.exp, row)

        self.assertIsNone(result)
        self.assertEqual(self.click_texts(), ["收获奖励", "点击继续.", "确认"])
        harvest, cont, confirm = self.ctl.clicks
        self.assertEqual(harvest["expected_page"], "expedition")
        self.assertEqual(cont["why"], "结算画面·点击继续")
        self.assertEqual(cont["expected_page"], "result")
        self.assertEqual(confirm["expected_page"], "continue_dialog")
        self.assertEqual(confirm["box"].x, 810)
        for click in self.ctl.clicks:
            self.assertTrue(click["recheck"])
            self.assertTrue(callable(click["recheck_fn"]))
        self.assertEqual(len(self.ctl.recheck_calls), 3)
        self.assertEqual(self.ctl.continue_calls, 2)
        # 确认后回到远征页，护航任务进入正计时 running
        self.assertEqual(self.ctl.screen.page, "expedition")
        after = self.done_row(self.ctl.boxes)
        self.assertEqual(after.state, "running")
        self.assertEqual(after.remaining, 7199)
        self.assertIsNone(after.button)

    def test_sequence_flag_covers_everything_after_the_harvest_click(self):
        """收获奖励之后的点击不受停止和时段结束影响，收取结束后立刻恢复正常判断。"""
        self.ctl.set_screen(EXP_DONE)
        self.ctl.sequence_active = False
        seen = []
        self.ctl.before_tap = lambda why: seen.append(self.ctl.sequence_active)
        self.ctl.script(RESULT, CONTINUE_DIALOG, EXP_RUNNING)
        self.bot.collect(self.exp, self.done_row(EXP_DONE))
        self.assertEqual(seen, [False, True, True])
        self.assertFalse(self.ctl.sequence_active)

    def test_sequence_flag_is_cleared_after_a_safety_stop(self):
        self.ctl.set_screen(EXP_DONE)
        self.ctl.sequence_active = False
        self.ctl.script(RESULT, [B("确定要返航吗", 1052, 700), B("确认", 810, 1011)])
        with self.assertRaises(SafetyStop):
            self.bot.collect(self.exp, self.done_row(EXP_DONE))
        self.assertFalse(self.ctl.sequence_active)

    def test_sequence_flag_is_not_set_in_dry_run(self):
        self.ctl.set_screen(EXP_DONE)
        self.ctl.sequence_active, self.ctl.dry_run = False, True
        self.bot.collect(self.exp, self.done_row(EXP_DONE))
        self.assertEqual(self.click_texts(), ["收获奖励"])
        self.assertFalse(self.ctl.sequence_active)

    def test_collect_waits_briefly_when_loading_on_expedition_page(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        loading = EXP_DONE + [B("loading", 1051, 980)]
        self.ctl.script(loading, loading, RESULT, CONTINUE_DIALOG, EXP_RUNNING)

        with mock.patch.object(bot_mod.time, "sleep", return_value=None) as sleeper:
            result = self.bot.collect(self.exp, row)

        self.assertIsNone(result)
        self.assertEqual(self.click_texts(), ["收获奖励", "点击继续.", "确认"])
        self.assertEqual(self.click_texts().count("收获奖励"), 1)
        self.assertEqual(self.ctl.looked, 5)  # 2 帧 loading 等待 + 结算/弹窗/续派核验
        self.assertEqual(sleeper.call_count, 2)
        self.assertEqual(self.ctl.screen.page, "expedition")
        after = self.done_row(self.ctl.boxes)
        self.assertEqual(after.state, "running")
        self.assertEqual(after.remaining, 7199)

    def test_collect_stuck_on_expedition_done_page_is_left_to_the_next_round(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        self.ctl.script(*[EXP_DONE] * 6)

        with mock.patch.object(bot_mod.time, "sleep", return_value=None) as sleeper:
            with self.assertRaisesRegex(BotError, "一直没有打开结算画面"):
                self.bot.collect(self.exp, row)

        self.assertEqual(self.click_texts(), ["收获奖励"])
        self.assertEqual(self.click_texts().count("收获奖励"), 1)
        self.assertEqual(self.ctl.looked, 6)
        self.assertEqual(sleeper.call_count, 5)
        self.assertIn("collect-no-result", self.ctl.saved)

    def test_collect_missing_continue_raises_and_saves(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        self.ctl.script(without(RESULT, "点击继续."))

        with self.assertRaises(SafetyStop) as ctx:
            self.bot.collect(self.exp, row)

        self.assertIn("点击继续", str(ctx.exception))
        self.assertEqual(self.click_texts(), ["收获奖励"])
        self.assertEqual(self.ctl.continue_calls, 5)  # 每隔几秒重新看一次，一直没有才停
        self.assertIn("result-no-continue", self.ctl.saved)

    def test_collect_continue_box_override_still_allows_proceeding(self):
        # 即使替身显式提供按钮，也必须经过 find_result_continue_box 并点击它
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        self.ctl.script(without(RESULT, "点击继续."), CONTINUE_DIALOG, EXP_RUNNING)
        self.ctl.continue_override = B("点击继续", 1945, 1360)

        self.bot.collect(self.exp, row)

        self.assertEqual(self.ctl.continue_calls, 2)
        self.assertEqual(self.click_texts(), ["收获奖励", "点击继续", "确认"])

    def test_collect_dialog_fleet_mismatch_waits_for_the_user_without_clicking(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        no_fleet_result = without(RESULT, "第八舰队")
        bad_dialog = replace(CONTINUE_DIALOG, "第八舰队", "第七舰队")
        self.ctl.script(no_fleet_result, bad_dialog)

        with self.assertRaises(TransientBlock) as ctx:
            self.bot.collect(self.exp, row)

        self.assertEqual(ctx.exception.reason, "wrong_fleet")
        self.assertIsNotNone(self.bot.settlement)  # 用户点完之后接着值守，这次收取照样记账
        self.assertIn("是第 7 舰队，但设置里「护航任务」用的是第 8 舰队", str(ctx.exception))
        self.assertEqual(self.click_texts(), ["收获奖励", "点击继续."])
        self.assertIn("continue-fleet-mismatch", self.ctl.saved)
        self.assertFalse(any("确认" in t or "取消" in t for t in self.click_texts()))

    def test_collect_dialog_unknown_fleet_stops_without_clicking(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        no_fleet_result = without(RESULT, "第八舰队")
        no_fleet_dialog = without(CONTINUE_DIALOG, "第八舰队")
        self.ctl.script(no_fleet_result, no_fleet_dialog)

        with self.assertRaises(SafetyStop) as ctx:
            self.bot.collect(self.exp, row)

        self.assertIn("没认出舰队号", str(ctx.exception))
        self.assertEqual(self.click_texts(), ["收获奖励", "点击继续."])
        self.assertIn("continue-no-fleet", self.ctl.saved)
        self.assertFalse(any("确认" in t or "取消" in t for t in self.click_texts()))

    def test_collect_dialog_missing_or_ambiguous_confirm_stops(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        variants = {
            "missing": without(CONTINUE_DIALOG, "确认"),
            "duplicate": CONTINUE_DIALOG + [B("确认", 950, 1050)],
            "wrong_text": replace(CONTINUE_DIALOG, "确认", "确定"),
        }
        for label, dialog in variants.items():
            with self.subTest(label=label):
                self.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.bot.ctl = self.ctl
                self.ctl.set_screen(EXP_DONE)
                self.ctl.script(RESULT, dialog)
                with self.assertRaises(SafetyStop) as ctx:
                    self.bot.collect(self.exp, row)
                self.assertIn("确认", str(ctx.exception))
                self.assertEqual(self.click_texts(), ["收获奖励", "点击继续."])
                self.assertIn("continue-no-confirm", self.ctl.saved)
                self.assertFalse(
                    any("确认" in t or "取消" in t for t in self.click_texts()))

    def test_collect_result_same_frame_fleet_conflict_stops_and_saves(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        conflicted = RESULT + [B("第七舰队", 800, 380)]
        self.ctl.script(conflicted)

        with self.assertRaises(SafetyStop) as ctx:
            self.bot.collect(self.exp, row)

        self.assertIn("几个舰队号（7、8）", str(ctx.exception))
        self.assertEqual(self.click_texts(), ["收获奖励"])
        self.assertIn("result-fleet-conflict", self.ctl.saved)
        self.assertNotIn("点击继续.", self.click_texts())

    def test_collect_continue_same_frame_fleet_conflict_stops_and_saves(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        conflicted_dialog = CONTINUE_DIALOG + [B("第七舰队", 800, 380)]
        self.ctl.script(RESULT, conflicted_dialog)

        with self.assertRaises(SafetyStop) as ctx:
            self.bot.collect(self.exp, row)

        self.assertIn("几个舰队号（7、8）", str(ctx.exception))
        self.assertEqual(self.click_texts(), ["收获奖励", "点击继续."])
        self.assertIn("continue-fleet-conflict", self.ctl.saved)
        self.assertNotIn("确认", self.click_texts())

    def test_collect_cross_frame_fleet_conflict_stops_and_saves(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        bad_dialog = replace(CONTINUE_DIALOG, "第八舰队", "第七舰队")
        self.ctl.script(RESULT, bad_dialog)

        with self.assertRaises(SafetyStop) as ctx:
            self.bot.collect(self.exp, row)

        self.assertIn("从 8 变成了 7", str(ctx.exception))
        self.assertEqual(self.click_texts(), ["收获奖励", "点击继续."])
        self.assertIn("continue-fleet-conflict", self.ctl.saved)
        self.assertNotIn("continue-fleet-mismatch", self.ctl.saved)
        self.assertNotIn("确认", self.click_texts())

    def test_collect_after_confirm_without_a_countdown_never_reclicks(self):
        """弹窗一直关不掉就停手等着；已经关掉的，下一轮从远征列表重新看。"""
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        scenarios = {
            "zero_timer": (EXP_ZERO_DONE, BotError),
            "home": ([B("任务", 1492, 1372), B("船坞", 1729, 1372), B("出征", 2031, 1374)], BotError),
            "unknown": ([B("未知界面", 500, 500)], TransientBlock),
            "dialog_residual": (CONTINUE_DIALOG, TransientBlock),
        }
        for label, (screen, expected) in scenarios.items():
            with self.subTest(label=label):
                self.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.bot.ctl = self.ctl
                self.ctl.set_screen(EXP_DONE)
                self.ctl.script(RESULT, CONTINUE_DIALOG, screen)
                with mock.patch.object(bot_mod.time, "sleep", return_value=None) as sleeper:
                    with self.assertRaises(expected) as ctx:
                        self.bot.collect(self.exp, row)
                self.assertIs(type(ctx.exception), expected)
                self.assertIn("软件不会再点" if label == "dialog_residual" else "没看到新的倒计时", str(ctx.exception))
                self.assertEqual(
                    self.click_texts(), ["收获奖励", "点击继续.", "确认"])
                self.assertEqual(self.click_texts().count("确认"), 1)
                self.assertEqual(self.ctl.looked, 2 + bot_mod.ANSWER_LOOKS)  # 2 次流程 look + 只读轮询
                self.assertEqual(sleeper.call_count, bot_mod.ANSWER_LOOKS)
                self.assertIn("continue-unconfirmed", self.ctl.saved)

    def test_collect_after_confirm_polls_without_extra_click_until_running(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        self.ctl.script(RESULT, CONTINUE_DIALOG, EXP_IDLE, EXP_IDLE, EXP_RUNNING)

        with mock.patch.object(bot_mod.time, "sleep", return_value=None) as sleeper:
            self.bot.collect(self.exp, row)

        self.assertEqual(self.click_texts(), ["收获奖励", "点击继续.", "确认"])
        self.assertEqual(self.click_texts().count("确认"), 1)
        self.assertEqual(self.ctl.looked, 5)  # 2 次流程 look + 3 次轮询
        self.assertEqual(sleeper.call_count, 2)
        self.assertNotIn("continue-unconfirmed", self.ctl.saved)

    def test_collect_after_confirm_auto_jumped_to_other_chapter_switches_back_and_verifies_running(self):
        exp4 = self.exp_all["突破封锁线"]
        self.assertEqual((exp4.chapter, exp4.fleet), ("第四章", 7))
        row = self.done_row(CH4_DONE, "突破封锁线")
        self.assertEqual(row.state, "done")
        self.ctl.set_screen(CH4_DONE)
        # 确认后游戏自动跳到第二章（EXP_DONE），再经章节滚动切回第四章
        self.ctl.script(
            RESULT_CH4, CONTINUE_DIALOG_CH4, EXP_DONE,
            CH4_VISIBLE_LIST, CH4_RUNNING)

        result = self.bot.collect(exp4, row)

        self.assertIsNone(result)
        self.assertEqual(
            self.click_texts(),
            ["收获奖励", "点击继续.", "确认", "第三章", "第四章"])
        self.assertEqual(self.click_texts().count("确认"), 1)
        self.assertEqual(self.ctl.clicks[2]["box"].x, 810)
        self.assertNotIn("continue-fleet-mismatch", self.ctl.saved)
        self.assertNotIn("continue-unconfirmed", self.ctl.saved)
        self.assertEqual(self.ctl.screen.page, "expedition")
        after = self.done_row(CH4_RUNNING, "突破封锁线")
        self.assertEqual(after.state, "running")
        self.assertEqual(after.remaining, 7199)

    def test_collect_after_confirm_jumped_chapter_still_idle_is_left_to_an_ordinary_dispatch(self):
        exp4 = self.exp_all["突破封锁线"]
        row = self.done_row(CH4_DONE, "突破封锁线")
        self.ctl.set_screen(CH4_DONE)
        self.ctl.script(
            RESULT_CH4, CONTINUE_DIALOG_CH4, EXP_DONE,
            CH4_VISIBLE_LIST, CH4_IDLE, CH4_IDLE, CH4_IDLE, CH4_IDLE)

        with mock.patch.object(bot_mod.time, "sleep", return_value=None) as sleeper:
            self.bot.collect(exp4, row)

        self.assertEqual(self.bot.current_row(exp4).state, "idle")
        self.assertEqual(
            self.click_texts(),
            ["收获奖励", "点击继续.", "确认", "第三章", "第四章"])
        self.assertEqual(self.click_texts().count("确认"), 1)
        # 切回第四章后状态仍为 idle：不再重复确认，也不反复切章
        self.assertEqual(self.click_texts().count("第四章"), 1)
        # 等足了才改派：答复晚到时，「派遣舰队」的位置会变成「远征取消」
        self.assertEqual(self.ctl.looked, 4 + bot_mod.ANSWER_LOOKS)
        self.assertEqual(sleeper.call_count, bot_mod.ANSWER_LOOKS)
        self.assertNotIn("continue-unconfirmed", self.ctl.saved)

    def test_collect_after_confirm_switch_back_failure_is_looked_at_again_later(self):
        exp4 = self.exp_all["突破封锁线"]
        row = self.done_row(CH4_DONE, "突破封锁线")

        with self.subTest(case="target_chapter_not_visible"):
            self.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
            self.bot.ctl = self.ctl
            self.ctl.set_screen(CH4_DONE)
            # 跳到第二章后，章节列表始终只可见前几章，切不回第四章 -> select_chapter 抛 BotError
            self.ctl.script(
                RESULT_CH4, CONTINUE_DIALOG_CH4, EXP_DONE, EXP_DONE)

            with self.assertRaises(BotError) as ctx:
                self.bot.collect(exp4, row)

            self.assertIn("失败", str(ctx.exception))
            self.assertEqual(
                self.click_texts(),
                ["收获奖励", "点击继续.", "确认", "第三章"])
            self.assertEqual(self.click_texts().count("确认"), 1)
            self.assertIn("continue-unconfirmed", self.ctl.saved)

        with self.subTest(case="select_chapter_raises_bot_error"):
            self.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
            self.bot.ctl = self.ctl
            self.ctl.set_screen(CH4_DONE)
            self.ctl.script(RESULT_CH4, CONTINUE_DIALOG_CH4, EXP_DONE)
            with mock.patch.object(
                    self.bot, "select_chapter",
                    side_effect=BotError("切换第四章失败")):
                with self.assertRaises(BotError) as ctx:
                    self.bot.collect(exp4, row)

            self.assertIn("失败", str(ctx.exception))
            self.assertEqual(
                self.click_texts(), ["收获奖励", "点击继续.", "确认"])
            self.assertEqual(self.click_texts().count("确认"), 1)
            self.assertIn("continue-unconfirmed", self.ctl.saved)

    def test_collect_recheck_fn_blocks_harvest_when_frame_changes(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)

        def change_frame(why):
            self.ctl.set_screen(EXP_IDLE)

        self.ctl.before_tap = change_frame
        with self.assertRaises(BotError) as ctx:  # 什么都还没点开，过几分钟重来
            self.bot.collect(self.exp, row)

        self.assertIn("画面变了", str(ctx.exception))
        self.assertIsNone(self.bot.settlement)
        self.assertEqual(self.click_texts(), [])
        self.assertEqual(len(self.ctl.recheck_calls), 1)

    def test_collect_recheck_fn_blocks_continue_when_frame_changes(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        self.ctl.script(RESULT)

        def change_frame(why):
            if "点击继续" in why:
                self.ctl.set_screen(without(RESULT, "点击继续."))

        self.ctl.before_tap = change_frame
        with self.assertRaises(SafetyStop) as ctx:
            self.bot.collect(self.exp, row)

        self.assertIn("没认出右下角的「点击继续」", str(ctx.exception))  # 重新看了几次，一直不对才停
        self.assertEqual(self.click_texts(), ["收获奖励"])
        self.assertEqual(len(self.ctl.recheck_calls), 2)

    def test_collect_recheck_fn_blocks_confirm_when_frame_changes(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        self.ctl.script(RESULT, CONTINUE_DIALOG)

        def change_frame(why):
            if "确认" in why:
                self.ctl.set_screen(replace(CONTINUE_DIALOG, "第八舰队", "第七舰队"))

        self.ctl.before_tap = change_frame
        with self.assertRaises(SafetyStop) as ctx:
            self.bot.collect(self.exp, row)

        self.assertIn("舰队号从 8 变成了 7", str(ctx.exception))
        self.assertEqual(self.click_texts(), ["收获奖励", "点击继续."])
        self.assertEqual(len(self.ctl.recheck_calls), 3)

    def test_collect_danger_page_stops(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        danger = [B("确定返回港口？", 1056, 757), B("确认", 810, 1011),
                  B("取消", 1298, 1009)]
        self.ctl.script(danger)

        with self.assertRaisesRegex(SafetyStop, "危险"):
            self.bot.collect(self.exp, row)

        self.assertEqual(self.click_texts(), ["收获奖励"])
        self.assertIn("danger", self.ctl.saved)

    def test_collect_disconnected_page_blocks_without_clicking_dialog(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        for label, screen in (("relogin", DISCONNECTED),
                              ("network", DISCONNECTED_NETWORK)):
            with self.subTest(case=label):
                self.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.bot.ctl = self.ctl
                self.ctl.set_screen(EXP_DONE)
                self.ctl.script(screen)

                with mock.patch.object(bot_mod.time, "sleep", return_value=None) as sleeper:
                    with self.assertRaises(TransientBlock) as ctx:
                        self.bot.collect(self.exp, row)

                self.assertNotIsInstance(ctx.exception, SafetyStop)
                self.assertEqual(ctx.exception.reason, "disconnected")
                self.assertIn("重新登录", str(ctx.exception))
                self.assertEqual(self.click_texts(), ["收获奖励"])
                self.assertNotIn("确定", self.click_texts())
                self.assertNotIn("确认", self.click_texts())
                self.assertEqual(self.ctl.saved.count("disconnected"), 1)
                self.assertEqual(self.ctl.looked, 1)
                sleeper.assert_not_called()

    def test_collect_disconnected_after_confirm_waits_without_reclicking(self):
        # 「确认」已经点过：等重新登录后看远征列表就行，这个弹窗不会再点第二次；这次收取照样记账
        self.bot._record_collect = mock.Mock()
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        self.ctl.script(RESULT, CONTINUE_DIALOG, DISCONNECTED)

        with mock.patch.object(bot_mod.time, "sleep", return_value=None) as sleeper:
            with self.assertRaises(TransientBlock) as ctx:
                self.bot.collect(self.exp, row)

        self.assertEqual(ctx.exception.reason, "disconnected")
        self.assertIsNone(self.bot.settlement)
        self.bot._record_collect.assert_called_once()
        self.assertEqual(self.click_texts(), ["收获奖励", "点击继续.", "确认"])
        self.assertEqual(self.click_texts().count("确认"), 1)
        self.assertNotIn("确定", self.click_texts())
        self.assertEqual(self.ctl.saved.count("disconnected"), 1)
        self.assertEqual(self.ctl.looked, 3)
        sleeper.assert_not_called()

    def test_collect_unknown_page_after_harvest_waits_without_clicking(self):
        # 兜底：点完收获后一直看到无法识别的界面
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        self.ctl.script([B("未知界面", 500, 500)])

        with self.assertRaises(TransientBlock) as ctx:
            self.bot.collect(self.exp, row)

        self.assertEqual(ctx.exception.reason, "unknown_screen")
        self.assertIsNotNone(self.bot.settlement)  # 回到结算画面后接着点
        self.assertEqual(self.click_texts(), ["收获奖励"])
        self.assertIn("collect-unknown", self.ctl.saved)

    def test_wait_after_continue_confirm_disconnected_waits_without_clicks(self):
        self.ctl.set_screen(CONTINUE_DIALOG)
        self.ctl.script(DISCONNECTED)

        with mock.patch.object(bot_mod.time, "sleep", return_value=None) as sleeper:
            with self.assertRaises(TransientBlock) as ctx:
                self.bot._wait_after_continue_confirm(self.exp)

        self.assertEqual(ctx.exception.reason, "disconnected")
        self.assertEqual(self.click_texts(), [])
        self.assertEqual(self.ctl.saved.count("disconnected"), 1)
        self.assertEqual(self.ctl.looked, 1)
        sleeper.assert_not_called()


class InterruptedCollectTests(FlowTestBase):
    """点开「收获奖励」之后被用户打断：不停掉值守，停手后接着做，每个按钮只点一次。"""

    UNKNOWN = [B("未知界面", 500, 500)]
    HOME = [B("任务", 1492, 1372), B("船坞", 1729, 1372), B("出征", 2031, 1374)]

    def setUp(self):
        super().setUp()
        self.slept = []
        self.bot.stats_store = StatsStore(Path(self._tmp.name) / "logs" / "stats.json")
        patcher = mock.patch.object(bot_mod.time, "sleep", self.slept.append)
        patcher.start()
        self.addCleanup(patcher.stop)

    def collect(self, *screens, interrupt=None, exp=None, done=EXP_DONE, touched=False, active=False):
        """收取一次；interrupt 为（点击说明里的词, 依次抛出的异常），抛完之后照常点击。"""
        exp = exp or self.exp
        self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
        self.ctl.touched, self.ctl.active = touched, active
        self.ctl.set_screen(done)
        self.ctl.script(*screens)
        if interrupt:
            word, errors = interrupt[0], list(interrupt[1])

            def before_tap(why):
                if word in why and errors:
                    raise errors.pop(0)

            self.ctl.before_tap = before_tap
        self.bot.collect(exp, self.done_row(done, exp.name))

    def collects(self):
        return self.bot.stats_store.today()["collects"]

    def test_goes_on_once_the_user_lets_go(self):
        interruptions = (
            bot_mod.UserBusy("游戏不在前台"), TransientBlock("occluded", "被其他窗口遮挡"),
            TransientBlock("window_missing", "窗口被最小化"), bot_mod.CaptureError("窗口位置或大小已变化"),
            bot_mod.ClickCancelled("光标已移开"))
        for error in interruptions:
            for word, screens in (("点击继续", (RESULT, RESULT, CONTINUE_DIALOG, EXP_RUNNING)),
                                  ("确认", (RESULT, CONTINUE_DIALOG, CONTINUE_DIALOG, EXP_RUNNING))):
                with self.subTest(error=str(error), at=word):
                    before = self.collects()
                    self.slept.clear()
                    self.collect(*screens, interrupt=(word, [error]))
                    self.assertEqual(self.click_texts(), ["收获奖励", "点击继续.", "确认"])
                    self.assertEqual((self.slept, self.ctl.followed), ([bot_mod.HANDS_OFF_SECONDS], 1))
                    self.assertEqual((self.collects() - before, self.bot.settlement), (1, None))
                    self.assertFalse(self.ctl.sequence_active)

    def test_user_finishing_the_settlement_by_hand_counts_once(self):
        for first, word in ((RESULT, "点击继续"), (CONTINUE_DIALOG, "确认")):  # 后一种：第一眼看到的已经是续派弹窗
            for screen in (EXP_RUNNING, EXP_IDLE, CH4_RUNNING):  # 最后一种：列表停在别的章节
                with self.subTest(first=word, screen=screen[-1].text):
                    before = self.collects()
                    self.collect(first, screen, interrupt=(word, [bot_mod.UserBusy("游戏不在前台")]))
                    self.assertEqual(self.click_texts(), ["收获奖励"])
                    self.assertEqual((self.collects() - before, self.bot.settlement), (1, None))

    def test_slow_loading_is_only_waited_for(self):
        """点了收获，画面还没换：等一会儿再看，不当成被用户打断。列表自动跳到别的章节时也一样。"""
        for case, loading, touched in (("还是原来的列表", EXP_DONE, False), ("用户动了下鼠标", EXP_DONE, True),
                                       ("列表停在别的章节", CH4_RUNNING, False)):
            with self.subTest(case=case):
                self.slept.clear()
                self.collect(loading, loading, RESULT, CONTINUE_DIALOG, EXP_RUNNING, touched=touched)
                self.assertEqual(self.click_texts(), ["收获奖励", "点击继续.", "确认"])
                self.assertEqual((self.slept, self.ctl.followed), ([1.5, 1.5], 0))

    def test_list_that_flashes_by_between_two_pages_does_not_end_the_settlement(self):
        """点了继续之后，远征列表闪现了一下，续派弹窗才出来：不能当成已经做完，否则这支舰队就停在港里了。"""
        self.collect(RESULT, EXP_DONE, CONTINUE_DIALOG, EXP_RUNNING)
        self.assertEqual(self.click_texts(), ["收获奖励", "点击继续.", "确认"])
        self.assertEqual((self.collects(), self.bot.settlement), (1, None))

    def test_page_that_moved_on_by_itself_is_read_again(self):
        """第二眼看到的已经是续派弹窗（网络慢，或用户自己点了继续）：不点错，也不停掉。"""
        self.ctl.set_screen(EXP_DONE)
        self.ctl.script(RESULT, CONTINUE_DIALOG, EXP_RUNNING)
        self.ctl.before_tap = lambda why: "点击继续" in why and self.ctl.set_screen(CONTINUE_DIALOG)
        self.bot.collect(self.exp, self.done_row(EXP_DONE))
        self.assertEqual(self.click_texts(), ["收获奖励", "确认"])
        self.assertEqual(self.collects(), 1)

    def test_one_unreadable_frame_is_only_looked_at_again(self):
        """文字识别偶尔会漏掉或认错：等几秒重新看，不多点一下，也不停掉值守。"""
        steps = (RESULT, CONTINUE_DIALOG, EXP_RUNNING)
        flawed = {
            "刚打开结算画面时认不出": (self.UNKNOWN, *steps),
            "续派弹窗出来之前认不出": (RESULT, self.UNKNOWN, CONTINUE_DIALOG, EXP_RUNNING),
            "确认之后认不出": (RESULT, CONTINUE_DIALOG, self.UNKNOWN, EXP_RUNNING),
            "点击继续出来得慢": (without(RESULT, "点击继续."), *steps),
            "漏了确认按钮": (RESULT, without(CONTINUE_DIALOG, "确认"), CONTINUE_DIALOG, EXP_RUNNING),
            "弹窗上漏了舰队号": (without(CONTINUE_DIALOG, "第八舰队"), CONTINUE_DIALOG, EXP_RUNNING),
            "舰队号认错": (replace(RESULT, "第八舰队", "第六舰队"), *steps),
            "认出两个舰队号": (RESULT + [B("第六舰队", 900, 379)], *steps),
            "舰队号前后不一样": (RESULT, replace(CONTINUE_DIALOG, "第八舰队", "第六舰队"), CONTINUE_DIALOG, EXP_RUNNING),
        }
        for case, screens in flawed.items():
            with self.subTest(case=case):
                before = self.collects()
                self.collect(*screens)
                clicks = ["收获奖励", "点击继续.", "确认"]
                self.assertEqual(self.click_texts(), clicks if RESULT in screens else ["收获奖励", "确认"])
                self.assertEqual((self.collects() - before, self.bot.settlement), (1, None))
        for word in ("点击继续", "确认"):
            with self.subTest(case="点击前核对的那一眼认不出", at=word):
                flaws = [self.UNKNOWN]
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.set_screen(EXP_DONE)
                self.ctl.script(*((RESULT, *steps) if word == "点击继续" else (RESULT, CONTINUE_DIALOG, *steps[1:])))
                self.ctl.before_tap = lambda why: word in why and flaws and self.ctl.set_screen(flaws.pop())
                self.bot.collect(self.exp, self.done_row(EXP_DONE))
                self.assertEqual(self.click_texts(), ["收获奖励", "点击继续.", "确认"])

    def test_settlement_that_was_closed_elsewhere_counts(self):
        """领完奖励后停在别的页面（用户自己回了港口）：结算已经结束，照样记账。"""
        self.collect(RESULT, self.HOME)
        self.assertEqual(self.click_texts(), ["收获奖励", "点击继续."])
        self.assertEqual((self.collects(), self.bot.settlement), (1, None))

    def test_busy_user_postpones_the_rest_to_the_next_round(self):
        with self.assertRaises(bot_mod.UserBusy):
            self.collect(RESULT, CONTINUE_DIALOG, interrupt=("确认", [bot_mod.ClickCancelled("光标已移开")]),
                         active=True)
        self.assertEqual(sum(self.slept), bot_mod.SETTLEMENT_PATIENCE_SECONDS)
        self.assertEqual((self.click_texts(), self.collects()), (["收获奖励", "点击继续."], 0))
        self.assertFalse(self.ctl.sequence_active)
        self.ctl.probe = lambda: ("continue_dialog", self.ctl.screen, "")
        self.assertEqual(self.bot.probe_screen()[0], "own_settlement")
        self.ctl.probe = lambda: ("occluded", None, "窗口被遮挡")
        self.assertEqual(self.bot.probe_screen()[0], "occluded")  # 看不见结算页就还不能接着做
        self.ctl.probe = lambda: ("continue_dialog", self.ctl.screen, "")

        self.ctl.active = False
        self.ctl.script(CONTINUE_DIALOG, CONTINUE_DIALOG, EXP_RUNNING, EXP_RUNNING)
        self.assertEqual(self.bot.goto_expedition().page, "expedition")
        self.assertEqual(self.click_texts(), ["收获奖励", "点击继续.", "确认"])
        self.assertEqual((self.collects(), self.bot.settlement), (1, None))
        with mock.patch.object(bot_mod, "user_idle_seconds", return_value=999.0):
            status, _, detail = self.bot.probe_screen()  # 再出现的弹窗就不是自己的了
            self.assertEqual((status, detail.startswith(bot_mod.LEFTOVER_TEXT)), ("unknown", True))

    def test_dialog_that_stays_open_after_confirming_is_left_alone_until_it_closes(self):
        """网络卡住，点了「确认」弹窗却一直开着：绝不点第二次，也不停掉值守，等它自己关掉或者用户来点。"""
        for case, touched, error in (("没人在", False, TransientBlock), ("用户在", True, bot_mod.UserBusy)):
            with self.subTest(case=case), mock.patch.object(bot_mod, "user_idle_seconds", return_value=999.0):
                before = self.collects()
                with self.assertRaises(error):
                    self.collect(RESULT, CONTINUE_DIALOG, touched=touched)
                clicks = self.click_texts()
                self.assertEqual((clicks, self.collects() - before, self.bot.settlement), (["收获奖励", "点击继续.", "确认"], 1, None))
                self.ctl.probe = lambda: ("continue_dialog", self.ctl.screen, "")
                status, _, detail = self.bot.probe_screen()
                self.assertEqual(status, "unknown")  # 接着等
                self.assertIn("「护航任务」点了续派的「确认」却没有反应，软件不会再点。", detail)
                renewed = ExpeditionBot(self.cfg)  # 等的时候改了设置
                renewed.take_over(self.bot)
                self.assertEqual(renewed.confirmed, "护航任务")
                with self.assertRaises(error) as ctx:
                    self.bot.goto_expedition()
                self.assertEqual(str(ctx.exception), "你正在操作游戏，稍后再看。" if touched else detail)
                self.assertEqual((self.click_texts(), self.bot.confirmed), (clicks, "护航任务"))

                if touched:
                    self.ctl.script(EXP_RUNNING)
                    self.bot.goto_expedition()
                else:
                    self.ctl.probe = lambda: ("home", None, "")
                    self.assertEqual(self.bot.probe_screen()[0], "home")
                self.ctl.probe = lambda: ("continue_dialog", None, "")
                status, _, detail = self.bot.probe_screen()  # 关掉之后再出现的，就不是自己的了
                self.assertEqual((status, detail.startswith(bot_mod.LEFTOVER_TEXT)), ("unknown", True))

    def test_obstacle_that_never_goes_away_is_reported_as_it_is(self):
        """用户没碰电脑，点击却一直发不出去（例如权限失效）：不能一直当成「你正在使用电脑」。"""
        with self.assertLogs("wsgr", "WARNING") as logs, self.assertRaises(bot_mod.ClickCancelled):
            self.collect(RESULT, interrupt=("点击继续", [bot_mod.ClickCancelled("光标未到达目标")] * 99))
        self.assertEqual(len(logs.output), 1)  # 同样的原因只写一次日志
        self.assertEqual(sum(self.slept), bot_mod.SETTLEMENT_PATIENCE_SECONDS)
        self.assertIsNotNone(self.bot.settlement)

    def test_disconnect_is_not_waited_out_and_the_reward_still_counts(self):
        with self.assertRaises(TransientBlock) as ctx:
            self.collect(RESULT, DISCONNECTED)
        self.assertEqual((ctx.exception.reason, self.slept, self.collects()), ("disconnected", [], 0))
        self.ctl.script(EXP_IDLE)  # 重新登录后回到远征页
        self.bot.goto_expedition()
        self.assertEqual((self.collects(), self.bot.settlement), (1, None))

    def test_reward_page_never_seen_counts_only_if_the_fleet_was_really_collected(self):
        """点了「收获奖励」就被用户接手：回来时看这支舰队是不是还等着收取。"""
        exp4 = self.exp_all["突破封锁线"]
        for case, exp, screens, counted in (
                ("还没收取", self.exp, (EXP_DONE,), 0), ("用户收了，没再派", self.exp, (EXP_IDLE,), 1),
                ("用户收了，也续派了", self.exp, (EXP_RUNNING,), 1), ("看不出来", self.exp, (EXP_ZERO_DONE,), 0),
                ("列表停在别的章节", exp4, (EXP_DONE, CH4_VISIBLE_LIST, CH4_RUNNING), 1)):
            with self.subTest(case=case):
                before = self.collects()
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.bot.settlement = bot_mod.Settlement(exp, f"收取-{case}")
                self.ctl.script(*screens)
                self.assertEqual(self.bot.goto_expedition().page, "expedition")
                self.assertEqual((self.collects() - before, self.bot.settlement), (counted, None))

    def test_unexpected_pages_stop_only_when_nobody_touched_the_computer(self):
        """同样的画面：没人碰过电脑就是真的异常，安全停止；用户刚动过就是他在操作，推迟。"""
        exp4 = self.exp_all["突破封锁线"]
        danger = [B("确定返回港口？", 1056, 757)]
        no_button = without(RESULT, "点击继续.")
        others = {"认不出的界面": TransientBlock, "别的舰队的结算": TransientBlock, "点了继续还在结算页": TransientBlock,
                  "确认后回到港口": BotError}  # 没有危险，等一会儿再看就好
        cases = {
            "认不出的界面": ([self.UNKNOWN], ["收获奖励"]),
            "危险对话框": ([danger], ["收获奖励"]),
            "别的舰队的结算": ([RESULT_CH4], ["收获奖励"]),
            "没有继续按钮": ([no_button], ["收获奖励"]),
            "点了继续还在结算页": ([RESULT], ["收获奖励"] + ["点击继续."] * 10),  # 每等几秒最多再点两次
            "确认后回到港口": ([RESULT, CONTINUE_DIALOG, self.HOME], ["收获奖励", "点击继续.", "确认"]),
            "确认后出现危险对话框": ([RESULT, CONTINUE_DIALOG, danger], ["收获奖励", "点击继续.", "确认"]),
        }
        for case, (screens, clicks) in cases.items():
            for touched, expected in ((False, others.get(case, SafetyStop)), (True, bot_mod.UserBusy)):
                with self.subTest(case=case, touched=touched):
                    self.bot.settlement = None
                    before = self.collects()
                    with self.assertRaises(expected) as ctx:
                        self.collect(*screens, touched=touched)
                    self.assertEqual(self.click_texts(), clicks)
                    if not touched:
                        self.assertEqual("危险" in case, "危险" in str(ctx.exception))
                    if touched and "确认" in clicks:  # 续派已经点过：入账，也不再接着点
                        self.assertEqual((self.collects() - before, self.bot.settlement), (1, None))
                    elif touched:
                        self.assertEqual(self.collects(), before)
                        self.assertIsNotNone(self.bot.settlement)
        with self.subTest(case="还没看到结算页，列表就被切走"):
            self.slept.clear()
            with self.assertRaises(bot_mod.UserBusy):
                self.collect(CH4_RUNNING, touched=True)
            self.assertEqual(sum(self.slept), bot_mod.SETTLEMENT_PATIENCE_SECONDS)
        with self.subTest(case="点收获前章节被切走"):
            before = self.collects()
            self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
            self.ctl.touched = True
            self.ctl.set_screen(CH4_DONE)
            row = self.done_row(CH4_DONE, exp4.name)
            self.ctl.before_tap = lambda why: self.ctl.set_screen(EXP_DONE)
            with self.assertRaises(bot_mod.UserBusy):
                self.bot.collect(exp4, row)
            self.assertEqual((self.ctl.clicks, self.collects()), ([], before))

    def test_result_page_that_ignores_clicks_for_a_while_is_clicked_again(self):
        """游戏卡住几秒，点「点击继续」没起作用：等几秒接着点。"""
        self.collect(*[RESULT] * 5, CONTINUE_DIALOG, EXP_RUNNING)
        self.assertEqual(self.click_texts(), ["收获奖励"] + ["点击继续."] * 4 + ["确认"])
        self.assertEqual((sum(self.slept), self.collects(), self.bot.settlement), (bot_mod.HANDS_OFF_SECONDS, 1, None))

    def test_result_page_that_opens_late_is_waited_for(self):
        """点了「收获奖励」，列表先变成空闲、结算页慢一步才弹出来：多看几眼，别当成已经结算完、又去派遣。"""
        full = ["收获奖励", "点击继续.", "确认"]
        for case, screens, touched, clicks, looks in (
                ("慢一步才弹出来", (EXP_IDLE, EXP_IDLE, RESULT, CONTINUE_DIALOG, EXP_RUNNING), False, full, 5),
                ("一直是空闲", (EXP_IDLE,), False, full[:1], 3), ("用户自己点完了", (EXP_IDLE,), True, full[:1], 1),
                ("结算页看到过了", (RESULT, EXP_IDLE), False, full[:2], 2)):
            with self.subTest(case=case):
                before = self.collects()
                self.collect(*screens, touched=touched)
                self.assertEqual((self.click_texts(), self.ctl.looked), (clicks, looks))
                self.assertEqual((self.collects() - before, self.bot.settlement), (1, None))

    def test_interruption_after_confirming_never_confirms_twice(self):
        exp4 = self.exp_all["突破封锁线"]
        for error, raised in ((bot_mod.UserBusy("切走了"), bot_mod.UserBusy), (TransientBlock("occluded"), TransientBlock),
                              (bot_mod.CaptureError("窗口位置已变化"), bot_mod.UserBusy),
                              (bot_mod.ClickCancelled("光标已移开"), bot_mod.UserBusy)):
            with self.subTest(error=type(error).__name__):
                before = self.collects()
                with self.assertRaises(raised):  # 游戏跳到了别的章节，切回去核对时被打断
                    self.collect(RESULT_CH4, CONTINUE_DIALOG_CH4, EXP_DONE, interrupt=("滚动章节", [error]),
                                 exp=exp4, done=CH4_DONE)
                self.assertEqual(self.click_texts(), ["收获奖励", "点击继续.", "确认"])
                self.assertEqual((self.collects() - before, self.bot.settlement), (1, None))
        self.ctl.set_screen(CONTINUE_DIALOG_CH4)
        with self.assertRaises(TransientBlock):
            self.bot.goto_expedition()
        self.assertEqual(self.click_texts().count("确认"), 1)

    def test_unreadable_page_while_switching_back_after_confirming_is_looked_at_again(self):
        """点完「确认」，游戏自己跳到别的章节，切回去时画面认不出：弹窗已经关掉了，重新看就好，不停掉值守。"""
        exp4 = self.exp_all["突破封锁线"]
        for flaws in (1, 3, bot_mod.ANSWER_LOOKS):
            with self.subTest(flaws=flaws):
                before, left = self.collects(), [self.UNKNOWN] * flaws
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.set_screen(CH4_DONE)
                self.ctl.script(RESULT_CH4, CONTINUE_DIALOG_CH4, *[EXP_DONE] * (flaws + 1), CH4_VISIBLE_LIST, CH4_RUNNING)
                self.ctl.before_tap = lambda why: "滚动章节" in why and left and self.ctl.set_screen(left.pop())
                if flaws < bot_mod.ANSWER_LOOKS:
                    self.bot.collect(exp4, self.done_row(CH4_DONE, exp4.name))
                    self.assertEqual(self.click_texts(), ["收获奖励", "点击继续.", "确认", "第三章", "第四章"])
                else:  # 一直认不出：这一轮没做完，下一轮再看，也不是安全停止
                    with self.assertRaises(BotError) as ctx:
                        self.bot.collect(exp4, self.done_row(CH4_DONE, exp4.name))
                    self.assertIn("没能核对倒计时", str(ctx.exception))
                    self.assertEqual(self.click_texts(), ["收获奖励", "点击继续.", "确认"])
                self.assertEqual((self.collects() - before, self.bot.settlement), (1, None))

    def test_window_hidden_right_after_confirming_only_postpones(self):
        self.ctl.set_screen(EXP_DONE)
        self.ctl.script(RESULT, CONTINUE_DIALOG)
        look = self.ctl.look

        def hidden_later(tag=None):
            if self.ctl.looked == 2:
                raise TransientBlock("window_missing", "窗口被最小化")
            return look(tag)

        self.ctl.look = hidden_later
        with self.assertRaises(TransientBlock):
            self.bot.collect(self.exp, self.done_row(EXP_DONE))
        self.assertEqual((self.collects(), self.bot.settlement), (1, None))

    def test_remembered_settlement_is_still_checked_before_clicking(self):
        for case, screen, dry_run in (("别的舰队的结算", RESULT_CH4, False), ("演练模式", RESULT, True)):
            with self.subTest(case=case):
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.dry_run = dry_run
                self.bot.settlement = bot_mod.Settlement(self.exp, "收取-1", opened=True)
                self.ctl.set_screen(screen)
                with self.assertRaises(TransientBlock):
                    self.bot.goto_expedition()
                self.assertEqual((self.ctl.clicks, self.bot.settlement is not None), ([], True))


class GotoExpeditionTests(FlowTestBase):
    def test_page_that_ignores_clicks_is_waited_out(self):
        """上面盖着弹窗，点「出征」「远征」都没有反应：点几次就停手等着，不算失败，也不会因此停掉值守。"""
        for case, screen, clicks in (("港口", InterruptedCollectTests.HOME, ["出征"] * 3), ("出征页", TOP, ["远征"] * 6)):
            with self.subTest(case=case):
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.set_screen(screen)
                with self.assertRaises(TransientBlock) as ctx:
                    self.bot.goto_expedition()
                self.assertEqual((ctx.exception.reason, self.click_texts()), ("unknown_screen", clicks))
                self.assertIn("可能有弹窗挡着", str(ctx.exception))
                self.assertIn("no-response", self.ctl.saved)

    def test_settlement_opened_by_someone_else_is_left_to_the_user(self):
        """不是软件点开的结算，绝不替用户点；等他点完自动继续，不用重新开始值守。"""
        for page, screen in (("result", RESULT), ("continue_dialog", CONTINUE_DIALOG)):
            for touched, error in ((False, TransientBlock), (True, bot_mod.UserBusy)):
                with self.subTest(page=page, touched=touched):
                    self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                    self.ctl.touched = touched
                    self.ctl.set_screen(screen)
                    with self.assertRaises(error) as ctx:
                        self.bot.goto_expedition()
                    if not touched:
                        self.assertEqual(ctx.exception.reason, "unknown_screen")
                        self.assertTrue(str(ctx.exception).startswith(bot_mod.LEFTOVER_TEXT))
                    self.assertEqual(self.ctl.clicks, [])
                    self.assertIn(f"unexpected-{page}", self.ctl.saved)

    def test_starts_on_danger_page_stops_without_click(self):
        self.ctl.set_screen([B("确定返回港口？", 1056, 757)])
        with self.assertRaises(SafetyStop):
            self.bot.goto_expedition()
        self.assertEqual(self.ctl.clicks, [])
        self.assertIn("danger", self.ctl.saved)

    def test_starts_on_disconnected_page_blocks_without_click(self):
        for label, screen in (("relogin", DISCONNECTED),
                              ("network", DISCONNECTED_NETWORK)):
            with self.subTest(case=label):
                self.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.bot.ctl = self.ctl
                self.ctl.set_screen(screen)

                with self.assertRaises(TransientBlock) as ctx:
                    self.bot.goto_expedition()

                self.assertEqual(ctx.exception.reason, "disconnected")
                self.assertIn("重新登录", str(ctx.exception))
                self.assertEqual(self.ctl.clicks, [])
                self.assertEqual(self.ctl.saved.count("disconnected"), 1)
                self.assertEqual(self.ctl.looked, 1)

    def test_reconnecting_game_is_waited_for_without_a_click(self):
        """断线重连时列表还看得见，但点什么都没反应：停手等着，不去点章节，也就不算失败。"""
        self.ctl.set_screen(RECONNECTING)
        with self.assertRaises(TransientBlock) as ctx:
            self.bot.goto_expedition()
        self.assertEqual((ctx.exception.reason, self.ctl.clicks, self.ctl.saved), ("reconnecting", [], ["reconnecting"]))
        self.assertIn("重新打开游戏", str(ctx.exception))

    def test_unknown_game_screen_raises_transient_block_and_saves(self):
        self.ctl.set_screen([B("船坞", 500, 100), B("改修", 900, 800)])
        with self.assertRaises(TransientBlock) as ctx:
            self.bot.goto_expedition()
        self.assertEqual(ctx.exception.reason, "unknown_screen")
        self.assertNotIsInstance(ctx.exception, SafetyStop)
        self.assertEqual(self.ctl.clicks, [])
        self.assertIn("unknown-page", self.ctl.saved)
        self.assertEqual(self.ctl.looked, 1)


# 结算页带四项资源数字（实测 W=2102：x≈1234，y≈530/585/640/695）
RESULT_WITH_RES = RESULT + [
    B("+120", 1234, 530), B("+80", 1234, 585), B("0", 1234, 640), B("+35", 1234, 695),
]
CONTINUE_DIALOG_WITH_RES = RESULT_WITH_RES + [
    B("继续远征》>", 750, 599), B("是否使用该编队继续远征", 1056, 802),
    B("确认", 810, 1011), B("取消", 1298, 1009),
]

PREPARE_FLEET8 = [
    B("远征准备", 280, 130), B("5队", 235, 454), B("6队", 496, 454), B("7队", 752, 455),
    B("8队", 1014, 455), B("自动补给", 234, 1564), B("开始远征", 1838, 1564),
]


class StatsIntegrationTests(FlowTestBase):
    def setUp(self):
        super().setUp()
        self.store = StatsStore(Path(self._tmp.name) / "logs" / "stats.json")
        self.published = []
        self.bot.stats_store = self.store
        self.bot.on_stats = lambda snap, summary: self.published.append((snap, summary))

    def test_collect_via_continue_records_outcome_and_resources(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        self.ctl.script(RESULT_WITH_RES, CONTINUE_DIALOG_WITH_RES, EXP_RUNNING)

        self.bot.collect(self.exp, row)

        today = self.store.today()
        self.assertEqual(today["collects"], 1)
        self.assertEqual(today["great_successes"], 1)
        # 护航任务在已知收益表内：大成功固定为 225 / 263 / 30 / 30，不受 OCR 偏差影响
        self.assertEqual(today["resources"],
                         {"fuel": 225, "ammo": 263, "steel": 30, "bauxite": 30})
        self.assertEqual(len(self.published), 1)
        snap, summary = self.published[0]
        self.assertEqual(snap["collects"], 1)
        self.assertIn("收取 1 次", summary)
        self.assertIn("大成功 1 次", summary)

    def test_collect_unknown_expedition_falls_back_to_ocr_resources(self):
        custom_exp = bot_mod.Expedition("第二章", "未知远征任务", 8)
        done_boxes = [
            B("未知远征任务", b.x, b.y, b.conf) if b.text == "护航任务" else b
            for b in EXP_DONE
        ]
        running_boxes = [
            B("未知远征任务", b.x, b.y, b.conf) if b.text == "护航任务" else b
            for b in EXP_RUNNING
        ]
        self.ctl.set_screen(done_boxes)
        row = self.bot.current_row(custom_exp)
        self.ctl.script(RESULT_WITH_RES, CONTINUE_DIALOG_WITH_RES, running_boxes)

        self.bot.collect(custom_exp, row)

        today = self.store.today()
        self.assertEqual(today["collects"], 1)
        self.assertEqual(today["resources"],
                         {"fuel": 120, "ammo": 80, "steel": 0, "bauxite": 35})

    def test_collect_returning_to_expedition_idle_records_once(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        # 点完继续后直接回到远征页（无续派弹窗），护航任务变为 idle；已知任务大成功按收益表准确入账
        self.ctl.script(RESULT, EXP_IDLE)

        self.bot.collect(self.exp, row)

        today = self.store.today()
        self.assertEqual(today["collects"], 1)
        self.assertEqual(today["great_successes"], 1)
        self.assertEqual(today["resources"],
                         {"fuel": 225, "ammo": 263, "steel": 30, "bauxite": 30})
        self.assertEqual(len(self.published), 1)

    def test_each_collect_uses_unique_event_id_and_store_dedups_same_id(self):
        spy = mock.Mock(wraps=self.store.record_collect)
        self.bot.stats_store = mock.Mock(record_collect=spy)
        for _ in range(2):
            self.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
            self.bot.ctl = self.ctl
            self.ctl.set_screen(EXP_DONE)
            self.ctl.script(RESULT, CONTINUE_DIALOG, EXP_RUNNING)
            self.bot.collect(self.exp, self.done_row(EXP_DONE))

        self.assertEqual(spy.call_count, 2)
        ids = [c.kwargs["event_id"] for c in spy.call_args_list]
        self.assertTrue(all(isinstance(i, str) and i for i in ids))
        self.assertNotEqual(ids[0], ids[1])
        self.assertEqual(self.store.today()["collects"], 2)
        # 同一 event_id 重复入账会被 StatsStore 去重
        self.store.record_collect(outcome="success", event_id=ids[0])
        self.assertEqual(self.store.today()["collects"], 2)

    def test_collect_not_recorded_until_the_settlement_is_over(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        self.ctl.script(RESULT, [B("未知界面", 500, 500)])
        with self.assertRaises(TransientBlock):
            self.bot.collect(self.exp, row)
        self.assertEqual(self.store.today()["collects"], 0)
        self.assertEqual(self.published, [])

    def test_reward_counts_even_if_the_new_countdown_is_never_seen(self):
        for case, screen in (("弹窗关不掉", CONTINUE_DIALOG), ("看不到倒计时", EXP_ZERO_DONE), ("没有续派成功", EXP_IDLE)):
            with self.subTest(case=case):
                before = self.store.today()["collects"]
                self.ctl.set_screen(EXP_DONE)
                self.ctl.script(RESULT, CONTINUE_DIALOG, screen)
                try:
                    self.bot.collect(self.exp, self.done_row(EXP_DONE))
                except (TransientBlock, BotError):
                    self.assertNotEqual(case, "没有续派成功")
                self.assertEqual((self.store.today()["collects"] - before, self.bot.settlement), (1, None))
                self.assertEqual(self.bot.confirmed, "护航任务" if case == "弹窗关不掉" else "")

    def test_stats_failure_never_breaks_collect(self):
        self.bot.stats_store = mock.Mock(
            record_collect=mock.Mock(side_effect=OSError("disk full")))
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        self.ctl.script(RESULT, CONTINUE_DIALOG, EXP_RUNNING)
        self.assertIsNone(self.bot.collect(self.exp, row))
        self.assertEqual(self.click_texts(), ["收获奖励", "点击继续.", "确认"])

        def bad_on_stats(snap, summary):
            raise RuntimeError("gui gone")
        self.bot.stats_store = self.store
        self.bot.on_stats = bad_on_stats
        self.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
        self.bot.ctl = self.ctl
        self.ctl.set_screen(EXP_DONE)
        self.ctl.script(RESULT, CONTINUE_DIALOG, EXP_RUNNING)
        self.assertIsNone(self.bot.collect(self.exp, self.done_row(EXP_DONE)))
        self.assertEqual(self.store.today()["collects"], 1)

    def test_dispatch_records_dispatch_after_confirmed_running(self):
        self.ctl.tab_selected = lambda box: True
        self.ctl.set_screen(EXP_IDLE)
        row = self.done_row(EXP_IDLE)
        self.assertEqual(row.state, "idle")
        self.ctl.script(PREPARE_FLEET8, EXP_RUNNING)

        self.bot.dispatch(self.exp, row)

        self.assertEqual(self.click_texts(), ["派遣舰队", "开始远征"])
        self.assertEqual(self.store.today()["dispatches"], 1)
        self.assertEqual(len(self.published), 1)
        self.assertEqual(self.published[0][0]["dispatches"], 1)

    def test_dispatch_unconfirmed_does_not_record(self):
        self.ctl.tab_selected = lambda box: True
        self.ctl.set_screen(EXP_IDLE)
        row = self.done_row(EXP_IDLE)
        self.ctl.script(PREPARE_FLEET8, EXP_IDLE)
        with self.assertRaises(BotError):
            self.bot.dispatch(self.exp, row)
        self.assertEqual(self.store.today()["dispatches"], 0)
        self.assertEqual(self.published, [])


class ControllerRecheckTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ctl = Controller("com.example.test", False, Path(self._tmp.name))
        self.ctl.img = types.SimpleNamespace(shape=(1500, W, 3))
        self.ctl.win = types.SimpleNamespace(pid=4321, x=0, y=0)
        self.slept = []
        for patcher in (mock.patch.object(bot_mod.inputs, "_mark", None),
                        mock.patch.object(bot_mod, "user_idle_seconds", return_value=999.0),
                        mock.patch.object(bot_mod.time, "sleep", self.slept.append)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_tap_box_invokes_recheck_fn_and_blocks_abnormal_frame(self):
        self.ctl.scale = 2.0
        events = []

        def fake_look(tag=None):
            events.append("look")
            self.ctl.boxes = list(RESULT)
            self.ctl.screen = classify(self.ctl.boxes, W)
            return self.ctl.screen

        def recheck():
            events.append("recheck")
            return None

        self.ctl.look, self.ctl.sequence_active = fake_look, True
        with mock.patch.object(bot_mod.human, "think", lambda: None), \
             mock.patch.object(bot_mod.inputs, "frontmost_pid", return_value=4321), \
             mock.patch.object(bot_mod.time, "sleep", lambda *_: None), \
             mock.patch.object(bot_mod.human, "point_in_box",
                               side_effect=AssertionError("复核失败后不应计算点击坐标")), \
             mock.patch.object(bot_mod.inputs, "click",
                               side_effect=AssertionError("复核失败后不应点击")):
            with self.assertRaises(SafetyStop) as ctx:
                self.ctl.tap_box(B("收获奖励", 1902, 582), "测试复核",
                                 recheck_fn=recheck)

        self.assertEqual(events, ["look", "recheck"] * 2)  # 再看一眼还是不对，才放弃
        self.assertIn("画面变了", str(ctx.exception))

    def test_unreadable_frame_is_looked_at_once_more(self):
        """画面正在切换，或者漏认了字：隔一会儿再看一眼，不马上当成认不出的画面。正在重新连接时多等几秒。"""
        for frames, page, waits in ((["home"], "home", []), (["unknown", "expedition"], "expedition", [0.8]),
                                    (["unknown", "unknown", "home"], "unknown", [0.8]), (["result", "unknown"], "result", []),
                                    (["reconnecting", "reconnecting", "expedition"], "expedition", [1.5, 1.5]),
                                    (["unknown", "reconnecting", "home"], "home", [0.8, 1.5]),
                                    (["reconnecting"] * 9 + ["home"], "reconnecting", [1.5] * 8)):
            with self.subTest(frames=frames):
                self.slept.clear()
                seen, saved = list(frames), []
                self.ctl.save = lambda tag: saved.append((tag, self.ctl.img))
                with mock.patch.object(bot_mod, "find_game_window", return_value=self.ctl.win), \
                     mock.patch.object(bot_mod, "capture", side_effect=lambda win: (seen.pop(0), 1.0)), \
                     mock.patch.object(bot_mod, "read_screen", side_effect=lambda img: ([img], bot_mod.Screen(img))):
                    self.assertEqual(self.ctl.look("标记").page, page)
                self.assertEqual((self.slept, saved, self.ctl.boxes), (waits, [("标记", page)], [page]))

    def test_button_missed_in_a_single_frame_is_found_with_a_second_look(self):
        """点之前核对的那一眼漏了字、认错了画面：再看一眼，找到了照样点一次；是用户在动，就不再看，直接让开。"""
        button, moved = B("远征", 932, 122), B("远征", 940, 122)
        list_page, other_page = [button, *EXP_DONE[1:]], without(EXP_DONE, "第二章")[:3]
        for case, first, options in (
                ("漏了这个按钮", without(list_page, "远征"), {}),
                ("画面认错了", other_page, {"expected_page": "expedition"}),
                ("核对没通过", list_page, {"recheck_fn": lambda: self.fresh.pop(0)})):
            for touched in (False, True):
                with self.subTest(case=case, touched=touched):
                    self.fresh, frames, clicks = [None, moved], [first, [moved, *list_page[1:]]], []
                    self.slept.clear()

                    def look(tag=None):
                        self.ctl.boxes = frames.pop(0)
                        self.ctl.screen = classify(self.ctl.boxes, W)
                        return self.ctl.screen

                    self.ctl.look, self.ctl.scale, self.ctl.user_touched = look, 1.0, lambda: touched
                    with mock.patch.object(bot_mod.human, "think", lambda: None), \
                         mock.patch.object(bot_mod.human, "glide", lambda *_: None), \
                         mock.patch.object(bot_mod.human, "point_in_box", lambda x, y, w, h: (x, y)), \
                         mock.patch.object(bot_mod.inputs, "frontmost_pid", return_value=4321), \
                         mock.patch.object(bot_mod.inputs, "cursor_pos", return_value=(0, 0)), \
                         mock.patch.object(bot_mod.inputs, "click", lambda x, y, **_: clicks.append((x, y))), \
                         mock.patch.object(bot_mod, "verify_target", lambda *_: None):
                        if touched:
                            with self.assertRaises(bot_mod.UserBusy):
                                self.ctl.tap_box(button, "测试", **options)
                            self.assertEqual((clicks, len(frames), self.slept), ([], 1, []))
                        else:
                            self.ctl.tap_box(button, "测试", **options)
                            self.assertEqual((clicks, frames, self.slept[0]), ([(940, 122)], [], 0.8))

    def tap(self, box):
        """实际走一遍 tap_box，返回是否发出了点击。"""
        self.ctl.scale = 2.0
        self.ctl.look = lambda tag=None: None
        clicks = []
        with mock.patch.object(bot_mod.human, "think", lambda: None), \
             mock.patch.object(bot_mod.human, "glide", lambda *_: None), \
             mock.patch.object(bot_mod.inputs, "frontmost_pid", return_value=4321), \
             mock.patch.object(bot_mod.inputs, "cursor_pos", return_value=(0, 0)), \
             mock.patch.object(bot_mod.inputs, "click", lambda *args, **kwargs: clicks.append(args)), \
             mock.patch.object(bot_mod, "verify_target", lambda *_: None), \
             mock.patch.object(bot_mod.time, "sleep", lambda *_: None):
            self.ctl.tap_box(box, "测试", recheck=False)
        return bool(clicks)

    def test_tap_box_stops_when_asked_unless_a_collect_is_in_progress(self):
        self.ctl.can_act = lambda: False
        with self.assertRaises(bot_mod.UserBusy):
            self.tap(B("收获奖励", 1902, 582))
        self.ctl.sequence_active = True
        self.assertTrue(self.tap(B("点击继续.", 1945, 1360)))

    def test_tap_box_refuses_to_click_when_the_page_has_changed(self):
        """结算途中要重新看画面接着做；其他时候什么都还没点开，过几分钟重来就好，不必停掉值守。"""
        self.ctl.look = lambda tag=None: setattr(self.ctl, "screen", classify(CONTINUE_DIALOG, W))
        for in_settlement, expected in ((True, bot_mod.PageChanged), (False, BotError)):
            for changed in ({"expected_page": "result"}, {"recheck_fn": lambda: None}):
                with self.subTest(in_settlement=in_settlement, changed=list(changed)), \
                     mock.patch.object(bot_mod.human, "think", lambda: None), \
                     mock.patch.object(bot_mod.inputs, "frontmost_pid", return_value=4321), \
                     mock.patch.object(bot_mod.inputs, "click", side_effect=AssertionError("页面变了不应点击")):
                    self.ctl.sequence_active = in_settlement
                    with self.assertRaises(expected) as ctx:
                        self.ctl.tap_box(B("点击继续.", 1945, 1360), "测试", **changed)
                    self.assertIs(type(ctx.exception), expected)

    def test_button_that_moved_or_is_not_unique_is_not_clicked(self):
        button = B("出征", 2031, 1374)
        for case, boxes in (("不见了", []), ("挪了位置", [B("出征", 1900, 1374)]), ("有两个", [button, B("出征", 2035, 1376)])):
            for touched, expected in ((False, BotError), (True, bot_mod.UserBusy)):
                with self.subTest(case=case, touched=touched):
                    self.ctl.look = lambda tag=None: vars(self.ctl).update(boxes=boxes, screen=classify(boxes, W))
                    self.ctl.user_touched = lambda: touched
                    with mock.patch.object(bot_mod.human, "think", lambda: None), \
                         mock.patch.object(bot_mod.inputs, "frontmost_pid", return_value=4321), \
                         mock.patch.object(bot_mod.inputs, "click", side_effect=AssertionError("不应点击")), \
                         self.assertRaises(expected):
                        self.ctl.tap_box(button, "测试")

    def test_own_clicks_are_told_apart_from_the_user(self):
        """系统的空闲时间不分是谁动的：比我们自己最后一次动鼠标还新，才是用户动的。"""
        for idle, ours, touched, active in ((3.0, 3.0, False, False), (2.95, 3.0, False, False),  # 就是我们自己的点击
                                            (4.6, 5.0, False, False), (4.4, 5.0, True, True),  # 相差半秒以内不算
                                            (2.0, 10.0, True, True), (8.0, 20.0, True, False),  # 停手已经超过 5 秒
                                            (90.0, float("inf"), False, False)):  # 这一轮开始前动的不算
            with self.subTest(idle=idle, ours=ours):
                self.ctl._round_began = bot_mod.time.monotonic() - 30
                with mock.patch.object(bot_mod, "user_idle_seconds", return_value=idle), \
                     mock.patch.object(bot_mod.inputs, "seconds_since_post", return_value=ours):
                    self.assertEqual((self.ctl.user_touched(), self.ctl.user_active()), (touched, active))
                    self.assertIsInstance(self.ctl.unexpected("画面不对"), bot_mod.UserBusy if touched else SafetyStop)
                    self.assertIsInstance(self.ctl.unexpected("核对失败", BotError),
                                          bot_mod.UserBusy if touched else BotError)

    def test_moved_cursor_gives_the_user_away_at_once(self):
        """系统的空闲时间半秒才更新一次：刚碰到鼠标时，它显示的还是很久没动。"""
        self.ctl._round_began = bot_mod.time.monotonic() - 30
        for case, moved, idle, touched, active, waits in (
                ("刚拿起鼠标", True, [90.0, 0.3], True, True, 1), ("动完放下很久了", True, [90.0] * 4, True, False, 1),
                ("没人碰过", False, [90.0] * 4, False, False, 0)):
            with self.subTest(case=case), \
                 mock.patch.object(bot_mod, "user_idle_seconds", side_effect=idle), \
                 mock.patch.object(bot_mod.inputs, "seconds_since_post", return_value=2.0), \
                 mock.patch.object(bot_mod.inputs, "cursor_moved", return_value=moved), \
                 mock.patch.object(bot_mod.time, "sleep") as sleep:
                self.assertEqual(self.ctl.user_touched(), touched)
                self.assertEqual(self.ctl.user_active(), active)
                self.assertEqual([call.args[0] for call in sleep.call_args_list], [bot_mod.IDLE_CLOCK_LAG_SECONDS] * waits)

    def test_click_that_has_no_effect_is_not_blamed_on_the_user(self):
        """系统不让动鼠标时，光标还停在原处：这是故障，不能一直当成用户在用电脑。"""
        self.ctl.scale = 2.0
        for case, ends_up, touched in (("一点没动", (0, 0), False), ("被人挪开了", (300, 200), True)):
            position = [(0, 0)]

            def click(x, y, **_):
                bot_mod.inputs._mark, position[0] = (x, y), ends_up
                raise bot_mod.ClickCancelled("光标未到达目标")

            with self.subTest(case=case), \
                 mock.patch.object(bot_mod.human, "think", lambda: None), \
                 mock.patch.object(bot_mod.human, "glide", lambda *_: None), \
                 mock.patch.object(bot_mod, "user_idle_seconds", return_value=90.0), \
                 mock.patch.object(bot_mod, "verify_target", lambda *_: None), \
                 mock.patch.object(bot_mod.inputs, "frontmost_pid", return_value=4321), \
                 mock.patch.object(bot_mod.inputs, "cursor_pos", side_effect=lambda: position[0]), \
                 mock.patch.object(bot_mod.inputs, "click", click):
                with self.assertRaises(bot_mod.ClickCancelled):
                    self.ctl.tap_box(B("出征", 2031, 1374), "测试", recheck=False)
                self.assertEqual(self.ctl.user_touched(), touched)

    def test_going_on_after_the_user_let_go_starts_from_where_the_cursor_is(self):
        with mock.patch.object(bot_mod, "user_idle_seconds", return_value=90.0), \
             mock.patch.object(bot_mod.inputs, "frontmost_pid", return_value=4321), \
             mock.patch.object(bot_mod.inputs, "cursor_pos", return_value=(300, 200)):
            for resume in (self.ctl.follow_user, self.ctl.begin):
                bot_mod.inputs._mark = (5, 5)
                self.assertTrue(self.ctl.user_touched())
                resume()
                self.assertFalse(self.ctl.user_touched())

    def test_what_the_user_did_before_this_round_does_not_count(self):
        self.ctl._round_began = bot_mod.time.monotonic() - 30
        with mock.patch.object(bot_mod, "user_idle_seconds", return_value=2.0), \
             mock.patch.object(bot_mod.inputs, "seconds_since_post", return_value=float("inf")), \
             mock.patch.object(bot_mod.inputs, "frontmost_pid", return_value=1), \
             mock.patch.object(bot_mod.inputs, "cursor_pos", return_value=(0, 0)):
            self.assertTrue(self.ctl.user_touched())
            self.ctl.begin()
            self.assertFalse(self.ctl.user_touched())

    def test_danger_dialog_that_appears_before_a_click_is_named(self):
        self.ctl.save = lambda tag: None
        self.ctl.look = lambda tag=None: setattr(self.ctl, "screen", classify([B("确定返回港口？", 1056, 757)], W))
        for expected_page in (None, "result"):
            with self.subTest(expected_page=expected_page), \
                 mock.patch.object(bot_mod.human, "think", lambda: None), \
                 mock.patch.object(bot_mod.inputs, "frontmost_pid", return_value=4321), \
                 mock.patch.object(bot_mod.inputs, "click", side_effect=AssertionError("有危险对话框不应点击")), \
                 self.assertRaisesRegex(SafetyStop, "危险") as ctx:
                self.ctl.tap_box(B("点击继续.", 1945, 1360), "测试", expected_page=expected_page)
            self.assertNotIsInstance(ctx.exception, bot_mod.PageChanged)  # 结算途中也不会当成网络慢再试一次

    def test_gives_way_while_the_user_is_active_even_in_a_settlement(self):
        self.ctl.user_active = lambda: True
        for in_settlement in (False, True):
            with self.subTest(in_settlement=in_settlement):
                self.ctl.sequence_active = in_settlement
                with self.assertRaises(bot_mod.UserBusy):
                    self.tap(B("点击继续.", 1945, 1360))
        self.ctl.yield_to_user = False  # 设置为不等空闲，或用户按了立即检查
        self.assertTrue(self.tap(B("点击继续.", 1945, 1360)))

    def test_mouse_picked_up_while_the_screen_is_checked_is_left_to_the_user(self):
        """从停顿、核对画面到真正去点有两三秒，用户可能刚好在这时拿起鼠标。"""
        button, active = B("出征", 2031, 1374), []

        def look(tag=None):
            active.append(True)
            vars(self.ctl).update(boxes=[button], screen=classify([button], W))

        self.ctl.look, self.ctl.user_active = look, lambda: bool(active)
        with mock.patch.object(bot_mod.human, "think", lambda: None), \
             mock.patch.object(bot_mod.inputs, "frontmost_pid", return_value=4321), \
             mock.patch.object(bot_mod.inputs, "cursor_pos", return_value=(0, 0)), \
             mock.patch.object(bot_mod, "verify_target", lambda *_: None), \
             mock.patch.object(bot_mod.human, "glide", side_effect=AssertionError("不应动鼠标")), \
             self.assertRaises(bot_mod.UserBusy):
            self.ctl.tap_box(button, "测试")
        self.assertEqual(len(active), 1)

    def test_minimized_window_is_not_pulled_back_from_an_active_user(self):
        self.ctl._game_pid = lambda: 4321
        self.ctl.user_active = lambda: True
        with mock.patch.object(bot_mod, "find_game_window", return_value=None), \
             mock.patch.object(bot_mod.subprocess, "run", side_effect=AssertionError("不应还原窗口")), \
             self.assertRaises(bot_mod.UserBusy):
            self.ctl.look()

    def test_cursor_is_not_moved_back_while_the_user_holds_the_mouse(self):
        self.ctl._game_pid = lambda: 4321
        for active in (True, False):
            with self.subTest(active=active):
                self.ctl._prev_pid, self.ctl._prev_cursor = 4321, (1, 2)
                self.ctl.user_active = lambda: active
                with mock.patch.object(bot_mod.inputs, "move") as move:
                    self.ctl.end()
                self.assertEqual(move.called, not active)

    def test_previous_app_comes_back_even_if_the_cursor_does_not(self):
        """挪回光标时用户刚好拿起鼠标：光标留给他，游戏照样退到后面。"""
        self.ctl._game_pid, self.ctl.user_active = (lambda: 4321), (lambda: False)
        self.ctl._prev_pid, self.ctl._prev_cursor = 100, (1, 2)
        with mock.patch.object(bot_mod.inputs, "move", side_effect=bot_mod.ClickCancelled("光标未到达目标")), \
             mock.patch.object(bot_mod.inputs, "frontmost_pid", return_value=4321), \
             mock.patch.object(bot_mod.inputs, "activate_pid") as activate:
            self.ctl.end()
        activate.assert_called_once_with(100)

    def test_end_of_round_returns_to_the_app_the_user_switched_to(self):
        self.ctl._game_pid = lambda: 4321
        for front, expected in ((200, (200, (7, 8))), (4321, (100, (1, 2))), (RuntimeError("无前台应用"), (100, (1, 2)))):
            with self.subTest(front=str(front)):
                self.ctl._prev_pid, self.ctl._prev_cursor = 100, (1, 2)
                with mock.patch.object(bot_mod.inputs, "frontmost_pid", side_effect=[front]), \
                     mock.patch.object(bot_mod.inputs, "cursor_pos", return_value=(7, 8)):
                    self.ctl.follow_user()
                self.assertEqual((self.ctl._prev_pid, self.ctl._prev_cursor), expected)

    def test_missing_game_is_not_opened_again_after_stop_was_asked(self):
        self.ctl.auto_relaunch_game, self.ctl._game_pid = True, lambda: None
        for can_act in (True, False):
            with self.subTest(can_act=can_act):
                self.ctl.can_act = lambda: can_act
                self.ctl.maybe_relaunch_game = mock.Mock()
                with mock.patch.object(bot_mod, "find_game_window", return_value=None), \
                     self.assertRaises(TransientBlock):
                    self.ctl.look()
                self.assertEqual(self.ctl.maybe_relaunch_game.called, can_act)

    def test_slow_window_restore_waits_instead_of_failing(self):
        self.ctl._game_pid = lambda: 4321
        with mock.patch.object(bot_mod, "find_game_window", return_value=None), \
             mock.patch.object(bot_mod.subprocess, "run",
                               side_effect=bot_mod.subprocess.TimeoutExpired("osascript", 10)) as run, \
             mock.patch.object(bot_mod.inputs, "activate_pid"), \
             mock.patch.object(bot_mod.time, "sleep", lambda *_: None), \
             self.assertRaises(TransientBlock) as ctx:
            self.ctl.look()
        self.assertEqual(ctx.exception.reason, "window_missing")
        self.assertRegex(run.call_args.args[0][-1], "AXMinimized.*4321")

    def test_collect_in_progress_still_refuses_danger_buttons(self):
        self.ctl.sequence_active = True
        with self.assertRaises(SafetyStop):
            self.tap(B("返航", 1052, 860))


class RealContinueBoxTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ctl = Controller("com.example.test", False, Path(self._tmp.name))
        self.ctl.img = _FakeImage(1500, W)

    def test_single_candidate_returns_without_crop_or_recognize(self):
        self.ctl.boxes = list(RESULT)
        with mock.patch.object(bot_mod, "recognize",
                               side_effect=AssertionError("单候选不应重新识别")), \
             mock.patch.object(bot_mod.cv2, "resize",
                               side_effect=AssertionError("单候选不应放大"), create=True):
            box = self.ctl.find_result_continue_box()
        self.assertIsNotNone(box)
        self.assertEqual((box.x, box.y), (1945, 1360))
        self.assertEqual(self.ctl.img.slices, [])

    def test_multiple_candidates_returns_none_without_crop_or_recognize(self):
        self.ctl.boxes = RESULT + [B("点击继续...", 1800, 1300)]
        with mock.patch.object(bot_mod, "recognize",
                               side_effect=AssertionError("多候选不应重新识别")), \
             mock.patch.object(bot_mod.cv2, "resize",
                               side_effect=AssertionError("多候选不应放大"), create=True):
            self.assertIsNone(self.ctl.find_result_continue_box())
        self.assertEqual(self.ctl.img.slices, [])

    def test_zero_candidates_enlarges_bottom_right_crop_and_maps_coordinates(self):
        h = 1500
        img = _FakeImage(h, W)
        self.ctl.img = img
        self.ctl.boxes = without(RESULT, "点击继续.")
        x0, y0 = int(W * 0.72), int(h * 0.72)
        enlarged = object()
        resized = []
        seen = []

        def fake_resize(src, dsize, fx=None, fy=None, interpolation=None):
            resized.append((src, dsize, fx, fy, interpolation))
            return enlarged

        def fake_recognize(im):
            seen.append(im)
            # 放大 2 倍后的框坐标，映射回原图应落在 (1945,1360)
            return [TextBox("点击继续...", 0.95, 2 * (1945 - x0), 2 * (1360 - y0), 300, 60)]

        with mock.patch.object(bot_mod.cv2, "resize", side_effect=fake_resize,
                               create=True), \
             mock.patch.object(bot_mod.cv2, "INTER_CUBIC", 3, create=True), \
             mock.patch.object(bot_mod, "recognize", side_effect=fake_recognize):
            box = self.ctl.find_result_continue_box()

        self.assertIsNotNone(box)
        self.assertEqual(box.text, "点击继续...")
        self.assertEqual((box.x, box.y), (1945.0, 1360.0))
        self.assertEqual(len(img.slices), 1)
        ys, xs = img.slices[0]
        self.assertEqual((ys.start, ys.stop, xs.start, xs.stop), (y0, h, x0, W))
        self.assertEqual(len(resized), 1)
        crop, dsize, fx, fy, interpolation = resized[0]
        self.assertIsInstance(crop, _FakeCrop)
        self.assertEqual(crop.coords, (y0, h, x0, W))
        self.assertGreater(crop.size, 0)
        self.assertEqual(dsize, (0, 0))
        self.assertEqual((fx, fy, interpolation), (2.0, 2.0, 3))
        self.assertEqual(seen, [enlarged])


class ReadScreenTests(unittest.TestCase):
    """普通屏幕上的截图只有 1051 宽，港口右下角的字小、又叠在插画上，整图常漏读一个。"""

    H, W = 820, 1051
    # 真实截图里整图只读到了「任务」和一个认错的数字
    WHOLE = [B("12345", 549, 53), B("BAR", 708, 391), B("9", 719, 761), B("任务", 746, 788)]

    def read(self, whole, corner=(), size=None, reader=None):
        """whole：整图读到的字；corner：右下角的字（写原图里的位置，这里换算成放大后的）。"""
        self.img = _FakeImage(*(size or (self.H, self.W)))
        self.reads, self.zooms = [], []

        def fake_resize(src, dsize, fx=None, fy=None, interpolation=None):
            self.zooms.append(fx)
            self.assertEqual(fx, fy)
            return src

        def fake_recognize(im):
            self.reads.append(im)
            if im is self.img:
                return list(whole)
            y0, _, x0, _ = im.coords
            z = self.zooms[-1]
            return [TextBox(b.text, 1.0, (b.x - x0) * z, (b.y - y0) * z, b.w * z, b.h * z) for b in corner]

        with mock.patch.object(bot_mod.cv2, "resize", side_effect=fake_resize, create=True), \
             mock.patch.object(bot_mod.cv2, "INTER_CUBIC", 3, create=True), \
             mock.patch.object(bot_mod, "recognize", side_effect=fake_recognize):
            return (reader or bot_mod.read_screen)(self.img)

    PORT = [B("任务", 747, 789, w=34, h=20), B("船坞", 864, 788, w=36, h=18), B("出征", 1014, 789, w=38, h=20)]

    def test_known_picture_is_read_only_once(self):
        boxes, screen = self.read(EXP_DONE, size=(1500, W))
        self.assertEqual((screen.page, len(self.reads), self.img.slices), ("expedition", 1, []))
        self.assertEqual(boxes, EXP_DONE)

    def test_port_is_found_by_reading_the_enlarged_corner(self):
        boxes, screen = self.read(self.WHOLE, self.PORT)
        self.assertEqual(screen.page, "home")
        ys, xs = self.img.slices[0]
        self.assertEqual((ys.start, ys.stop, xs.start, xs.stop), (656, 820, 525, 1051))
        self.assertAlmostEqual(self.zooms[0], 3150 / 1051)
        # 位置换算回原图；角落以外的字保留，角落里的以放大后读到的为准
        self.assertEqual([b.text for b in boxes], ["12345", "BAR", "任务", "船坞", "出征"])
        go = boxes[-1]
        for got, want in zip((go.x, go.y, go.w, go.h), (1014, 789, 38, 20)):
            self.assertAlmostEqual(got, want)

    def test_corner_is_never_shrunk(self):
        self.read(self.WHOLE, self.PORT, size=(3000, 4000))
        self.assertEqual(self.zooms, [1.0])

    def test_corner_is_only_used_to_find_the_port(self):
        for name, whole, corner in (
                ("还是认不出", self.WHOLE, self.PORT[:1]),
                ("不凭角落里的字当成准备页", [B("远征准备", 200, 40)], [B("开始远征", 900, 780)]),
                ("不凭角落里的字当成结算页", [B("远征完成", 526, 75)], [B("获得资源：", 575, 700), B("点击继续.", 972, 780)])):
            with self.subTest(name):
                boxes, screen = self.read(whole, corner)
                self.assertEqual((screen.page, boxes, len(self.reads)), ("unknown", whole, 2))

    def test_both_the_round_and_the_quiet_check_read_this_way(self):
        ctl = Controller("com.example.test", False, Path("/nonexistent"))
        win = types.SimpleNamespace(pid=1, window_id=1, x=0, y=0, width=1051, height=820)

        def reader(img):
            with mock.patch.object(ctl, "_game_pid", return_value=1), \
                 mock.patch.object(bot_mod, "find_game_window", return_value=win), \
                 mock.patch.object(bot_mod, "capture", return_value=(img, 1.0)):
                return ctl.probe()[0], ctl.look().page, [b.text for b in ctl.boxes][-1]

        self.assertEqual(self.read(self.WHOLE, self.PORT, reader=reader), ("home", "home", "出征"))


    def test_row_is_read_again_from_its_enlarged_right_side(self):
        """只放大这一行的右侧；位置换算回原图，那一块换成新读到的，其余照旧。"""
        ctl = Controller("com.example.test", False, Path("/nonexistent"))
        panel = [b for b in EXP_DONE if b.x > 0.68 * W and b.y < 600]

        def reader(img):
            ctl.img, ctl.boxes = img, EXP_ZERO_DONE
            return ctl.reread_row(next(b for b in EXP_ZERO_DONE if b.text == "护航任务"))

        boxes = self.read((), panel, size=(1500, W), reader=reader)
        ys, xs = self.img.slices[0]
        self.assertEqual((ys.start, ys.stop, xs.start, xs.stop), (433, 686, 1429, None))
        self.assertEqual((self.zooms, len(self.reads)), ([2.0], 1))
        self.assertEqual(sorted(b.text for b in boxes), sorted(b.text for b in EXP_DONE if not b.text.startswith(("奖励", "¥", "3 "))))
        rows = parse_rows(boxes, ["护航任务", "远航训练"], W)
        self.assertEqual([row.state for row in rows.values()], ["done", "idle"])
        button = rows["护航任务"].button
        for got, want in zip((button.x, button.y, button.w, button.h), (1902, 582, 50, 20)):
            self.assertAlmostEqual(got, want)


def chapter_screen(chapters, extra=()):
    """构造远征页：左侧章节列表 + 顶部标签 + 必要的右侧面板元素。"""
    boxes = list(TOP)
    boxes += [B(name, x, y) for name, x, y in chapters]
    boxes += list(extra)
    if not any(b.x > 0.7 * W and b.text in ("派遣舰队", "收获奖励") for b in boxes):
        boxes.append(B("00:45:00", 1893, 730))
    return boxes


# 实测切换章节失败时，左侧章节的 OCR：
# 第五章选中 (167,910)，带红点的第四章被误识为「• 第四章」(162,774)。
CHAPTER_FAIL_REAL = [
    ("第二章", 229, 484), ("第三章", 212, 631), ("• 第四章", 162, 774),
    ("第五章", 167, 910), ("第六章", 202, 1052), ("第七章", 212, 1186),
    ("第八章", 229, 1322),
]


class RoundTests(FlowTestBase):
    """整轮处理：一支舰队出问题不连累其他舰队，倒计时从看到画面的那一刻算起。"""

    CH4_LISTED = B("第四章", 202, 1186)
    BUSY = PREPARE_FLEET8 + [B("远征中", 600, 900)]
    TRAINING_OUT = [b for b in EXP_IDLE if (b.text, b.y) != ("派遣舰队", 817)] + [B("远征中…", 1619, 724)]

    def setUp(self):
        super().setUp()
        self.bot.exps = [self.exp_all["护航任务"], self.exp_all["突破封锁线"]]
        self.ctl.tab_selected = lambda box: True
        patcher = mock.patch.object(bot_mod.time, "sleep", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def status(self, name):
        return next(s for s in self.bot.status if s["name"] == name)

    def test_returned_fleet_is_collected_before_looking_at_the_others(self):
        """眼前这一章的舰队还在外面，另一章的回港了：先去收取并续派，再回来看这一支。"""
        self.bot._set_status(self.exp_all["护航任务"], "running", due_at=time.time() + 7199)
        self.bot._set_status(self.exp_all["突破封锁线"], "running", due_at=time.time() - 200)
        self.ctl.script(EXP_RUNNING + [self.CH4_LISTED], CH4_DONE, RESULT_CH4, CONTINUE_DIALOG_CH4, CH4_RUNNING, EXP_RUNNING)
        self.assertAlmostEqual(self.bot._round(), 7199, delta=1)
        self.assertEqual(self.click_texts(), ["第四章", "收获奖励", "点击继续.", "确认", "第二章"])
        self.assertEqual([s["state"] for s in self.bot.status[:2]], ["running", "running"])

    def test_chapters_with_returned_fleets_come_first(self):
        """已回港的最先，说不准的其次，确定还在外面的最后；一样急的先看眼前这一章，再按设置里的顺序。"""
        def listing(selected, red_dot=""):
            names = [f"第{n}章" for n in "二三四五六七八"]
            middle = names.index(selected)
            return chapter_screen([(f"• {name}" if name == red_dot else name, 165 if name == selected else 202,
                                    910 + 140 * (i - middle)) for i, name in enumerate(names)])

        out, back, unsure = 3600, -5, None
        for case, screen, due, expected in (  # due：第二、四、八章的舰队几秒后回港
                ("都在外面", listing("第二章"), (out, out, out), "二四八"), ("排在最后的回港了", listing("第二章"), (out, out, back), "八二四"),
                ("说不准的排在确定没回来的前面", listing("第二章"), (out, unsure, out), "四二八"),
                ("说不准的排在回港的后面", listing("第二章"), (unsure, out, back), "八二四"),
                ("刚启动，先看眼前的", listing("第四章"), (unsure, unsure, unsure), "四二八"),
                ("刚启动，但看得到红点", listing("第二章", "第四章"), (unsure, unsure, unsure), "四二八"),
                ("收着一支时另一支也回来了", listing("第二章"), (out, back, 20), "四八二")):
            with self.subTest(case=case):
                now, seen = [1000.0], []

                def visit(chapter):
                    seen.append(chapter[1])
                    now[0] += 30  # 收取并续派要这么久

                self.bot.exps = list(self.exp_all.values())
                for exp, seconds in zip(self.bot.exps, due):
                    self.bot._set_status(exp, None, due_at=None if seconds is None else now[0] + seconds)
                self.ctl.set_screen(screen)
                self.bot.select_chapter = visit
                with mock.patch.object(bot_mod.time, "time", lambda: now[0]):
                    self.bot._round()
                self.assertEqual("".join(seen), expected)

    def test_fleet_that_cannot_leave_does_not_hold_up_the_others(self):
        idle = EXP_IDLE + [self.CH4_LISTED]
        for case, prepare, reason in (("还在执行别的远征", [self.BUSY], "别的远征"),
                                      ("点了开始却没出发", [PREPARE_FLEET8] * (1 + bot_mod.ANSWER_LOOKS), "没能出发")):
            with self.subTest(case=case):
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.tab_selected = lambda box: True
                self.ctl.script(idle, *prepare, idle, CH4_RUNNING)
                self.assertEqual(self.bot._round(), bot_mod.NEEDS_USER_RETRY_SECONDS)
                stuck, other = self.status("护航任务"), self.status("突破封锁线")
                self.assertEqual((stuck["state"], stuck["remaining"], stuck["due_at"]), ("stuck", None, None))
                self.assertIn(reason, stuck["reason"])
                self.assertEqual((other["state"], other["remaining"], other["reason"]), ("running", 7199, ""))
                self.assertIn("返回", self.click_texts())  # 从准备页退回来了

    def test_slow_answer_to_a_departure_is_not_mistaken_for_a_refusal(self):
        """网络慢：点了「开始远征」，过一会儿画面才换。不能说成派不出去，更不能再派一次。"""
        self.bot.exps = [self.exp]
        self.bot.stats_store = StatsStore(Path(self._tmp.name) / "logs" / "stats.json")
        slow = bot_mod.ANSWER_LOOKS - 1
        for case, answers, clicks in (
                ("等一会儿就出发了", [PREPARE_FLEET8] * slow, ["派遣舰队", "开始远征"]),
                ("中途有几眼认不出", [[B("未知界面", 500, 500)]] * slow, ["派遣舰队", "开始远征"]),
                ("退回列表才看到已经出发", [PREPARE_FLEET8] * (slow + 1), ["派遣舰队", "开始远征", "返回"])):
            with self.subTest(case=case):
                before = self.bot.stats_store.today()["dispatches"]
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.tab_selected = lambda box: True
                self.ctl.script(EXP_IDLE, PREPARE_FLEET8, *answers, EXP_RUNNING)
                self.assertAlmostEqual(self.bot._round(), 7199, delta=1)
                self.assertEqual(self.click_texts(), clicks)
                self.assertEqual((self.status("护航任务")["state"], self.status("护航任务")["reason"]), ("running", ""))
                self.assertEqual(self.bot.stats_store.today()["dispatches"] - before, 1)

    def test_list_that_jumps_to_another_chapter_after_a_departure_is_switched_back(self):
        """有别的舰队已经回港时，游戏会自动把列表切到那一章：切回来核对倒计时，不当成失败。只切一次。"""
        self.bot.exps = [self.exp]
        for case, answers, clicks in (
                ("一出发就跳", [CH4_DONE, EXP_RUNNING], ["第二章"]),
                ("过一会儿才跳", [PREPARE_FLEET8, EXP_IDLE, CH4_DONE, EXP_IDLE, EXP_RUNNING], ["第二章"]),
                ("没有跳", [EXP_IDLE, EXP_RUNNING], []),
                ("切回来又跳走", [CH4_DONE, EXP_IDLE, CH4_DONE], ["第二章"])):
            with self.subTest(case=case):
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.tab_selected = lambda box: True
                self.ctl.script(EXP_IDLE, PREPARE_FLEET8, *answers)
                if case == "切回来又跳走":
                    with self.assertRaises(BotError):
                        self.bot._round()
                else:
                    self.assertAlmostEqual(self.bot._round(), 7199, delta=1)
                    self.assertEqual(self.status("护航任务")["state"], "running")
                self.assertEqual(self.click_texts(), ["派遣舰队", "开始远征", *clicks])

    def test_fleet_the_game_would_not_send_again_is_dispatched_from_the_list(self):
        """点了「继续远征」却没有出发（多半是资源不够）：按普通派遣再试，还不行就说明原因，不拖住别的舰队。"""
        idle = EXP_IDLE + [self.CH4_LISTED]
        collected = (EXP_DONE, RESULT, CONTINUE_DIALOG, *[idle] * bot_mod.ANSWER_LOOKS)
        for case, answers, state, reason in (
                ("这次派出去了", [EXP_RUNNING + [self.CH4_LISTED]], "running", ""),
                ("还是派不出去", [PREPARE_FLEET8] * bot_mod.ANSWER_LOOKS + [idle], "stuck", "没能出发，请检查大破、补给和舰队条件")):
            with self.subTest(case=case):
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.tab_selected = lambda box: True
                self.ctl.script(*collected, PREPARE_FLEET8, *answers, CH4_RUNNING)
                self.bot._round()
                self.assertEqual((self.status("护航任务")["state"], self.status("护航任务")["reason"]), (state, reason))
                self.assertEqual(self.status("突破封锁线")["state"], "running")
                self.assertEqual(self.click_texts().count("确认"), 1)

    def test_covered_button_only_sets_that_fleet_aside(self):
        """别的窗口（比如系统对话框）只挡住了一支舰队的按钮：先处理其他舰队，过十分钟再试。"""
        done, idle = EXP_DONE + [self.CH4_LISTED], EXP_IDLE + [self.CH4_LISTED]
        reason = "按钮被系统对话框挡住了"
        for why, screens, state, clicks in (
                ("收取", (done,), "uncollected", ["第四章"]), ("派遣", (idle, idle), "stuck", ["第四章"]),
                ("8队", (idle, *[PREPARE_FLEET8] * 2, idle), "stuck", ["派遣舰队", "返回", "第四章"]),
                ("开始远征", (idle, *[PREPARE_FLEET8] * 2, idle), "stuck", ["派遣舰队", "返回", "第四章"])):
            with self.subTest(why=why):
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.tab_selected = lambda box: why != "8队"

                def before_tap(text):
                    if text.startswith(why):
                        raise TransientBlock("occluded", reason)

                self.ctl.before_tap = before_tap
                self.ctl.script(*screens, CH4_RUNNING)
                self.assertEqual(self.bot._round(), bot_mod.COVERED_RETRY_SECONDS)
                covered = self.status("护航任务")
                self.assertEqual((covered["state"], covered["reason"], covered["due_at"]), (state, reason, None))
                self.assertEqual((self.status("突破封锁线")["state"], self.bot.settlement), ("running", None))
                self.assertEqual(self.click_texts(), clicks)

    def test_other_trouble_with_a_button_still_ends_the_round(self):
        for why, trouble in (("章节", "occluded"), ("收取", "disconnected"), ("收取", "unknown_screen")):
            with self.subTest(why=why, trouble=trouble):
                self.bot._set_status(self.exp, None)
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.before_tap = lambda text: self.stop_at(text, why, trouble)
                self.ctl.script((EXP_RUNNING if why == "章节" else EXP_DONE) + [self.CH4_LISTED])
                with self.assertRaises(TransientBlock) as ctx:
                    self.bot._round()
                self.assertEqual((ctx.exception.reason, self.ctl.clicks), (trouble, []))

    @staticmethod
    def stop_at(text, why, trouble):
        if text.startswith(why):
            raise TransientBlock(trouble)

    def test_trip_sent_before_the_fleet_was_changed_is_left_to_the_user(self):
        """改设置把任务换给别的舰队时，外面那一趟还是原来的舰队去的：不打开结算（打开了也不能续派，会卡住所有舰队），
        请用户在游戏里收，收完按新设置派。"""
        done, idle, running = (boxes + [self.CH4_LISTED] for boxes in (EXP_DONE, EXP_IDLE, EXP_RUNNING))
        due, mission = time.time() + 7199, ("第二章", "护航任务")
        for case, screens, former, state, reason, remembered, clicks in (
                ("还在外面", (running,), (6, due), "running", "这次还是第 6 舰队", True, []),
                ("不知道几点回港", (running,), (6, None), "running", "这次还是第 6 舰队", True, []),
                ("已经是新的一趟", (running,), (6, due - 600), "running", "", False, []),
                ("回港了", (done,), (6, due), "uncollected", "这次是第 6 舰队去的，和设置不同，请在游戏里手动收取", True, []),
                ("用户收完了", (idle, PREPARE_FLEET8, running), (6, due), "running", "", False, ["派遣舰队", "开始远征"])):
            with self.subTest(case=case):
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.tab_selected = lambda box: True
                self.bot.former = {mission: former}
                self.ctl.script(*screens, CH4_RUNNING)
                self.assertAlmostEqual(self.bot._round(), 1800 if case == "回港了" else 7199, delta=1)
                status = self.status("护航任务")
                self.assertEqual((status["state"], status["reason"][:len(reason) or None]), (state, reason))
                self.assertEqual((mission in self.bot.former, self.click_texts()), (remembered, [*clicks, "第四章"]))
                self.assertEqual(self.status("突破封锁线")["state"], "running")

    def test_new_settings_remember_which_fleet_is_still_out(self):
        def bot(fleet, old=None):
            made = ExpeditionBot({**self.cfg, "expeditions": [{"chapter": "第二章", "name": "护航任务", "fleet": fleet}]})
            if old is not None:
                made.take_over(old)
            return made

        mission = ("第二章", "护航任务")
        for state, remembered in (("running", True), ("done", True), ("uncollected", True), ("idle", False), ("stuck", False), (None, False)):
            with self.subTest(state=state):
                first = bot(8)
                first.status[0].update(state=state, due_at=123.0)
                second = bot(7, first)
                self.assertEqual(second.former, {mission: (8, 123.0)} if remembered else {})
                self.assertIsNone(second.status[0]["state"])  # 新的舰队还没看过
                second.status[0].update(state=state, due_at=456.0)
                self.assertEqual(bot(6, second).former, {mission: (8, 123.0) if remembered else (7, 456.0)} if state not in ("idle", "stuck", None) else {})
                same = bot(7, second)  # 改别的设置，不影响
                self.assertEqual((same.former, same.status), (second.former, second.status))
                self.assertEqual(bot(8, second).former, {} if remembered or state in ("idle", "stuck", None) else {mission: (7, 456.0)})  # 又换回来了

    def test_slow_prepare_page_is_waited_for(self):
        """准备页过几秒才打开：等着，不多点一次「派遣舰队」。"""
        self.bot.exps = [self.exp]
        for case, answers, clicks in (("过一会儿才打开", [EXP_IDLE] * (bot_mod.ANSWER_LOOKS - 1), ["派遣舰队", "开始远征"]),
                                      ("一直没打开", [EXP_IDLE] * bot_mod.ANSWER_LOOKS, ["派遣舰队"])):
            with self.subTest(case=case):
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.tab_selected = lambda box: True
                self.ctl.script(EXP_IDLE, *answers, PREPARE_FLEET8, EXP_RUNNING)
                if case == "一直没打开":
                    with self.assertRaisesRegex(BotError, "没有进入远征准备页"):
                        self.bot._round()
                else:
                    self.assertAlmostEqual(self.bot._round(), 7199, delta=1)
                self.assertEqual(self.click_texts(), clicks)

    def test_disconnect_during_a_departure_only_waits(self):
        self.bot.exps = [self.exp]
        for screens, clicks in (((DISCONNECTED,), ["派遣舰队"]),
                                ((PREPARE_FLEET8, DISCONNECTED), ["派遣舰队", "开始远征"])):
            with self.subTest(clicks=clicks):
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.tab_selected = lambda box: True
                self.ctl.script(EXP_IDLE, *screens)
                with self.assertRaises(TransientBlock) as ctx:
                    self.bot._round()
                self.assertEqual((ctx.exception.reason, self.click_texts()), ("disconnected", clicks))

    def test_departure_is_only_confirmed_for_the_configured_fleet(self):
        """点「开始远征」前的最后一眼，选中的已经是别的舰队（用户在游戏里点了别的标签）：不点。"""
        self.bot.exps = [self.exp]
        selected = iter([True, True, False])
        self.ctl.tab_selected = lambda box: next(selected)
        self.ctl.script(EXP_IDLE, PREPARE_FLEET8)
        with self.assertRaises(BotError):
            self.bot._round()
        self.assertEqual(self.click_texts(), ["派遣舰队"])
        self.assertEqual(self.ctl.recheck_calls[-1].__name__, "recheck_start")

    def test_minimized_window_is_only_restored_when_nobody_is_there(self):
        for needed, idle, can_act, dry_run, away in ((30, 59, True, False, False), (30, 61, True, False, True),
                                                     (300, 61, True, False, False), (0, 61, True, False, True),
                                                     (30, 61, False, False, False), (30, 61, True, True, False)):
            with self.subTest(needed=needed, idle=idle, can_act=can_act, dry_run=dry_run), \
                 mock.patch.object(bot_mod, "user_idle_seconds", return_value=float(idle)):
                self.bot.idle_needed = needed
                self.ctl.can_act, self.ctl.dry_run = (lambda: can_act), dry_run
                self.assertEqual(self.bot.user_away(), away)

    def test_the_other_mission_of_the_chapter_is_still_handled_after_a_failed_dispatch(self):
        """退回来时列表停在了别的章节：先切回去，再处理同一章的下一支舰队。"""
        self.bot.exps = [self.exp, bot_mod.Expedition("第二章", "远航训练", 6)]
        self.bot.status.append({"chapter": "第二章", "name": "远航训练", "fleet": 6, "due_at": None})
        self.ctl.script(EXP_IDLE, self.BUSY, CH4_RUNNING, self.TRAINING_OUT)
        self.assertEqual(self.bot._round(), bot_mod.NEEDS_USER_RETRY_SECONDS)
        self.assertEqual((self.status("护航任务")["state"], self.status("远航训练")["state"]), ("stuck", "running"))
        self.assertEqual(self.status("远航训练")["remaining"], 45 * 60)

    def test_unreadable_page_after_departure_is_waited_out(self):
        for touched, expected in ((False, TransientBlock), (True, bot_mod.UserBusy)):
            with self.subTest(touched=touched):
                self.bot.exps = [self.exp]
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.tab_selected, self.ctl.touched = (lambda box: True), touched
                self.ctl.script(EXP_IDLE, PREPARE_FLEET8, [B("未知界面", 500, 500)])
                with self.assertRaises(expected):
                    self.bot._round()
                self.assertIn("dispatch-unconfirmed", self.ctl.saved)

    def test_fleet_without_a_readable_timer_is_looked_at_again_soon(self):
        self.bot.exps = [self.exp]
        no_timer = without(EXP_RUNNING, "01:59:59") + [B("远征中…", 1619, 490)]
        for case, screens, state, expected in (
                ("已完成但没有按钮", [EXP_ZERO_DONE], "unknown", (120, 1)), ("没有倒计时", [no_timer], "running", (1200, 0)),
                ("只有一眼漏了倒计时", [no_timer, EXP_RUNNING], "running", (7199, 0))):
            with self.subTest(case=case):
                self.ctl.script(*screens)
                wait = self.bot._round()
                status = self.status("护航任务")
                self.assertEqual((status["state"], status["due_at"] is not None), (state, expected[0] == 7199))
                self.assertAlmostEqual(wait, expected[0], delta=1)
                self.assertEqual(self.bot.unresolved, expected[1])

    def test_row_misread_in_the_whole_picture_is_read_again_enlarged(self):
        """低分辨率截图上，整图会漏读「收获奖励」、认错倒计时；画面不变，隔多久重看都一样，要放大这一行才认得出。"""
        self.bot.exps = [self.exp]
        garbled = replace(EXP_RUNNING, "01:59:59", "てヤ：LO:t0")
        for case, whole, enlarged, then, clicks in (
                ("漏了按钮", EXP_ZERO_DONE, EXP_DONE, (RESULT, CONTINUE_DIALOG, EXP_RUNNING), ["收获奖励", "点击继续.", "确认"]),
                ("认错倒计时", garbled, EXP_RUNNING, (), [])):
            with self.subTest(case=case):
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.enlarged = enlarged
                self.ctl.script(whole, *then)
                self.assertAlmostEqual(self.bot._round(), 7199, delta=1)
                self.assertEqual((self.status("护航任务")["state"], self.bot.unresolved), ("running", 0))
                self.assertEqual(self.click_texts(), clicks)

    def test_row_is_only_enlarged_when_its_state_is_unclear(self):
        for screen, state, rereads in ((EXP_DONE, "done", []), (EXP_RUNNING, "running", []), (EXP_IDLE, "idle", []),
                                       (EXP_ZERO_DONE, "unknown", ["护航任务"])):
            with self.subTest(state=state):
                self.ctl.rereads.clear()
                self.ctl.set_screen(screen)
                self.assertEqual((self.bot.current_row(self.exp).state, self.ctl.rereads), (state, rereads))

    def test_fleet_without_a_timer_does_not_wait_for_the_others(self):
        """只有它读不出倒计时：不能等到别的舰队回港才再看，那可能是好几个小时以后。"""
        no_timer = without(EXP_RUNNING, "01:59:59") + [B("远征中…", 1619, 490), self.CH4_LISTED]
        self.ctl.script(no_timer, no_timer, CH4_RUNNING)
        self.assertEqual(self.bot._round(), bot_mod.NO_TIMER_RETRY_SECONDS)
        self.assertEqual(self.status("突破封锁线")["remaining"], 7199)

    def test_row_that_disappears_is_looked_for_again_soon(self):
        self.bot.exps = [self.exp]
        self.ctl.set_screen(EXP_DONE)
        self.bot.goto_expedition = self.bot.collect = lambda *_: None
        self.bot.select_chapter = lambda chapter: True
        self.bot.current_row = mock.Mock(side_effect=[self.done_row(EXP_DONE), None, None])
        self.assertEqual(self.bot._round(), 120)
        status = self.status("护航任务")
        self.assertEqual((status["state"], status["remaining"], status["due_at"]), ("unknown", None, None))

    def test_idle_setting_decides_who_has_priority_in_a_round(self):
        """设置了等空闲才让着用户；设为不等，或这一轮是用户自己点的，就不让。"""
        self.ctl.begin = self.ctl.end = lambda: None
        seen = []
        self.bot._round = lambda: seen.append(self.ctl.yield_to_user) or 600
        with mock.patch.object(bot_mod, "permissions", mock.MagicMock()), \
             mock.patch.object(bot_mod, "user_idle_seconds", return_value=45.0):
            for needed in (30, 0, 45):
                self.bot.idle_needed = needed
                self.assertEqual(self.bot.run_once(), 600)
            self.bot.idle_needed = 60
            with self.assertRaises(bot_mod.UserBusy):
                self.bot.run_once()
        self.assertEqual(seen, [True, False, True])

    def run_failing_round(self, error, **controller):
        vars(self.ctl).update(begin=lambda: None, end=lambda: None, **controller)
        self.bot._round = mock.Mock(side_effect=error)
        with mock.patch.object(bot_mod, "permissions", mock.MagicMock()), \
             mock.patch.object(bot_mod, "user_idle_seconds", return_value=0.0), \
             self.assertRaises(RuntimeError) as ctx:
            self.bot.run_once()
        return ctx.exception

    def test_unfinished_round_is_a_failure_only_if_nobody_touched_the_computer(self):
        """连续失败 5 次会停下来；用户一看到游戏跳出来就去抓鼠标，不能算在里面。"""
        for error in (bot_mod.ClickCancelled("光标未到达目标"), bot_mod.CaptureError("窗口位置或大小已变化"),
                      BotError("切换到 第八章 失败"), RuntimeError("目标应用没有进入前台。")):
            for touched, dry_run, postponed in ((True, False, True), (False, False, False), (True, True, False)):
                with self.subTest(error=str(error), touched=touched, dry_run=dry_run):
                    raised = self.run_failing_round(error, touched=touched, dry_run=dry_run)
                    if postponed:
                        self.assertIs(type(raised), bot_mod.UserBusy)
                    else:
                        self.assertIs(raised, error)
        for error in (SafetyStop("危险对话框"), TransientBlock("occluded", "被遮挡"), bot_mod.UserBusy("你正在操作游戏")):
            self.assertIs(self.run_failing_round(error, touched=True, dry_run=False), error)

    def test_waits_a_moment_before_deciding_who_moved_the_mouse(self):
        """程序刚动过鼠标时，看不出光标是谁挪开的。"""
        for since, wait in ((0.25, 0.75), (5.0, 0.0), (float("inf"), 0.0)):
            with self.subTest(since=since), mock.patch.object(bot_mod.inputs, "seconds_since_post", return_value=since):
                bot_mod.time.sleep.reset_mock()
                self.run_failing_round(bot_mod.ClickCancelled("光标未到达目标"), touched=True)
                bot_mod.time.sleep.assert_called_once_with(wait)

    def test_reason_is_cleared_once_the_fleet_is_out(self):
        self.bot.exps = [self.exp]
        self.bot._set_status(self.exp, "stuck", reason="没能出发")
        self.ctl.script(EXP_RUNNING)
        self.assertAlmostEqual(self.bot._round(), 7199, delta=1)
        self.assertEqual((self.status("护航任务")["state"], self.status("护航任务")["reason"]), ("running", ""))

    def test_return_time_is_counted_from_the_frame_that_showed_the_timer(self):
        """收取要十几秒，回港时间要从续派后看到倒计时的那一刻算起。"""
        self.bot.exps = [self.exp]
        now = [1000.0]
        look = self.ctl.look

        def slow_look(tag=None):
            now[0] += 5
            return look(tag)

        def interrupted(why):  # 只在第一次点「继续」时打断：用户自己点完，列表停在了别的章节
            if "点击继续" in why:
                raise bot_mod.UserBusy("游戏不在前台")

        for before_tap, screens in ((None, (EXP_DONE, RESULT, CONTINUE_DIALOG, EXP_RUNNING)),
                                    (interrupted, (EXP_DONE, RESULT, CH4_RUNNING, EXP_RUNNING))):
            with self.subTest(interrupted=before_tap is not None):
                now[0], self.ctl.before_tap = 1000.0, before_tap
                self.ctl.look = slow_look
                self.ctl.script(*screens)
                with mock.patch.object(bot_mod.time, "time", lambda: now[0]):
                    self.assertEqual(self.bot._round(), 7199)
                self.assertEqual(self.status("护航任务")["due_at"], 1000 + 4 * 5 + 7199)


class SelectChapterTests(FlowTestBase):
    def test_skips_click_when_target_chapter_rows_already_visible(self):
        boxes = chapter_screen(
            [("第一章", 229, 484), ("第四章", 167, 910)],
            [B("突破封锁线", 660, 476), B("远征中…", 1619, 490, 0.3),
             B("03:41:02", 1896, 497), B("X远征取消", 1887, 585, 0.3)],
        )
        screen = self.ctl.set_screen(boxes)
        self.assertEqual(screen.page, "expedition")
        self.assertIn("第四章", screen.chapters)

        result = self.bot.select_chapter("第四章")

        self.assertTrue(result)
        self.assertEqual(self.ctl.clicks, [])
        self.assertEqual(self.ctl.looked, 0)

    def test_scrolls_via_jump_chapter_to_chapter_eight(self):
        c1_to_5 = chapter_screen([
            ("第一章", 229, 484), ("第二章", 212, 631), ("第三章", 202, 773),
            ("第四章", 167, 910), ("第五章", 202, 1052),
        ])
        c4_to_8 = chapter_screen([
            ("第四章", 167, 700), ("第五章", 202, 800), ("第六章", 231, 900),
            ("第七章", 202, 1000), ("第八章", 202, 1100),
        ])
        c6_to_8_with_row = chapter_screen(
            [("第六章", 231, 700), ("第七章", 202, 800), ("第八章", 165, 900)],
            [B("特遣舰队巡航", 660, 476), B("需耗时", 1601, 488),
             B("00:45:00", 1893, 496), B("派遣舰队", 1899, 582)],
        )
        self.assertEqual(self.ctl.set_screen(c1_to_5).page, "expedition")
        self.ctl.script(c4_to_8, c6_to_8_with_row)

        result = self.bot.select_chapter("第八章")

        self.assertTrue(result)
        self.assertEqual(self.click_texts(), ["第五章", "第八章"])
        self.assertEqual(self.ctl.screen.page, "expedition")
        rows = parse_rows(self.ctl.boxes, ["特遣舰队巡航"], W, self.bot.done_words)
        self.assertEqual(rows["特遣舰队巡航"].state, "idle")

    def test_list_that_switches_slowly_or_is_misread_is_looked_at_again(self):
        """点了章节之后，列表过几秒才切过去，或者有一眼没认出来：等一会儿再看，不多点一次；一直不对才算切换失败。"""
        near = chapter_screen([("第六章", 231, 700), ("第七章", 202, 800), ("第八章", 202, 1186), ("第五章", 165, 910)])
        chosen = chapter_screen(
            [("第六章", 231, 700), ("第七章", 202, 800), ("第八章", 165, 900)],
            [B("特遣舰队巡航", 660, 476), B("需耗时", 1601, 488), B("00:45:00", 1893, 496), B("派遣舰队", 1899, 582)])
        far = chapter_screen([("第一章", 229, 484), ("第二章", 212, 631), ("第三章", 202, 773), ("第四章", 167, 910), ("第五章", 202, 1052)])
        halfway = chapter_screen([("第二章", 212, 484), ("第三章", 202, 631), ("第四章", 202, 773), ("第五章", 165, 910), ("第六章", 202, 1052)])
        flaw = [B("未知界面", 500, 500)]
        for case, start, screens, clicks, waits in (
                ("滚动两次", far, (halfway, near, chosen), ["第五章", "第六章", "第八章"], 0),  # 一步步来，中间不用干等
                ("有一眼认不出", near, (flaw, chosen), ["第八章"], 1), ("切得慢", near, (near, near, near, chosen), ["第八章"], 3),
                ("中途滚动列表时认不出", far, (flaw, near, chosen), ["第五章", "第八章"], 1),
                ("中途滚动得慢", far, (far, far, near, chosen), ["第五章", "第八章"], 2),
                ("第一次没点上", near, (*[near] * bot_mod.CHAPTER_LOOKS, chosen), ["第八章"] * 2, 3),
                ("一直认不出", near, (flaw,), ["第八章"], 3), ("一直切不过去", near, (near,), ["第八章"] * 2, 6)):
            with self.subTest(case=case):
                self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
                self.ctl.set_screen(start)
                self.ctl.script(*screens)
                with mock.patch.object(bot_mod.time, "sleep") as sleep:
                    if case.startswith("一直"):
                        with self.assertRaises(BotError):
                            self.bot.select_chapter("第八章")
                    else:
                        self.assertTrue(self.bot.select_chapter("第八章"))
                self.assertEqual((self.click_texts(), sleep.call_args_list), (clicks, [mock.call(1.5)] * waits))

    def test_selected_chapter_requires_left_position(self):
        boxes = chapter_screen(
            [("第一章", 202, 484), ("第四章", 229, 910)],
            [B("突破封锁线", 660, 476), B("远征中…", 1619, 490, 0.3),
             B("03:41:02", 1896, 497), B("X远征取消", 1887, 585, 0.3)],
        )
        self.assertEqual(self.ctl.set_screen(boxes).page, "expedition")
        # 目标章 x 不靠左或与其他章并列：即使任务行可见，也不能认为已选中
        self.assertFalse(self.bot._is_chapter_selected("第四章", ["突破封锁线"]))
        self.assertFalse(self.bot._is_chapter_selected("第四章", []))
        tied = chapter_screen(
            [("第一章", 202, 484), ("第四章", 202, 910)],
            [B("突破封锁线", 660, 476), B("远征中…", 1619, 490, 0.3),
             B("03:41:02", 1896, 497), B("X远征取消", 1887, 585, 0.3)],
        )
        self.ctl.set_screen(tied)
        self.assertFalse(self.bot._is_chapter_selected("第四章", ["突破封锁线"]))

    def test_real_failure_sample_distinguishes_selected_from_red_dot_chapter(self):
        boxes = chapter_screen(CHAPTER_FAIL_REAL)
        self.assertEqual(self.ctl.set_screen(boxes).page, "expedition")

        self.assertTrue(self.bot._is_chapter_selected("第五章", []))
        self.assertFalse(self.bot._is_chapter_selected("第四章", []))

    def test_select_chapter_switches_from_chapter_five_to_red_dot_chapter_four(self):
        initial = chapter_screen(CHAPTER_FAIL_REAL)
        switched = chapter_screen([
            ("第二章", 229, 484), ("第三章", 212, 631), ("第四章", 167, 910),
            ("第五章", 202, 1052), ("第六章", 202, 1186), ("第七章", 212, 1322),
        ], [B("突破封锁线", 660, 476), B("01:59:59", 1894, 496)])
        self.assertEqual(self.ctl.set_screen(initial).page, "expedition")
        self.ctl.script(switched)

        self.assertTrue(self.bot.select_chapter("第四章"))

        self.assertEqual(self.click_texts(), ["• 第四章"])
        self.assertEqual(self.ctl.looked, 1)
        self.assertTrue(self.bot._is_chapter_selected("第四章", []))

    def test_chapter_with_a_red_dot_is_clicked_on_its_text(self):
        """实测：红点在字左边约 80 像素外，文字框把它也包进去，中心偏左 40 像素；点在中间的空白处游戏不响应，
        十次里有三次要点两下。不带红点的二百多次里一次也没有。"""
        def click_points(text, x, w, scale=1.0):
            self.ctl = self.bot.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
            self.ctl.width = W * scale
            boxes = chapter_screen([item for item in CHAPTER_FAIL_REAL if "第四章" not in item[0]])
            for box in boxes:
                box.x, box.y = box.x * scale, box.y * scale
            label = bot_mod.TextBox(text, 0.5, x * scale, 774 * scale, w * scale, 40 * scale)
            self.ctl.boxes = boxes + [label]
            self.ctl.screen = classify(self.ctl.boxes, self.ctl.width)
            self.bot._tap_chapter("第四章", label, "章节 第四章")
            box = self.ctl.clicks[-1]["box"]
            self.assertEqual((box.text, box.y, box.h), (text, 774 * scale, 40 * scale))
            rng = bot_mod.human.random.Random(1)
            return [bot_mod.human.point_in_box(box.x, box.y, box.w, box.h, rng)[0] / scale for _ in range(500)]

        for scale in (1.0, 0.5):  # Retina 和普通屏幕
            for text, x, w in (("• 第四章", 162, 200), ("•第四章", 162, 200), ("第四章", 202, 120), ("•第四章", 202, 110)):
                with self.subTest(text=text, w=w, scale=scale):
                    points = click_points(text, x, w, scale)
                    self.assertGreater(min(points), 142)  # 文字从 142 到 262
                    self.assertLess(max(points), 262)
                    self.assertAlmostEqual(sum(points) / 500, 202, delta=6)
                    if w <= 120:  # 框里本来就只有文字：原样不动
                        box = self.ctl.clicks[-1]["box"]
                        self.assertEqual((box.x, box.w), (x * scale, w * scale))

    def test_tap_chapter_recheck_accepts_red_dot_jitter_and_blocks_drift_or_missing(self):
        def run_case(mutate):
            self.ctl = FakeController(shots_dir=Path(self._tmp.name) / "shots")
            self.bot.ctl = self.ctl
            initial = chapter_screen(CHAPTER_FAIL_REAL)
            self.assertEqual(self.ctl.set_screen(initial).page, "expedition")
            switched = chapter_screen([
                ("第二章", 229, 484), ("第三章", 212, 631), ("第四章", 167, 910),
                ("第五章", 202, 1052), ("第六章", 202, 1186), ("第七章", 212, 1322),
            ], [B("突破封锁线", 660, 476), B("01:59:59", 1894, 496)])
            self.ctl.script(switched)

            jitter = chapter_screen([
                ("第四章", x, y) if text == "• 第四章" else (text, x, y)
                for text, x, y in CHAPTER_FAIL_REAL
            ])
            drift = chapter_screen([
                (text, x, y + 0.05 * W) if text == "• 第四章" else (text, x, y)
                for text, x, y in CHAPTER_FAIL_REAL
            ])
            missing = chapter_screen([
                item for item in CHAPTER_FAIL_REAL if item[0] != "• 第四章"
            ])

            def before_tap(why):
                if "第四章" in why:
                    self.ctl.set_screen(mutate({
                        "jitter": jitter, "drift": drift, "missing": missing,
                    }))

            self.ctl.before_tap = before_tap
            return self.bot.select_chapter("第四章")

        with self.subTest(case="red_dot_jitter"):
            self.assertTrue(run_case(lambda screens: screens["jitter"]))
            self.assertEqual(self.click_texts(), ["第四章"])
            self.assertEqual(len(self.ctl.recheck_calls), 1)
            self.assertEqual(self.ctl.looked, 1)

        for case in ("drift", "missing"):
            with self.subTest(case=case):
                with self.assertRaises(BotError) as ctx:
                    run_case(lambda screens, case=case: screens[case])
                self.assertIn("画面变了", str(ctx.exception))
                self.assertEqual(self.click_texts(), [])
                self.assertEqual(len(self.ctl.recheck_calls), 1)
                self.assertEqual(self.ctl.looked, 0)

    def test_chapter_selected_color_false_is_not_selected_even_if_leftmost(self):
        self.assertEqual(
            self.ctl.set_screen(chapter_screen(CHAPTER_FAIL_REAL)).page, "expedition")
        color = mock.Mock(return_value=False)
        self.ctl.chapter_selected_color = color

        self.assertFalse(self.bot._is_chapter_selected("第五章", []))

        color.assert_called_once()
        self.assertEqual(color.call_args.args[0].text, "第五章")

    def test_after_confirm_look_error_is_looked_at_again_later(self):
        self.ctl.set_screen(EXP_DONE)
        row = self.done_row(EXP_DONE)
        self.ctl.script(RESULT, CONTINUE_DIALOG)
        orig_look = self.ctl.look
        calls = [0]

        def flaky_look(tag=None):
            calls[0] += 1
            if calls[0] <= 2:
                return orig_look(tag)
            raise BotError("截屏临时失败")

        self.ctl.look = flaky_look
        with mock.patch.object(bot_mod.time, "sleep", return_value=None):
            with self.assertRaises(BotError) as ctx:
                self.bot.collect(self.exp, row)
        self.assertIn("没能核对倒计时：截屏临时失败", str(ctx.exception))
        self.assertEqual(self.click_texts(), ["收获奖励", "点击继续.", "确认"])

    def test_select_chapter_returns_true_after_switching_to_selected_chapter(self):
        row = [B("突破封锁线", 660, 476), B("远征中…", 1619, 490, 0.3),
               B("03:41:02", 1896, 497), B("X远征取消", 1887, 585, 0.3)]
        initial = chapter_screen(
            [("第一章", 202, 484), ("第四章", 229, 910)], row)
        switched = chapter_screen(
            [("第一章", 229, 484), ("第四章", 167, 910)], row)
        self.assertEqual(self.ctl.set_screen(initial).page, "expedition")
        self.ctl.script(switched)

        self.assertTrue(self.bot.select_chapter("第四章"))

        self.assertEqual(self.click_texts(), ["第四章"])
        self.assertEqual(self.ctl.looked, 1)
        self.assertTrue(self.bot._is_chapter_selected("第四章", ["突破封锁线"]))

    def test_select_chapter_dry_run_returns_false_when_screen_not_switched(self):
        boxes = chapter_screen(
            [("第一章", 229, 484), ("第二章", 167, 631), ("第四章", 202, 773)],
            [B("护航任务", 645, 476), B("01:59:59", 1894, 496)],
        )
        self.assertEqual(self.ctl.set_screen(boxes).page, "expedition")
        self.ctl.dry_run = True

        self.assertFalse(self.bot.select_chapter("第四章"))

        self.assertEqual(self.click_texts(), ["第四章"])
        self.assertEqual(self.ctl.looked, 0)

    def test_round_dry_run_skips_target_chapter_after_unswitched_selection(self):
        boxes = chapter_screen(
            [("第一章", 229, 484), ("第二章", 167, 631), ("第四章", 202, 773)],
            [B("护航任务", 645, 476), B("01:59:59", 1894, 496)],
        )
        self.assertEqual(self.ctl.set_screen(boxes).page, "expedition")
        self.ctl.dry_run = True

        due = self.bot._round()

        self.assertIsNotNone(due)
        self.assertGreater(due, 7000)
        # dry_run 只记录章节点击但画面未切换：第四章与第八章都不应继续解析
        self.assertEqual(self.click_texts(), ["第四章", "第四章"])
        self.assertEqual(self.ctl.looked, 1)
        self.assertEqual(self.ctl.saved, [])
        status = {x["name"]: x for x in self.bot.status}
        self.assertEqual(status["护航任务"]["state"], "running")
        self.assertEqual(status["护航任务"]["remaining"], 7199)
        self.assertIsNone(status["突破封锁线"]["state"])  # 没看过，不是「未识别」
        self.assertIsNone(status["突破封锁线"]["due_at"])
        self.assertIsNone(status["特遣舰队巡航"]["state"])
        self.assertIsNone(status["特遣舰队巡航"]["due_at"])

    def test_stops_when_visible_chapters_do_not_advance(self):
        chapters = [
            ("第一章", 229, 484), ("第二章", 212, 631), ("第三章", 202, 773),
            ("第四章", 167, 910), ("第五章", 202, 1052),
        ]
        self.ctl.set_screen(chapter_screen(chapters))
        self.ctl.script(chapter_screen(chapters))

        with self.assertRaises(BotError) as ctx:
            self.bot.select_chapter("第八章")

        self.assertIn("第八章", str(ctx.exception))
        self.assertEqual(self.click_texts(), ["第五章"])
        self.assertIn("chapter-fail", self.ctl.saved)


if __name__ == "__main__":
    unittest.main()
