import re
import unittest
from dataclasses import dataclass
from pathlib import Path

from wsgr_bot import parse
from wsgr_bot.parse import (
    EXPEDITION_REWARDS,
    MAX_SINGLE_RESOURCE,
    chapter_number,
    classify,
    expected_expedition_resources,
    find_continue_confirm,
    find_result_continue,
    find_result_continue_candidates,
    parse_cn_int,
    parse_result_fleet,
    parse_result_fleets,
    parse_result_summary,
    parse_rows,
    parse_timer,
    resolve_result_summary,
)


@dataclass
class B:
    text: str
    x: float
    y: float
    conf: float = 1.0
    w: float = 50
    h: float = 20


W = 2102  # 实测窗口截图宽度

# 取自实际截图（第四章）的 OCR 结果
CH4 = [
    B("远征", 932, 122), B("出征", 394, 119), B("战役", 1204, 121),
    B("第一章", 229, 484), B("第二章", 212, 631), B("第三章", 202, 773),
    B("第四章", 167, 910), B("第五章", 202, 1052),
    B("突破封锁线", 660, 476), B("火力支援", 651, 712, 0.3),
    B("封锁航线", 649, 944), B("联合登陆行动", 680, 1177, 0.3),
    B("远征中…", 1619, 490, 0.3), B("03:41:02", 1896, 497), B("X远征取消", 1887, 585, 0.3),
    B("需耗时", 1601, 724), B("06:00:00", 1894, 730), B("派遣舰队", 1899, 817),
    B("需耗时", 1601, 957), B("12:00:00", 1896, 965), B("派遣舰队", 1899, 1052, 0.5),
    B("远征中…", 1619, 1193, 0.3), B("03:11:06", 1896, 1197), B("X远征取消", 1888, 1284, 0.3),
]

HOME = [B("战舰少女R", 231, 35), B("任务", 1492, 1572), B("船坞", 1729, 1572),
        B("出征", 2031, 1574)]


class PageNameTests(unittest.TestCase):
    def test_every_page_has_a_name_for_the_user(self):
        source = Path(parse.__file__).read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r'Screen\("(\w+)"', source)) - set(parse.PAGE_NAMES), set())


class ParseTests(unittest.TestCase):
    def test_timer(self):
        self.assertEqual(parse_timer("03:41:02"), 3 * 3600 + 41 * 60 + 2)
        self.assertEqual(parse_timer("12：00：00"), 43200)
        self.assertIsNone(parse_timer("+9:99:L0"))
        self.assertIsNone(parse_timer("x1"))

    def test_classify(self):
        self.assertEqual(classify(CH4, W).page, "expedition")
        self.assertIn("第四章", classify(CH4, W).chapters)
        self.assertEqual(classify(HOME, W).page, "home")
        self.assertEqual(classify([B("确定", 1000, 800)], W).page, "unknown")

    def test_rows(self):
        rows = parse_rows(CH4, ["突破封锁线", "火力支援", "联合登陆行动", "不存在"], W)
        self.assertEqual(rows["突破封锁线"].state, "running")
        self.assertEqual(rows["突破封锁线"].remaining, 3 * 3600 + 41 * 60 + 2)
        self.assertEqual(rows["联合登陆行动"].state, "running")
        self.assertEqual(rows["联合登陆行动"].remaining, 3 * 3600 + 11 * 60 + 6)
        self.assertEqual(rows["火力支援"].state, "idle")
        self.assertEqual(rows["火力支援"].button.y, 817)
        self.assertNotIn("不存在", rows)

    def test_done(self):
        rows = parse_rows(CH2_DONE, ["护航任务", "远航训练"], W)
        r = rows["护航任务"]
        self.assertEqual(r.state, "done")
        self.assertEqual(r.button.text, "收获奖励")
        self.assertEqual((r.button.x, r.button.y), (1902, 582))
        self.assertEqual(rows["远航训练"].state, "idle")


# 实测：第二章，护航任务刚派遣，OCR 漏掉了「远征中」「远征取消」，只读到倒计时
CH2_AFTER = [
    B("远征", 932, 122), B("出征", 394, 119), B("战役", 1204, 121),
    B("第一章", 231, 774), B("第二章", 165, 910), B("第三章", 231, 1052),
    B("护航任务", 651, 476), B("远航训练", 640, 709, 0.3), B("编队演习", 640, 942, 0.3),
    B("大规模编队演习", 700, 1176, 0.5),
    B("01:59:59", 1894, 496),
    B("需耗时", 1601, 724), B("00:45:00", 1894, 730), B("派遣舰队", 1899, 817),
    B("需耗时", 1601, 957), B("01:00:00", 1893, 963), B("派遣舰队", 1897, 1052),
]

# 实测：点「远征取消」后弹出的返航确认框（背景仍是远征页）
RECALL = CH2_AFTER + [B("确定返回港口？", 1056, 757, 0.5)]

PREPARE = [B("远征准备", 280, 130), B("5队", 235, 454), B("6队", 496, 454), B("7队", 752, 455),
           B("8队", 1014, 455), B("远征中", 214, 758), B("自动补给", 234, 1564), B("开始远征", 1838, 1564)]

# 实测：第二章完成页。状态标签「已完成」+ 00:00:00 + 黄色按钮「收获奖励」，
# 任务名下方有「奖励」「¥150」「3 175」等文字，不能当成下一行任务的标题。
CH2_DONE = [
    B("远征", 932, 122), B("出征", 394, 119), B("战役", 1204, 121),
    B("第一章", 229, 484), B("第二章", 212, 631), B("第三章", 202, 773),
    B("护航任务", 645, 476), B("奖励", 626, 598), B("¥150", 726, 600),
    B("3 175", 857, 601), B("已完成", 1601, 488), B("00:00:00", 1896, 496),
    B("收获奖励", 1902, 582),
    B("远航训练", 651, 710), B("需耗时", 1601, 724), B("00:45:00", 1893, 730),
    B("派遣舰队", 1899, 817),
]

# 实测：远征完成结算页
RESULT = [
    B("远征完成", 1053, 150), B("第八舰队", 428, 379), B("获得资源：", 1150, 450),
    B("远征大成功！", 1599, 771), B("点击继续.", 1945, 1360),
]

# 实测：在结算页上叠加的「继续远征」弹窗
CONTINUE_DIALOG = RESULT + [
    B("继续远征》>", 750, 599), B("是否使用该编队继续远征", 1056, 802),
    B("确认", 810, 1011), B("取消", 1298, 1009),
]

# 实测顶号画面：
# 背景为第二章已完成列表，中央叠加「您的账号已经在别的设备上登录」与「确定」。
DISCONNECT_OVERLAY = [
    B("您的账号已经在别的设备上登录", 1052, 700),
    B("确定", 1052, 860),
]
DISCONNECTED_SCREEN = CH2_DONE + DISCONNECT_OVERLAY


def without(boxes, text):
    return [b for b in boxes if b.text != text]


def replace(boxes, text, new_text, x=None, y=None):
    out = []
    for b in boxes:
        if b.text == text:
            out.append(B(new_text, b.x if x is None else x, b.y if y is None else y,
                         b.conf, b.w, b.h))
        else:
            out.append(b)
    return out


class RealScreenTests(unittest.TestCase):
    def test_running_without_label(self):
        r = parse_rows(CH2_AFTER, ["护航任务"], W)["护航任务"]
        self.assertEqual(r.state, "running")
        self.assertEqual(r.remaining, 7199)
        self.assertIsNone(r.button)

    def test_neighbours_do_not_share_button(self):
        rows = parse_rows(CH2_AFTER, ["护航任务", "远航训练", "编队演习"], W)
        self.assertEqual(rows["远航训练"].button.y, 817)
        self.assertEqual(rows["编队演习"].button.y, 1052)
        self.assertIsNone(rows["护航任务"].button)

    def test_recall_dialog_is_danger(self):
        self.assertEqual(classify(RECALL, W).page, "danger")

    def test_prepare_page(self):
        self.assertEqual(classify(PREPARE, W).page, "prepare")

    def test_running_row_never_exposes_cancel(self):
        boxes = CH4 + [B("远征完成", 1890, 560)]  # 假如 OCR 在运行行里误读出完成字样
        r = parse_rows(boxes, ["突破封锁线"], W)["突破封锁线"]
        self.assertEqual(r.state, "running")
        self.assertIsNone(r.button)

    def test_danger_words(self):
        from wsgr_bot.parse import is_danger
        for t in ("X远征取消", "取 消", "确定返回港口？", "购买"):
            self.assertTrue(is_danger(t), t)
        for t in ("派遣舰队", "开始远征", "8队", "第二章"):
            self.assertFalse(is_danger(t), t)


class Chapter2DoneTests(unittest.TestCase):
    def test_done_page_is_expedition(self):
        s = classify(CH2_DONE, W)
        self.assertEqual(s.page, "expedition")
        for ch in ("第一章", "第二章", "第三章"):
            self.assertIn(ch, s.chapters)

    def test_done_row_uses_harvest_button_not_status(self):
        rows = parse_rows(CH2_DONE, ["护航任务", "远航训练"], W)
        r = rows["护航任务"]
        self.assertEqual(r.state, "done")
        self.assertIsNotNone(r.button)
        self.assertEqual(r.button.text, "收获奖励")
        self.assertNotEqual(r.button.text, "已完成")
        self.assertEqual((r.button.x, r.button.y), (1902, 582))
        # 「奖励」「¥150」「3 175」不能截断本行，否则按钮会落入下一行或被漏掉
        neighbour = rows["远航训练"]
        self.assertEqual(neighbour.state, "idle")
        self.assertEqual(neighbour.button.text, "派遣舰队")
        self.assertEqual(neighbour.button.y, 817)

    def test_done_words_never_click_status_label(self):
        word_lists = [
            ("远征完成", "已完成", "收获", "领取"),
            ("已完成",),
            ("远征完成", "已完成"),
        ]
        for words in word_lists:
            with self.subTest(done_words=words):
                r = parse_rows(CH2_DONE, ["护航任务"], W, words)["护航任务"]
                self.assertEqual(r.state, "done")
                self.assertIsNotNone(r.button)
                self.assertEqual(r.button.text, "收获奖励")
                self.assertNotIn(r.button.text, ("已完成", "远征完成"))

    def test_only_status_and_zero_timer_without_harvest_is_unknown(self):
        boxes = without(CH2_DONE, "收获奖励")
        r = parse_rows(boxes, ["护航任务"], W)["护航任务"]
        self.assertEqual(r.state, "unknown")
        self.assertIsNone(r.button)
        self.assertNotEqual(r.state, "running")
        self.assertIsNone(r.remaining)

    def test_row_spacing_reward_label_with_two_chinese_chars_does_not_truncate_button(self):
        # 「获得150」在本行奖励栏里含两个汉字，不能当成下一行标题，
        # 否则行底会截到按钮上方，漏掉「收获奖励」。行距保护要求下一行标题 > nb.y+0.08W。
        boxes = [
            B("护航任务", 645, 476),
            B("获得150", 660, 598),
            B("成功", 700, 600),
            B("已完成", 1601, 488), B("00:00:00", 1896, 496),
            B("收获奖励", 1902, 582),
            B("远航训练", 651, 710), B("需耗时", 1601, 724),
            B("00:45:00", 1893, 730), B("派遣舰队", 1899, 817),
        ]
        rows = parse_rows(boxes, ["护航任务", "远航训练"], W)
        self.assertEqual(rows["护航任务"].state, "done")
        self.assertIsNotNone(rows["护航任务"].button)
        self.assertEqual(rows["护航任务"].button.text, "收获奖励")
        self.assertEqual(rows["护航任务"].button.y, 582)
        self.assertEqual(rows["远航训练"].state, "idle")
        self.assertEqual(rows["远航训练"].button.text, "派遣舰队")
        self.assertEqual(rows["远航训练"].button.y, 817)

    def test_zero_timer_with_running_label_or_cancel_is_always_unknown(self):
        base = without(CH2_DONE, "收获奖励")
        variants = {
            "running_label": base + [B("远征中…", 1619, 520, 0.3)],
            "cancel": base + [B("X远征取消", 1887, 585, 0.3)],
            "both": base + [B("远征中…", 1619, 520, 0.3),
                            B("X远征取消", 1887, 585, 0.3)],
            "harvest_with_running": CH2_DONE + [B("远征中…", 1619, 520, 0.3)],
        }
        for label, boxes in variants.items():
            with self.subTest(label=label):
                r = parse_rows(boxes, ["护航任务"], W)["护航任务"]
                self.assertEqual(r.state, "unknown")
                self.assertIsNone(r.button)
                self.assertIsNone(r.remaining)

    def test_done_button_requires_exact_alias(self):
        # 配置里只写「收获」时，精确别名扩展应匹配「收获奖励」
        r = parse_rows(CH2_DONE, ["护航任务"], W, ("收获",))["护航任务"]
        self.assertEqual(r.state, "done")
        self.assertEqual(r.button.text, "收获奖励")

        # 任意包含「收获」的子串（如「额外收获」）不能误匹配
        extra = replace(CH2_DONE, "收获奖励", "额外收获")
        for words in (("收获",), ("收获奖励",), ("收获奖励", "收获", "领取")):
            with self.subTest(done_words=words):
                r = parse_rows(extra, ["护航任务"], W, words)["护航任务"]
                self.assertEqual(r.state, "unknown")
                self.assertIsNone(r.button)

        # 精确别名不是双向模糊匹配：只配置「收获奖励」时不应点「收获」
        short = replace(CH2_DONE, "收获奖励", "收获")
        r = parse_rows(short, ["护航任务"], W, ("收获奖励",))["护航任务"]
        self.assertEqual(r.state, "unknown")
        self.assertIsNone(r.button)


class ResultPageTests(unittest.TestCase):
    def test_result_classify_and_fleet(self):
        self.assertEqual(classify(RESULT, W).page, "result")
        self.assertEqual(parse_result_fleet(RESULT), 8)

    def test_parse_result_fleets_distinguishes_missing_and_conflict(self):
        self.assertEqual(parse_result_fleets(RESULT), {8})
        self.assertEqual(parse_result_fleets(CONTINUE_DIALOG), {8})
        missing = without(RESULT, "第八舰队")
        self.assertEqual(parse_result_fleets(missing), set())
        self.assertIsNone(parse_result_fleet(missing))
        conflict = RESULT + [B("第七舰队", 800, 380)]
        self.assertEqual(parse_result_fleets(conflict), {7, 8})
        self.assertIsNone(parse_result_fleet(conflict))
        # 同一文本框里含多个舰队号也必须全部提取并识别冲突
        same_box_conflict = [B("第八舰队 第七舰队", 428, 379)]
        self.assertEqual(parse_result_fleets(same_box_conflict), {7, 8})
        self.assertIsNone(parse_result_fleet(same_box_conflict))

    def test_find_result_continue_bottom_right(self):
        box = find_result_continue(RESULT, W)
        self.assertIsNotNone(box)
        self.assertEqual(box.text, "点击继续.")
        self.assertEqual((box.x, box.y), (1945, 1360))

    def test_find_result_continue_rejects_wrong_place_or_multiple(self):
        # 不在右下角
        for x, y in ((1053, 800), (1945, 300), (1000, 1360), (1945, 900)):
            with self.subTest(pos=(x, y)):
                boxes = replace(RESULT, "点击继续.", "点击继续.", x=x, y=y)
                self.assertIsNone(find_result_continue(boxes, W))
        # 多个候选
        dup = RESULT + [B("点击继续...", 1800, 1300)]
        self.assertIsNone(find_result_continue(dup, W))
        # 缺失
        self.assertIsNone(find_result_continue(without(RESULT, "点击继续."), W))

    def test_find_result_continue_candidates_returns_all_valid_candidates(self):
        cands = find_result_continue_candidates(RESULT, W)
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0].text, "点击继续.")
        self.assertEqual((cands[0].x, cands[0].y), (1945, 1360))
        dup = RESULT + [B("点击继续...", 1800, 1300)]
        self.assertEqual(len(find_result_continue_candidates(dup, W)), 2)
        self.assertEqual(find_result_continue_candidates(without(RESULT, "点击继续."), W), [])
        # 落在右下角但含危险词的框不算候选
        dangerous = replace(RESULT, "点击继续.", "取消 点击继续")
        self.assertEqual(find_result_continue_candidates(dangerous, W), [])


class ContinueDialogTests(unittest.TestCase):
    def test_dialog_wins_over_result_background(self):
        self.assertEqual(classify(RESULT, W).page, "result")
        self.assertEqual(classify(CONTINUE_DIALOG, W).page, "continue_dialog")

    def test_danger_wins_over_continue_dialog(self):
        for danger in (B("确定返回港口？", 1056, 757), B("购买", 500, 500)):
            with self.subTest(text=danger.text):
                self.assertEqual(classify(CONTINUE_DIALOG + [danger], W).page, "danger")

    def test_dialog_fleet_and_confirm(self):
        self.assertEqual(parse_result_fleet(CONTINUE_DIALOG), 8)
        confirm = find_continue_confirm(CONTINUE_DIALOG, W)
        self.assertIsNotNone(confirm)
        self.assertEqual(confirm.text, "确认")
        self.assertEqual((confirm.x, confirm.y), (810, 1011))
        cancel = [b for b in CONTINUE_DIALOG if b.text == "取消"][0]
        self.assertIsNot(confirm, cancel)

    def test_confirm_must_be_unique(self):
        dup = CONTINUE_DIALOG + [B("确认", 950, 1050)]
        self.assertIsNone(find_continue_confirm(dup, W))

    def test_confirm_out_of_bounds_is_none(self):
        for x, y in ((1298, 1009), (810, 300), (1600, 1011), (810, 1400)):
            with self.subTest(pos=(x, y)):
                boxes = replace(CONTINUE_DIALOG, "确认", "确认", x=x, y=y)
                self.assertIsNone(find_continue_confirm(boxes, W))
        # 只有右侧「取消」时绝不返回它
        no_confirm = without(CONTINUE_DIALOG, "确认")
        self.assertIsNone(find_continue_confirm(no_confirm, W))

    def test_result_overlay_with_title_hint_or_center_confirm_cancel_is_unknown(self):
        overlay_title = RESULT + [B("继续远征》>", 750, 599)]
        self.assertEqual(classify(overlay_title, W).page, "unknown")

        for confirm_text in ("确认", "确定"):
            with self.subTest(confirm=confirm_text):
                overlay_buttons = RESULT + [B(confirm_text, 810, 1011),
                                            B("取消", 1298, 1009)]
                self.assertEqual(classify(overlay_buttons, W).page, "unknown")

        # 中央弹窗区域即使只识别出单个确认/确定/取消，也必须拦为 unknown 防止误点背景
        for single in ("确认", "确定", "取消"):
            with self.subTest(single=single):
                self.assertEqual(classify(RESULT + [B(single, 810, 1011)], W).page, "unknown")
        # 按钮落在中央弹窗区之外时，仍是正常结算页
        outside = RESULT + [B("确认", 100, 500), B("取消", 2000, 500)]
        self.assertEqual(classify(outside, W).page, "result")

    def test_conflicting_timers_in_same_row_returns_unknown(self):
        boxes = CH2_AFTER + [B("00:30:00", 1850, 500)]
        r = parse_rows(boxes, ["护航任务"], W)["护航任务"]
        self.assertEqual(r.state, "unknown")
        self.assertIsNone(r.button)
        self.assertIsNone(r.remaining)


class DisconnectedTests(unittest.TestCase):
    """实测顶号/断线弹窗。"""

    def test_real_relogin_overlay_on_chapter_done_page_is_disconnected(self):
        self.assertEqual(classify(CH2_DONE, W).page, "expedition")
        self.assertEqual(classify(DISCONNECTED_SCREEN, W).page, "disconnected")

    def test_disconnected_wins_over_background_pages(self):
        cases = {
            "expedition": CH2_DONE,
            "result": RESULT,
            "continue_dialog": CONTINUE_DIALOG,
        }
        for label, background in cases.items():
            with self.subTest(background=label):
                self.assertNotEqual(classify(background, W).page, "disconnected")
                self.assertEqual(
                    classify(background + DISCONNECT_OVERLAY, W).page,
                    "disconnected")

    def test_danger_dialog_still_wins_over_disconnected(self):
        for danger in (B("确定返回港口？", 1056, 757), B("购买", 500, 500)):
            with self.subTest(text=danger.text):
                boxes = DISCONNECTED_SCREEN + [danger]
                self.assertEqual(classify(boxes, W).page, "danger")

    def test_disconnect_words_are_recognized(self):
        words = (
            "别的设备上登录",
            "其他设备登录",
            "异地登录",
            "重新登录",
            "连接已断开",
            "网络异常",
        )
        for word in words:
            with self.subTest(word=word):
                boxes = CH2_DONE + [
                    B(f"提示：{word}", 1052, 700),
                    B("确定", 1052, 860),
                ]
                self.assertEqual(classify(boxes, W).page, "disconnected")


    def test_reconnecting_is_told_apart_from_dialogs_that_need_the_user(self):
        notice = B("正在重新连接服务器…", 1052, 700)
        for label, boxes, page in (
                ("列表还看得见", CH2_DONE + [notice], "reconnecting"),
                ("盖在结算画面上", RESULT + [notice], "reconnecting"),
                ("要用户点的断线弹窗", CH2_DONE + [B("连接已断开，是否重新连接", 1052, 700)], "disconnected"),
                ("危险对话框", CH2_DONE + [notice, B("确定返回港口？", 1056, 757)], "danger")):
            with self.subTest(label):
                self.assertEqual(classify(boxes, W).page, page)


class ChapterPrefixAndRegionTests(unittest.TestCase):
    """左侧章节列表的红点前缀兼容与误识别防护。"""

    def test_chapter_with_red_dot_symbol_prefix_is_extracted(self):
        cases = {
            "• 第四章": "第四章",
            "● 第四章": "第四章",
            "o第四章": "第四章",
            "·第二章": "第二章",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                boxes = [
                    B("远征", 932, 122), B("出征", 394, 119), B("战役", 1204, 121),
                    B("第一章", 229, 484), B(text, 162, 774),
                    B("00:45:00", 1893, 730),
                ]
                screen = classify(boxes, W)
                self.assertEqual(screen.page, "expedition")
                self.assertIn(expected, screen.chapters)
                self.assertEqual(screen.chapters[expected].text, text)

    def test_chapter_with_chinese_prefix_is_not_recognized(self):
        boxes = [
            B("远征", 932, 122), B("出征", 394, 119), B("战役", 1204, 121),
            B("第一章", 229, 484), B("第二章", 212, 631),
            B("完成第四章", 162, 774),
            B("00:45:00", 1893, 730),
        ]
        screen = classify(boxes, W)
        self.assertEqual(screen.page, "expedition")
        self.assertEqual(set(screen.chapters), {"第一章", "第二章"})
        self.assertNotIn("第四章", screen.chapters)

    def test_chapter_outside_left_column_is_not_recognized(self):
        positions = {
            "x_at_0.25W": (0.25 * W, 774),
            "x_beyond_0.25W": (0.30 * W, 774),
            "y_at_0.18W": (162, 0.18 * W),
            "y_above_0.18W": (162, 0.10 * W),
            "y_at_0.70W": (162, 0.70 * W),
            "y_below_0.70W": (162, 0.75 * W),
        }
        for label, (x, y) in positions.items():
            with self.subTest(label=label):
                boxes = [
                    B("远征", 932, 122), B("出征", 394, 119), B("战役", 1204, 121),
                    B("第一章", 229, 484), B("第二章", 212, 631),
                    B("第四章", x, y),
                    B("00:45:00", 1893, 730),
                ]
                screen = classify(boxes, W)
                self.assertEqual(screen.page, "expedition")
                self.assertEqual(set(screen.chapters), {"第一章", "第二章"})
                self.assertNotIn("第四章", screen.chapters)

    def test_duplicate_chapter_name_is_rejected(self):
        boxes = [
            B("远征", 932, 122), B("出征", 394, 119), B("战役", 1204, 121),
            B("第一章", 229, 484), B("第二章", 212, 631),
            B("• 第四章", 162, 774), B("第四章", 202, 774),
            B("00:45:00", 1893, 730),
        ]
        screen = classify(boxes, W)
        self.assertEqual(screen.page, "expedition")
        self.assertNotIn("第四章", screen.chapters)


class ResultSummaryTests(unittest.TestCase):
    """结算页结果与获得资源解析（实测 W=2102：获得资源 (1150,450)，数字 x≈1234, y≈530/585/640/695）。"""

    RES = [B("+120", 1234, 530), B("+80", 1234, 585), B("60", 1234, 640), B("+35", 1234, 695)]

    def test_real_layout_great_success_with_resources(self):
        s = parse_result_summary(RESULT + self.RES, W)
        self.assertEqual(s["outcome"], "great_success")
        self.assertEqual(s["resources"], {"fuel": 120, "ammo": 80, "steel": 60, "bauxite": 35})

    def test_resource_order_follows_y_not_input_order(self):
        shuffled = [self.RES[2], self.RES[0], self.RES[3], self.RES[1]]
        s = parse_result_summary(RESULT + shuffled, W)
        self.assertEqual(s["resources"], {"fuel": 120, "ammo": 80, "steel": 60, "bauxite": 35})

    def test_outcomes(self):
        base = without(RESULT, "远征大成功！")
        cases = {
            "great_success": base + [B("远征大成功！", 1599, 771)],
            "success": base + [B("远征成功！", 1599, 771)],
            "fail": base + [B("远征失败", 1599, 771)],
            "unknown": base,
        }
        for expected, boxes in cases.items():
            with self.subTest(outcome=expected):
                self.assertEqual(parse_result_summary(boxes, W)["outcome"], expected)

    def test_great_success_wins_over_other_words(self):
        boxes = RESULT + [B("远征成功", 1599, 820)]
        self.assertEqual(parse_result_summary(boxes, W)["outcome"], "great_success")
        boxes = without(RESULT, "远征大成功！") + [B("远征失败", 1599, 771), B("远征成功", 1599, 820)]
        self.assertEqual(parse_result_summary(boxes, W)["outcome"], "fail")

    def test_missing_or_extra_resource_numbers_return_none(self):
        variants = {
            "five": RESULT + self.RES + [B("+10", 1234, 750)],
            "no_anchor": without(RESULT, "获得资源：") + self.RES,
            "duplicate_anchor": RESULT + [B("获得资源", 1150, 500)] + self.RES,
            "non_numeric": RESULT + [
                B("+3S", 1234, 530), B("+4S", 1234, 585),
                B("+5S", 1234, 640), B("+3S", 1234, 695),
            ],
            "too_close": RESULT + self.RES[:3] + [B("+35", 1234, 645)],
            "nothing": RESULT,
        }
        for label, boxes in variants.items():
            with self.subTest(case=label):
                s = parse_result_summary(boxes, W)
                self.assertIsNone(s["resources"])
                self.assertEqual(s["outcome"], "great_success")

    def test_four_resources_tolerate_small_vertical_shift(self):
        shifted = [B(b.text, b.x, b.y + 10) for b in self.RES]
        s = parse_result_summary(RESULT + shifted, W)
        self.assertEqual(s["resources"], {"fuel": 120, "ammo": 80, "steel": 60, "bauxite": 35})

    def test_partial_resources_use_fixed_slots(self):
        # 「航空援护」：油 90 弹 120，钢/铝为 0 被 OCR 漏读
        s = parse_result_summary(
            RESULT + [B("90", 1234, 530), B("120", 1234, 585)], W)
        self.assertEqual(s["resources"], {"fuel": 90, "ammo": 120, "steel": 0, "bauxite": 0})

        # 单铝远征：只有槽位 3 被识别
        s = parse_result_summary(RESULT + [B("270", 1234, 695)], W)
        self.assertEqual(s["resources"], {"fuel": 0, "ammo": 0, "steel": 0, "bauxite": 270})

        # 仅识别到油 + 钢（槽位 0 和 2）
        s = parse_result_summary(
            RESULT + [B("+90", 1234, 530), B("60", 1234, 640)], W)
        self.assertEqual(s["resources"], {"fuel": 90, "ammo": 0, "steel": 60, "bauxite": 0})

        # 输入顺序打乱也按纵坐标映射槽位
        s = parse_result_summary(
            RESULT + [B("60", 1234, 640), B("90", 1234, 530)], W)
        self.assertEqual(s["resources"], {"fuel": 90, "ammo": 0, "steel": 60, "bauxite": 0})

    def test_partial_resources_reject_noise_and_conflict(self):
        # 单个框偏离所有槽位超过 0.012W
        off_slot = RESULT + [B("90", 1234, 558)]
        self.assertIsNone(parse_result_summary(off_slot, W)["resources"])

        # 两个框挤在同一槽位
        same_slot = RESULT + [B("90", 1234, 530), B("120", 1234, 535)]
        self.assertIsNone(parse_result_summary(same_slot, W)["resources"])

        # 一个有效槽位加一个噪声框，整体返回 None
        mixed = RESULT + [B("90", 1234, 530), B("60", 1234, 668)]
        self.assertIsNone(parse_result_summary(mixed, W)["resources"])

    def test_resources_outside_candidate_region_are_ignored(self):
        # x 超出列范围：不参与匹配，剩余槽位补 0
        out_of_column = RESULT + self.RES[:3] + [B("+35", 1600, 695)]
        self.assertEqual(
            parse_result_summary(out_of_column, W)["resources"],
            {"fuel": 120, "ammo": 80, "steel": 60, "bauxite": 0})

        # y 在锚点上方：不参与匹配，槽位 0 补 0
        above_anchor = RESULT + self.RES[1:] + [B("+120", 1234, 440)]
        self.assertEqual(
            parse_result_summary(above_anchor, W)["resources"],
            {"fuel": 0, "ammo": 80, "steel": 60, "bauxite": 35})

    def test_empty_boxes_never_raise(self):
        self.assertEqual(parse_result_summary([], W), {"outcome": "unknown", "resources": None})

    def test_numbers_with_spaces_and_zero(self):
        res = [B("+ 1200", 1234, 530), B("0", 1234, 585), B("+0", 1234, 640), B("2500", 1234, 695)]
        s = parse_result_summary(RESULT + res, W)
        self.assertEqual(s["resources"], {"fuel": 1200, "ammo": 0, "steel": 0, "bauxite": 2500})

    def test_rejects_icon_merged_absurd_resource_number(self):
        # 实测 1x 截图下弹药图标 "32" 与 "900" 粘连成 "32900"，超过 MAX_SINGLE_RESOURCE 必须拒收
        merged = RESULT + [B("32900", 1234, 585)]
        self.assertIsNone(parse_result_summary(merged, W)["resources"])
        merged_four = RESULT + [
            B("1050", 1234, 530), B("32900", 1234, 585), B("0", 1234, 640), B("0", 1234, 695),
        ]
        self.assertIsNone(parse_result_summary(merged_four, W)["resources"])
        self.assertGreater(32900, MAX_SINGLE_RESOURCE)

    def test_rejects_icon_column_box_too_close_to_anchor_x(self):
        # 图标位于 anchor.x 附近（x=1165），不应被当成数字列
        icon_col = RESULT + [B("32", 1165, 585), B("90", 1234, 530)]
        self.assertEqual(
            parse_result_summary(icon_col, W)["resources"],
            {"fuel": 90, "ammo": 0, "steel": 0, "bauxite": 0},
        )

    def test_expected_and_resolved_rewards_for_known_expeditions(self):
        self.assertIn("特遣舰队巡航", EXPEDITION_REWARDS)
        self.assertEqual(
            expected_expedition_resources("特遣舰队巡航", "great_success"),
            {"fuel": 1050, "ammo": 900, "steel": 0, "bauxite": 0},
        )
        self.assertEqual(
            expected_expedition_resources("护航任务", "great_success"),
            {"fuel": 225, "ammo": 263, "steel": 30, "bauxite": 30},
        )
        self.assertEqual(
            expected_expedition_resources("护航任务", "success"),
            {"fuel": 150, "ammo": 175, "steel": 20, "bauxite": 20},
        )
        self.assertEqual(
            expected_expedition_resources("航空援护", "great_success"),
            {"fuel": 90, "ammo": 120, "steel": 0, "bauxite": 0},
        )
        self.assertEqual(
            expected_expedition_resources("突破封锁线", "great_success"),
            {"fuel": 360, "ammo": 450, "steel": 0, "bauxite": 0},
        )
        self.assertEqual(
            expected_expedition_resources("未知远征", "fail"),
            {"fuel": 0, "ammo": 0, "steel": 0, "bauxite": 0},
        )
        self.assertIsNone(expected_expedition_resources("未知远征", "great_success"))
        # 已知远征即使 OCR 漏读或粘连，resolve_result_summary 也输出精确值
        fixed = resolve_result_summary(
            {"outcome": "great_success", "resources": {"fuel": 0, "ammo": 32900, "steel": 0, "bauxite": 0}},
            "特遣舰队巡航",
        )
        self.assertEqual(fixed["resources"], {"fuel": 1050, "ammo": 900, "steel": 0, "bauxite": 0})
        # 未知远征则沿用 OCR 解析结果
        ocr = {"outcome": "great_success", "resources": {"fuel": 120, "ammo": 80, "steel": 0, "bauxite": 35}}
        self.assertEqual(resolve_result_summary(ocr, "自定义未知远征"), ocr)


class NumberParsingTests(unittest.TestCase):
    def test_chapter_number_chinese(self):
        expected = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十"]
        for i, cn in enumerate(expected, start=1):
            with self.subTest(chapter=cn):
                self.assertEqual(chapter_number(f"第{cn}章"), i)
        self.assertEqual(chapter_number("第十一章"), 11)
        self.assertEqual(chapter_number("第十二章"), 12)
        self.assertEqual(chapter_number("第二十章"), 20)

    def test_chapter_number_arabic_and_spaces(self):
        self.assertEqual(chapter_number("第1章"), 1)
        self.assertEqual(chapter_number("第8章"), 8)
        self.assertEqual(chapter_number("第12章"), 12)
        self.assertEqual(chapter_number("第 8 章"), 8)

    def test_chapter_number_invalid(self):
        for text in ("", "序章", "abc", "第章", "第零章", "第百章", "第十foo章", "第10"):
            with self.subTest(text=text):
                self.assertIsNone(chapter_number(text))

    def test_parse_cn_int_valid(self):
        cases = {
            "一": 1, "九": 9, "十": 10, "十一": 11, "十二": 12, "十九": 19,
            "二十": 20, "二十一": 21, "二十三": 23, "十十": None,
            "0": 0, "8": 8, "12": 12, "99": 99,
        }
        for text, value in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_cn_int(text), value)

    def test_parse_cn_int_invalid(self):
        for text in ("", "   ", "零", "百", "十零", "二五", "abc", "12a", "十一二"):
            with self.subTest(text=text):
                self.assertIsNone(parse_cn_int(text))


if __name__ == "__main__":
    unittest.main()
