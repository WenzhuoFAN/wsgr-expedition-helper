"""出征的离线测试：认画面，以及看着画面打完一趟。游戏、窗口、鼠标和时钟都是假的。

字和位置都来自真实截图；只有「选择战况」、迂回和大部分提示是按公开资料里的按钮文字拼成的。
"""
import threading
import time
import types
import unittest
from dataclasses import replace
from unittest import mock

from wsgr_bot.parse import classify
from wsgr_bot.sortie import CONTINUE_SPOT, DEPART, cannot_play, complete_pages, read_scene, unread_formations

from tests import test_recorder as base

recorder_mod, tap, Recording, Step = base.recorder_mod, base.tap, base.Recording, base.Step
W = 1051.0


def B(text, x, y):
    return types.SimpleNamespace(text=text, conf=1.0, x=x * W, y=y * W, w=0.06 * W, h=0.025 * W)


def page(*texts):
    return [B(*text) for text in texts]


TABS = (("演习", .32, .06), ("远征", .44, .06), ("战役", .57, .06), ("决战", .70, .06))
MAP = page(("战舰少女R", .11, .02), *TABS, ("第八章", .09, .37), ("第九章 餡", .09, .43), ("第十章", .09, .50),
           ("ど 130/500", .93, .06), ("9-5/南大洋群岛", .82, .24), ("已通关", .88, .28))
RIVALS = page(("出征", .20, .06), *TABS, ("挑战", .85, .25), ("挑战", .85, .37), ("战术胜利", .85, .49))  # 演习那一栏
FLEET = page(("出征准备", .13, .06), ("1队", .11, .22), ("LV.90", .07, .45), ("南京", .10, .48), ("综合战力", .18, .57),
             ("快速补给", .31, .57), ("快速修理", .44, .57), ("自动补给", .11, .74), ("开始出征", .88, .74))
RESULT = page(("LV.122", .18, .05), ("南京", .10, .22), ("MVP", .09, .26), ("LV.90", .31, .22), ("战斗结果", .50, .08),
              ("S", .68, .36), ("胜利！", .68, .47), ("点击继续.", .93, .74))
HURT = page(*((b.text, b.x / W, b.y / W) for b in RESULT), ("大破", .09, .57))
TITLE = ("9-5|南大洋群岛", .54, .06)  # 出征之后，这一行一直在，别的画面只是盖在上面
SAILING = page(TITLE, ("D", .55, .19), ("F", .58, .45), ("发现敌踪！", .50, .59), ("预测索敌成功率", .84, .56), ("100%", .84, .61))
ENEMY = page(TITLE, ("敌方-棉形", .11, .08), ("雷巡", .06, .30), ("雷修", .36, .39), ("战术迁回", .5, .735), ("撤退", .74, .74),
             ("开始战斗", .90, .75))
FORMATION = page(TITLE, ("选择阵型", .94, .18), ("南京", .09, .43), ("犯了错就只会跑，既不道歉也不承认，谁教你的！", .23, .45),
                 ("适合炮击战的阵型，能发挥最大的炮击威力。", .78, .24), ("单纵阵/", .93, .27), ("注重回避的阵型，能更好的回避炮击和鱼雷。", .77, .33),
                 ("复纵阵/", .93, .37), ("轮型阵/", .93, .46), ("様形阵」", .93, .56), ("单横阵", .93, .65))
BATTLE = page(("复纵阵 同航战", .08, .06), ("15/15", .12, .34), ("91/92", .19, .22), ("首轮炮击》", .51, .06), ("同航战", .88, .06),
              ("柫形阵", .95, .06), ("CA L 88/88", .88, .34))
SLIDING = page(("战舰少女R", .11, .02), ("星座", .04, .43), ("不要放跑任何一个敌人！…她，在看着吗？", .16, .45), ("选择阝", .97, .18),
               ("适合炮击战的阵型，能发挥最大的炮击威力。", .83, .24), ("单纵降", .97, .28), ("复纵", .97, .37), ("轮型B", .97, .46),
               ("突击阵型，大幅提高暴击率，被暴击率，大幅降低回避。", .82, .53), ("様形阝", .97, .56), ("可以先制进行一轮反潜攻击。", .72, .65),
               ("单横降", .97, .65))  # 选阵型的画面还在滑进来，右边缺了一块
UNEVEN = page(("单纵阵/", .93, .27), ("轮型阵/", .93, .5), ("単横阵", .93, .65))  # 排得不对，推算不出「复纵阵」在哪里
CAMPAIGN = page(("战舰少女R", .11, .02), ("出征", .20, .06), *TABS, ("普通难度", .79, .21), ("重置", .92, .21), ("奖励", .53, .25),
                ("60%", .59, .54), ("战列改造核心", .62, .56), ("丹麦海峡海战", .56, .60), ("6/8", .66, .60),
                ("当日连续消耗七次战役挑战次数都没有获得核心时，第八次挑战成功必定获得一个改造核心", .31, .75))
CAMPAIGN_ENEMY = page(("敌方-様形阵", .12, .08), ("战列", .06, .29), ("潜艇", .06, .48), ("重巡", .35, .29), ("撤退", .74, .74), ("开始战斗", .90, .74))
CAMPAIGN_FORMATION = page(("选择阵型", .94, .18), ("不要放跑任何一个敌人！……她，在看着吗？", .21, .45), ("单纵阵", .92, .28), ("复纵阵/", .93, .37),
                          ("轮型阵/", .93, .46), ("様形阵", .93, .56), ("反潜用阵型，对鱼雷回避大幅上升，并且更适合攻击潜艇。", .76, .62), ("単横阵", .92, .65))
NIGHT = page(("复纵阵", .05, .06), ("同航战", .12, .06), ("88/92", .19, .22), ("舰队补给：", .34, .37), ("）弹药", .40, .40), ("燃料", .41, .44),
             ("追击", .34, .49), ("同航战", .88, .06), ("单纵阵", .95, .06), ("x10", .64, .32), ("80.0%", .64, .41), ("放弃", .66, .49))
GAINS = page(("Lv.122", .18, .05), ("206", .25, .05), ("EXP", .28, .05), ("战斗结果", .50, .08), ("南京", .07, .22), ("MVP", .06, .25),
             ("LV.90", .27, .22), ("+2756", .36, .22), ("升級剩余经验", .36, .26), ("升级剩余经验", .36, .34), ("没剩余经验", .34, .42))
EXP = [*GAINS, B("点击然续", .91, .74)]
ADVANCE = page(TITLE, ("D", .55, .19), ("x10", .64, .32), ("舰队补给：", .33, .37), ("③燃料", .39, .44), ("80.0%", .63, .44),
               ("前进", .34, .49), ("回港", .66, .49))
RED_LINE = page(("前进", .36, .49), ("舰队中有大破的舰船", .5, .42), ("回港", .64, .49))
FLAGSHIP = page(("回港", .5, .41))
RETRY = page(*((b.text, b.x / W, b.y / W) for b in MAP), ("网络连接不通畅，请稍后重试", .5, .38), ("重试", .5, .48))
DOCK = page(*((b.text, b.x / W, b.y / W) for b in FLEET), ("舰船船坞已满", .5, .3), ("解装", .35, .48), ("强化", .5, .48))
ASK = page(("要不要这样？", .5, .35), ("确认", .4, .48), ("取消", .6, .48))
EARLY = page(("战斗结果", .50, .08))  # 动画还没放完，或者「点击继续」没认出来
RECONNECT = page(("正在重新连接服务器", .5, .4))
SHIP = page(("拉弗雷", .79, .15), ("驱逐舰", .84, .16), ("拉弗雷，会奉献自己的力量。不过，具体要做些什么？", .51, .67), ("命令，指挥官。", .26, .69))
LOOT = page(("？", .3, .6))  # 战斗结果之后没见过的画面


class ReadingTests(unittest.TestCase):
    def read(self, boxes):
        return read_scene(boxes, W)

    def test_every_page_of_a_sortie(self):
        for boxes, name, buttons in (
            (MAP, "sortie", []), (FLEET, "sortie_prepare", ["开始出征"]), (SAILING, "sailing", []),
            (ENEMY, "enemy", ["开始战斗", "撤退", "战术迂回"]), (BATTLE, "battle", []), (NIGHT, "night", ["追击", "放弃"]),
            (FORMATION, "formation", ["单纵阵", "复纵阵", "轮型阵", "梯形阵", "单横阵"]),
            (RESULT, "battle_result", ["点击继续"]), (EXP, "battle_exp", ["点击继续"]), (SHIP, "ship", []), (LOOT, "unknown", []),
            (ADVANCE, "advance", ["前进", "回港"]), (FLAGSHIP, "flagship_return", ["回港"]), (RETRY, "retry", ["重试"]),
            (DOCK, "dock_full", []), (ASK, "dialog", []), ([], "unknown", []),
            (page(("选择战况", .5, .08), ("稳步前进", .2, .4)), "situation", []),
            (page(("旗舰处于大破状态，无法出征", .5, .4), ("开始出征", .88, .74), ("快速修理", .44, .57)), "refused", []),
            (page(("确认驻守》", .5, .3)), "garrison", []), (page(("获得", .5, .1), ("点击继续…", .92, .73)), "spoils", ["点击继续"]), (page(("远程打击结果", .5, .06)), "missile", []),
        ):
            with self.subTest(name):
                scene = self.read(boxes)
                self.assertEqual((scene.page, list(scene.buttons)), (name, buttons))

    def test_real_pages_that_were_hard_to_read(self):
        cards = [word for x in (.21, .48, .74) for word in (("满足1条下列条件", x, .39), ("舰队中潜艇≥1艘", x + .02, .42))]
        for name, boxes in {
            "sailing": page(TITLE, *cards, ("1/1", .32, .39), ("A", .76, .23)),  # 出发时先说明为什么走这条路
            "sailing ": page(TITLE, ("补给消耗：", .43, .39), ("•2", .52, .39), ("B", .73, .34)),
            "sailing  ": page(TITLE, ("loading", .5, .48)),
            "battle": page(("棉形阵", .95, .06)),  # 立绘盖住了大半个画面
            "battle ": page(("複纵阵", .05, .06), ("同航战", .12, .06), ("敌舰全部返航", .3, .5)),  # 舰船说的话不是弹窗
            "battle_exp": GAINS,  # 「点击继续」是白字，压在白色的立绘上，认不出来
            "battle_result": page(("战斗结果", .50, .08), ("敌主力编队", .80, .18), ("击沉", .69, .26)),  # 动画还没放完
            "ship": [*page(("Z32", .78, .16), ("驱逐舰*", .84, .16)), B("姐姐在家信中对您有着极高的评价，我们返航吧", .51, .67)],
        }.items():
            with self.subTest(name):
                self.assertEqual(self.read(boxes).page, name.strip())
        for boxes in (SLIDING, CAMPAIGN_FORMATION):
            scene = self.read(boxes)
            self.assertEqual((scene.page, scene.hit(740.56, 669.04), scene.hit(640, 290)), ("formation", "单横阵", "单纵阵"))
        self.assertEqual([self.read(boxes).page for boxes in (CAMPAIGN, CAMPAIGN_ENEMY)], ["sortie", "enemy"])
        names = [box.text for box in self.read(FORMATION).buttons.values()]
        self.assertEqual(names, ["单纵阵/", "复纵阵/", "轮型阵/", "様形阵」", "单横阵"])
        self.assertEqual(list(self.read(page(("单纵阵", .9, .2), ("复纵阵", .9, .3), ("輪型阵", .9, .4), ("轮形阵", .9, .8))).buttons), [])

    def test_formation_names_that_are_often_misread(self):
        rows = {"单纵阵": .274, "复纵阵": .366, "轮型阵": .463, "梯形阵": .556, "单横阵": .652}
        for name, words in {"单纵阵": "単纵阵 單縱陣 单纵降 单纵", "复纵阵": "複纵阵 復縱陣 复纵 复纵阝", "轮型阵": "輪型阵 轮形阵 轮型B 论型阵",
                            "梯形阵": "様形阵」 梯型阵 柫形阵 棉形阵 挮形阵 様形阝", "单横阵": "単横阵 单橫陣 单横降/ 车横阵"}.items():
            for word in words.split():
                with self.subTest(word):
                    boxes = page(*((word if row == name else row, .93, y) for row, y in rows.items()))
                    self.assertEqual({row: box.text for row, box in self.read(boxes).buttons.items()},
                                     {row: word if row == name else row for row in rows})

    def test_formation_that_could_not_be_read_is_found_by_its_row(self):
        """五行隔得一样远：认出三行，就知道另外两行在哪里。排得不对的不推算。"""
        rows = [("单纵阵", .274), ("复纵阵", .366), ("轮型阵", .463), ("梯形阵", .556), ("单横阵", .652)]
        for known in ((0, 1, 2), (2, 3, 4), (0, 2, 4), (1, 2, 4), (0, 1, 4)):
            scene = self.read(page(*((rows[i][0], .93, rows[i][1]) for i in known)))
            self.assertEqual((scene.page, list(scene.buttons)), ("formation", [name for name, _ in rows]))
            for name, y in rows:
                box = scene.buttons[name]
                self.assertEqual(box.text, name)
                self.assertLess(abs(box.x / W - .93) + abs(box.y / W - y), .01)
                self.assertEqual(scene.hit(.6 * W, y * W), name)
        for boxes in (page(("单纵阵", .93, .274), ("复纵阵", .93, .4), ("轮型阵", .93, .463)),
                      page(("轮型阵", .93, .274), ("复纵阵", .93, .366), ("单纵阵", .93, .463))):
            self.assertEqual((self.read(boxes).page, len(self.read(boxes).buttons)), ("formation", 3))
        self.assertEqual(self.read(page(("单纵阵", .93, .274), ("单横阵", .93, .652))).page, "unknown")

    def test_a_dimmed_map_behind_is_not_sailing(self):
        """按钮没认全的时候，后面的地图照样认得出来：再看一眼，不能当成在航行。"""
        for boxes, words in ((ENEMY, ("开始战斗",)), (FORMATION, ("单纵阵/", "复纵阵/", "轮型阵/")), (ADVANCE, ("前进",))):
            self.assertEqual(self.read([box for box in boxes if box.text not in words]).page, "unknown")
        for words in ([("9-5/南大洋群岛", .82, .06)], [TITLE[:1] + (.54, .3)], [("驱逐舰", .84, .16)],
                      [("驱逐舰", .84, .4), ("提督，今天也请多关照", .5, .67)], [("驱逐舰", .3, .16), ("提督，今天也请多关照", .5, .67)]):
            self.assertEqual(self.read(page(*words)).page, "unknown")
        self.assertEqual(self.read(page(("同航战", .12, .06))).page, "battle")

    def test_other_pages_keep_their_names(self):
        """远征的结算也有「点击继续」和「升级剩余经验」，不能当成战斗的。"""
        self.assertEqual(self.read(page(("远征完成", .5, .06), ("升级剩余经验", .3, .3), ("点击继续", .92, .73))).page, "result")
        self.assertEqual(self.read(page(("出征", .9, .7), ("船坞", .8, .7))).page, "home")

    def test_damage(self):
        blown = page(("战斗结果", .50, .08), ("撤退", .09, .41), ("点击继续", .92, .73))
        glued = page(("战斗结果", .50, .08), ("南京 大破", .09, .41), ("点击继续", .92, .73))
        for boxes, hurt in ((RESULT, False), (HURT, True), (blown, True), (glued, True), (ADVANCE, False), (RED_LINE, True),
                            (FLAGSHIP, True), (ENEMY, False)):
            self.assertEqual(self.read(boxes).hurt, hurt)
        for word in ("撒退", "掀退", "退", "大酸", "大阪", "大級"):  # 普通屏幕上实际认成过这些
            self.assertTrue(self.read(page(("战斗结果", .50, .08), (word, .09, .41), ("点击继续", .92, .73))).hurt, word)
        self.assertTrue(self.read([*EXP, B("大破", .06, .33)]).hurt)
        elsewhere = page(("战斗结果", .50, .08), ("大和", .09, .41), ("大破", .8, .41), ("点击继续", .92, .73))
        self.assertFalse(self.read(elsewhere).hurt)  # 右边不是自己的舰船
        untitled = self.read(SCREENS["untitled"])  # 标题没认出来，大破还是要算
        self.assertEqual((untitled.page, untitled.hurt), ("spoils", True))

    def test_the_hint_line_is_not_a_dialog(self):
        """最下面那行提示会换，里面什么词都可能有。"""
        for hint in ("舰船处于大破状态时继续前进有可能会沉没", "船坞已满时不能出征，请及时解体不需要的舰船",
                     "旗舰大破后会强制返航，请注意安排旗舰的位置"):
            for boxes, name in ((MAP, "sortie"), (FLEET, "sortie_prepare")):
                scene = self.read([*boxes, B(hint, .36, .747)])
                self.assertEqual((scene.page, scene.hurt), (name, False))
            self.assertEqual(classify([*MAP, B(hint, .36, .747)], W).page, "sortie")
        self.assertEqual(classify([*MAP, B("旗舰大破，是否返航", .5, .4)], W).page, "danger")

    def test_half_read_pages_are_not_trusted(self):
        for boxes in (page(("前进", .36, .49)), page(("回港", .64, .49)), page(("追击", .36, .49), ("回港", .64, .49)),
                      page(("前进", .64, .49), ("回港", .36, .49)), page(("前进", .36, .49), ("回港", .64, .7)),
                      page(("前进", .36, .49), ("回港", .64, .49), ("回港", .64, .6)),
                      page(("单纵阵", .75, .22), ("复纵阵", .75, .32)), page(("稳步前进", .36, .49), ("回港", .64, .49))):
            self.assertEqual(self.read(boxes).page, "unknown")

    def test_map(self):
        self.assertEqual(self.read(MAP).place, "9-5")
        self.assertEqual(self.read(page(*TABS, ("第八章", .09, .37), ("第九章", .09, .43))).place, "")
        self.assertEqual((self.read(RIVALS).page, self.read(RIVALS).place), ("sortie", "演习"))
        self.assertEqual(self.read([*MAP, B("挑战", .5, .5)]).place, "9-5")
        self.assertEqual(self.read([*MAP, B("9-4", .8, .5)]).place, "")  # 正在翻地图，两张都看得见
        self.assertEqual(self.read([*MAP, B("9-4", .8, .5), B("挑战", .5, .5)]).place, "")

    def test_which_button_a_click_was_on(self):
        for boxes, x, y, word in ((ADVANCE, .668, .489, "回港"), (ADVANCE, .36, .5, "前进"), (ADVANCE, .5, .49, ""),
                                  (ADVANCE, .64, .6, ""), (FORMATION, .569, .35, "复纵阵"), (FORMATION, .2, .35, ""),
                                  (ENEMY, .888, .735, "开始战斗"), (ENEMY, .2, .3, "")):
            self.assertEqual(self.read(boxes).hit(x * W, y * W), word)


def old_recording():
    """旧版录的 9-5：13 步，没有记下是在哪个画面点的。"""
    return [tap(*step) for step in (
        (1.0, 772, 447), (2.2, 900, 785), (1.7, 681, 636), (1.9, 670, 356), (0.7, 678, 332), (1.8, 933, 773), (3.8, 598, 368),
        (36.5, 619, 355), (1.5, 781, 385), (1.0, 873, 382), (0.8, 854, 395), (0.9, 750, 389), (1.6, 702, 514))]


def campaign():
    """你录的「战列舰改造核心」：点完「开始战斗」半秒就点了单横阵，阵型还没认出来。"""
    clicks = [tap(wait, x, y) for wait, x, y in (
        (1.0, 515, 505), (1.4, 923, 784), (1.1, 849, 732), (0.4, 897, 712), (0.4, 952, 780), (0.5, 741, 669), (32.8, 622, 525),
        (0.5, 622, 525), (1.2, 847, 523), (0.4, 878, 541))]
    return [clicks[0], replace(clicks[1], page="sortie_prepare", button="开始出征"), *clicks[2:]]


class OldRecordingTests(unittest.TestCase):
    def complete(self, steps, start="sortie"):
        return [(step.page, step.button) for step in complete_pages(tuple(steps), start, (1051.0, 820.0))]

    def test_one_fight_can_be_told_from_the_places_and_the_long_wait(self):
        pages = self.complete(old_recording())
        self.assertEqual({number: page for number, page in enumerate(pages, 1) if page[0]}, {
            1: ("sortie", ""), 2: ("sortie_prepare", "开始出征"), 6: ("enemy", "开始战斗"), 7: ("formation", ""),
            13: ("advance", "")})

    def test_anything_else_is_not_guessed(self):
        steps = old_recording()
        far = [*steps[:5], tap(1.8, 500, 500), *steps[6:]]
        for case in (steps[1:], steps[:7], steps[:8], steps + steps[5:], far, [steps[0]], [tap(1, 100, 100)] * 9):
            self.assertEqual(set(self.complete(case)), {("", "")})
        self.assertEqual(set(self.complete(steps, "home")), {("", "")})

    def test_formation_that_could_not_be_read_is_filled_in(self):
        """选完阵型要看着打完：隔很久才有下一次点击，之前最后点的就是阵型。拿不准是哪一下时不猜。"""
        def picked(steps, start="sortie"):
            pages = self.complete(steps, start)
            return [number for number, (name, _) in enumerate(pages, 1) if name == "formation"], unread_formations(
                complete_pages(tuple(steps), start, (1051.0, 820.0)))
        steps = campaign()
        self.assertEqual(self.complete(steps)[:6], [
            ("sortie", ""), ("sortie_prepare", "开始出征"), ("", ""), ("", ""), ("", ""), ("formation", "")])
        self.assertEqual(self.complete(steps, "home")[0], ("", ""))
        self.assertEqual(picked(steps), ([6], False))
        long, corner, night = tap(30, 622, 525), tap(1, 952, 780), at("night", "追击", 30.0)
        self.assertEqual(picked([*steps[:6], tap(.3, 760, 660), *steps[6:]]), ([7], False))  # 同一行上点了两下
        self.assertEqual(picked([*steps[:6], night, long]), ([6], False))
        self.assertEqual(picked([*steps[:6], tap(40, 357, 515), tap(30, 960, 770)]), ([6], False))  # 夜战也没认出来
        for unsure in (
            [*steps[:6], tap(.3, 741, 400), *steps[6:]],  # 前后点了两行，不知道哪一下算数
            [*steps[:5], tap(.5, 300, 669), *steps[6:]],  # 点在左边的空白处
            [*steps[:5], tap(.5, 741, 200), *steps[6:]], [*steps[:5], tap(.5, 741, 750), *steps[6:]],
            [*steps[:5], *steps[6:]],  # 只有「开始战斗」
            [*steps[:2], tap(1, 741, 669), replace(corner, wait=12.0), tap(1, 741, 290), long],  # 路上点了一下，等了很久才开打
            [*steps[:2], tap(1, 741, 669), at("enemy", "开始战斗", 12.0), tap(1, 741, 290), tap(3, 500, 500)],
            [*steps[:5], Step(.5, .1, ((0.0, 741, 669), (.1, 741, 600))), *steps[6:]], steps[:2], steps[:6],
            [*steps[:2], at("night", "放弃", x=660, y=515), long],  # 选的是夜战
        ):
            self.assertEqual(picked(unsure), ([], True))
        self.assertEqual(picked([*steps[:6], tap(30, 960, 770)]), ([6], False))
        for fight in (corner, at("enemy", "开始战斗")):  # 可能想了 12 秒才选阵型，也可能选的那一下没录到、已经打完了
            self.assertEqual(picked([*steps[:2], fight, tap(12, 741, 669), long]), ([], True))
        self.assertEqual(picked([*steps[:2], tap(1, 741, 290), at("enemy", "开始战斗", 9.0), tap(1, 741, 669), long]), ([5], False))
        self.assertEqual(picked([*BEGIN, at("sortie", "9-5"), tap(1, 741, 669), long]), ([], False))  # 没有出发
        self.assertEqual(picked([*BEGIN, at("formation", "复纵阵"), tap(40, 660, 515), long]), ([3], False))  # 夜战没认出来
        known = [*BEGIN, at("formation", "复纵阵"), at("advance", "前进", 40.0)]
        self.assertEqual(picked([*known, tap(15, 500, 500), at("advance", "回港")]), ([3], False))  # 第二个点没有打
        self.assertEqual(picked([*known, corner, tap(.5, 300, 669), at("advance", "回港", 30.0)]), ([3], True))
        self.assertEqual(picked([*known, corner, tap(.5, 741, 669), long]), ([3, 6], False))  # 第二仗没认出来
        self.assertEqual(picked([*known, corner, tap(.5, 300, 669), long]), ([3], True))
        self.assertEqual(picked(known), ([3], False))  # 只录到「前进」：后面照第一仗的选
        self.assertEqual(picked([*known[:3], at("advance", "回港", 40.0), tap(1, 741, 669), long]), ([3], False))  # 已经回港了
        self.assertEqual(picked([*known[:3], at("advance", "回港", 40.0), at("sortie", "9-5"), tap(1, 741, 669), long]), ([3], False))
        self.assertEqual(picked([at("sortie", "演习"), tap(1, 741, 669), long]), ([], False))  # 没有出征

        fight, read, home = at("enemy", "开始战斗", 6), at("formation", "单横阵", 1.5), at("advance", "回港")
        self.assertEqual(picked([*BEGIN, fight, read, tap(.4, 741, 385), long]), ([4], False))  # 选完又点了一下
        self.assertEqual(picked([*steps[:6], at("night", "放弃", 30, 660, 515), long]), ([6], False))
        self.assertEqual(picked([*steps[:6], tap(40, 960, 770), at("advance", "回港", 12.0)]), ([6], False))  # 看完经验停了很久
        self.assertEqual(picked([*steps[:2], tap(1, 741, 669), tap(12, 952, 780), tap(1, 300, 290), long]), ([], True))
        for between in ([tap(3, 525, 505)], [tap(3, 525, 505), at("sortie_prepare", "", 12.0), tap(2, 300, 400)]):
            for wait in (3.0, 12.0):  # 第一次弹出了提示，关掉以后看了很久才又点「开始出征」：点掉提示的那一下不是选阵型
                steps = [*BEGIN, *between, at("sortie_prepare", DEPART, wait), fight, read, tap(40, 622, 525), home]
                self.assertEqual(picked(steps), ([len(between) + 5], False))
        slow = at("advance", "回港", 12.0)  # 看完战斗经验，停了很久
        self.assertEqual(picked([*BEGIN, fight, tap(45, 622, 525), tap(1.5, 622, 525), slow]), ([], True))  # 选阵型的那一下没录到
        for early in ([tap(1, 849, 732), tap(11, 741, 385)], [tap(1, 849, 732), tap(11, 897, 712), tap(.6, 952, 780), tap(.5, 741, 385)]):
            self.assertEqual(picked([*BEGIN, *early, tap(40, 622, 525), home]), ([], True))  # 路上点了一下，隔了很久才选阵型
        two = [*BEGIN, fight, tap(.5, 741, 669), tap(45, 622, 525), tap(2, 357, 515), fight, tap(.5, 741, 385), tap(45, 622, 525), home]
        self.assertEqual(picked(two), ([], True))  # 「前进」也没认出来：其实是两仗
        self.assertEqual(picked([*BEGIN, at("enemy", "撤退", 6), *BEGIN, fight, read, home]), ([7], False))  # 第一次没有打
        self.assertEqual(picked([*BEGIN, at("enemy", "撤退", 6)]), ([], False))
        self.assertEqual(picked([*BEGIN, tap(12, 741, 669), long]), ([3], False))  # 没遇上敌舰情报，航行了 12 秒

    def test_departure_that_could_not_be_read_is_filled_in(self):
        corner, filled = tap(1, 900, 785), ("sortie_prepare", "开始出征")
        self.assertEqual(self.complete([at("sortie", "9-5", x=900, y=785), corner, at("formation", "复纵阵")]),
                         [("sortie", "9-5"), filled, ("formation", "复纵阵")])
        self.assertEqual(self.complete([tap(1, 772, 447), corner, at("formation", "复纵阵"), at("advance", "回港")])[1], filled)
        known = [corner, at("sortie_prepare", DEPART), at("formation", "复纵阵"), at("advance", "回港")]
        self.assertEqual(self.complete(known)[0], ("", ""))
        self.assertEqual(self.complete([*known, at("sortie", "9-5"), corner, at("formation", "复纵阵")])[5], filled)

    def test_exercises_are_not_taken_for_sorties(self):
        """演习也有选阵型和夜战，但不是从「开始出征」走的，照旧按位置和时间点。"""
        for start in (at("sortie", ""), at("sortie", "演习"), tap(1, 772, 447)):
            steps = [start, tap(1, 900, 785), at("formation", "复纵阵"), at("night", "追击"), at("sortie", "9-5")]
            self.assertEqual(self.complete(steps)[1], ("", ""))

    def test_the_same_button_clicked_twice_counts_once(self):
        """录制时画面反应慢，又点了一次：执行时只算一下，不然会当成下一个点选的。"""
        fight = [at("formation", "复纵阵"), at("advance", "前进"), at("formation", "梯形阵"), at("advance", "回港")]
        once = [(step.page, step.button) for step in (*BEGIN, *fight)]
        twice = [step for step in (*BEGIN, *fight) for _ in range(3)]
        self.assertEqual(self.complete(twice), once)
        for steps in (
            [at("sortie", "9-5"), at("sortie", "9-5"), at("sortie", "9-5")],  # 在翻地图
            [at("sortie", "演习"), at("sortie", "演习"), BEGIN[1]],  # 选对手，再点一次「挑战」
            [at("sortie", "9-5"), at("sortie", "9-5", x=700), BEGIN[1]],  # 点的不是同一个地方
            [BEGIN[1], at("sortie_prepare", ""), at("sortie_prepare", "")],
            [at("advance", "前进"), at("advance", "前进", 30)],  # 隔了一仗
            [at("advance", "前进"), at("advance", "回港")],
            [at("sortie", ""), at("sortie", ""), at("sortie", "9-5")], [at("home", ""), at("home", "", 12), at("sortie", "")],
            [at("sortie", "演习"), at("sortie", "演习", 0.4), at("sortie_prepare", "")],
            [at("home", ""), at("home", "", x=700), at("sortie", "")], [at("home", ""), at("home", ""), at("home", "", x=700)],
            [at("situation", "", x=300), at("situation", "", 0.4, x=800)], [at("result", ""), at("result", ""), at("expedition", "")],
        ):
            self.assertEqual(self.complete(steps), [(step.page, step.button) for step in steps])
        for page, following in (("sortie", BEGIN[1]), ("home", at("sortie", "9-5"))):  # 战役的关卡、港口的「出征」，没有认出按钮
            steps = [at(page, ""), at(page, "", 0.4), at(page, "", 0.4), following]
            self.assertEqual(self.complete(steps), [(page, ""), (following.page, following.button)])
        self.assertEqual(self.complete([at("advance", "前进", x=330), at("advance", "前进", 0.4, x=400)]), [("advance", "前进")])
        for after in ([], [tap(1, 500, 500)]):  # 点第一下就离开了这个画面，第二下不能再等它
            for page, button in (("home", ""), ("sortie_prepare", ""), ("sortie", "演习"), ("expedition", "")):
                steps = [at(page, button), at(page, button, 0.4), at(page, button, 0.4), *after]
                self.assertEqual(self.complete(steps), [(page, button)] + [("", "")] * (2 + len(after)))
                steps[1:3] = [at(page, button, 1.5)]  # 隔得久的，点的时候画面确实还没变
                self.assertEqual(self.complete(steps)[:2], [(page, button)] * 2)


# ----- 看着画面打 -----
SCREENS = {"map": MAP, "fleet": FLEET, "sailing": SAILING, "enemy": ENEMY, "formation": FORMATION, "battle": BATTLE,
           "fight": [], "night": NIGHT, "result": RESULT, "hurt": HURT, "exp": EXP, "gains": GAINS, "ship": SHIP, "loot": LOOT, "advance": ADVANCE,
           "early": EARLY, "reconnect": RECONNECT, "red": RED_LINE, "flagship": FLAGSHIP, "retry": RETRY, "dock": DOCK, "ask": ASK, "nothing": [], "untitled": [box for box in HURT if box.text != "战斗结果"], "rivals": RIVALS}
PASSING = ("result", "hurt", "untitled", "early", "exp", "gains", "ship", "loot")  # 点哪里都会过去
START = [("map", ""), ("fleet", "开始出征")]
FIGHT = [("sailing", 6), "enemy", "formation", ("fight", 40), "result", "exp"]


class Sea(base.FakeGame):
    """假的游戏：每次出征按给定的路线走。(画面, 秒数) 自己会过去，别的要点对了才过去。"""
    width, scale, img = W, 1.0, None

    def __init__(self, case, *trips):
        super().__init__()
        self.case, self.trips, self.route = case, [list(trip) for trip in trips], []
        self.here, self.until, self.blank = "map", None, 0.0
        self.clicked, self.saved = [], []
        self.card = 0.5  # 地图在这个位置的右边，左边什么都没有
        self.deaf = {}  # 画面 → 头几下点了没反应
        self.place, self.flicker = MAP, 0
        self.badges = []  # 放大之后才认得出来的字
        self.lost = {}  # 画面 → 每次点了没送到，先出现什么，再回到这里
        self.lag = {}  # 画面 → 点到了，过这么多秒才有反应
        case.on_press = self.pressed

    def go(self, here=None):
        if here is None:
            here = self.route.pop(0) if self.route else "map"
        self.here, seconds = here if isinstance(here, tuple) else (here, None)
        self.blank = self.case.now + 0.6  # 切换画面的动画
        self.until = None if seconds is None else self.blank + seconds

    def probe(self):
        now = self.case.now
        while self.until is not None and now >= self.until:
            self.go()
            self.blank = min(self.blank, now)
        self.looks += 1
        blink = self.flicker and self.looks % self.flicker == 0
        self.boxes = [] if now < self.blank or blink else self.place if self.here == "map" else SCREENS[self.here]
        self.case.now += 0.4  # 截图加认字
        status = classify(self.boxes, W).page
        return status, None, ""

    def save(self, tag):
        self.saved.append(tag)

    def reread_left(self, share):
        return self.badges

    def pressed(self):
        _, x, y = self.case.presses[-1][1][0]
        x, y = (x - base.GAME.x) / W, (y - base.GAME.y) / W
        word = next((name for name, box in read_scene(SCREENS[self.here], W).buttons.items()
                     if abs(box.x / W - x) < .03 and abs(box.y / W - y) < .0125), "")
        self.clicked.append((self.here, word))
        if self.deaf.get(self.here, 0) > 0:
            self.deaf[self.here] -= 1
        elif self.lost.get(self.here):
            self.route = [*self.lost[self.here].pop(0), self.here, *self.route]
            self.go()
        elif self.here in self.lag:
            if self.until is None:
                self.route = self.trips.pop(0) if self.here == "fleet" else [] if word == "回港" else self.route
                self.until = self.case.now + self.lag[self.here]
        elif self.here == "map":
            if x > self.card:
                self.go("fleet")
        elif self.here == "fleet" and word == DEPART:
            self.route = self.trips.pop(0)
            self.go()
        elif word in ("回港", "撤退"):
            self.route = []
            self.go("map")
        elif self.here == "rivals":
            self.go("fleet")
        elif self.here in PASSING or (word and self.here != "fleet"):
            self.go()


def at(page, button, wait=1.0, x=500, y=400):
    return Step(wait, 0.1, ((0.0, x, y),), page, button)


BEGIN = (at("sortie", "9-5", x=772, y=447), at("sortie_prepare", DEPART, 2.0, 900, 785))
ONE_FIGHT = (*BEGIN, at("enemy", "开始战斗"), at("formation", "复纵阵"), tap(30, 700, 400), tap(1, 700, 400))
TWO_FIGHTS = (*ONE_FIGHT, at("advance", "前进"), at("formation", "梯形阵"), tap(30, 700, 400), at("advance", "回港"))


class SailingTests(base.PlayCase):
    def sail(self, steps, *trips, times=None, prepare=lambda sea: None, **options):
        self.now, self.presses[:], self.events[:] = 1000.0, [], []
        self.game = Sea(self, *trips)
        prepare(self.game)
        result = self.play(*steps, page="sortie", times=times or len(trips), **options)
        self.assertFalse([click for click in self.game.clicked if click[0] in ("sailing", "battle", "fight", "nothing")],
                         "没有按钮的画面上不该点")
        return result

    def words(self):
        return [word for here, word in self.game.clicked if here not in PASSING and here != "map"]

    def test_old_recording_follows_the_picture_not_the_clock(self):
        """你录的 9-5：第一次照旧，第二次打得久，第三次有夜战、没有侦察到敌人，第四次什么都没捞到。"""
        old = complete_pages(tuple(old_recording()), "sortie", (1051.0, 820.0))
        for realistic in (False, True):
            with self.subTest(realistic=realistic):
                result = self.sail(old, [*FIGHT, "ship", "advance"],
                                   [("sailing", 9), "enemy", "formation", ("battle", 140), "result", "exp", "advance"],
                                   [("sailing", 6), "formation", ("fight", 60), "night", ("fight", 50), "result", "exp", "ship",
                                    "advance"], [*FIGHT, "advance"], realistic=realistic)
                self.assertEqual(result, ("done", "共执行 4 次。有 1 次遇到夜战，录制里没有，都选了「放弃」"))
                fight = ["开始出征", "开始战斗", "复纵阵", "回港"]
                self.assertEqual(self.words(), [*fight, *fight, "开始出征", "复纵阵", "放弃", "回港", *fight])

    def test_campaign_recorded_in_a_hurry(self):
        """你录的战役：阵型是滑进来的时候点的，执行时「单横阵」又会认成「単横阵」。"""
        steps = complete_pages(tuple(campaign()), "sortie", (1051.0, 820.0))

        def ready(sea):
            sea.place, sea.card = CAMPAIGN, 0.45
        trip = [("spotted", 2), "enemy", ("sliding", .4), "formation", ("fight", 30), "result", "exp"]
        with mock.patch.dict(SCREENS, enemy=CAMPAIGN_ENEMY, formation=CAMPAIGN_FORMATION, sliding=SLIDING,
                             spotted=page(("战舰少女R", .11, .02), ("发现敌踪！", .51, .59))):
            for realistic in (False, True):
                result = self.sail(steps, trip, [*trip[:-2], "night", ("fight", 20), "result", "exp", "ship"], trip, prepare=ready,
                                   realistic=realistic)
                self.assertEqual(result, ("done", "共执行 3 次。有 1 次遇到夜战，录制里没有，都选了「放弃」"))
                fight = ["开始出征", "开始战斗", "单横阵"]
                self.assertEqual(self.words(), [*fight, *fight, "放弃", *fight])
            missed = self.sail(steps, trip, prepare=lambda sea: (ready(sea), sea.deaf.update(map=1)))  # 点地图那一下没反应
            self.assertEqual((missed[0], self.words()), ("done", fight))
            unread = self.sail((*steps[:5], *steps[6:]), trip, prepare=ready)
            self.assertEqual((unread[0], "没认出你选的是哪个阵型" in unread[1], self.words()), ("failed", True, fight[:2]))

    def test_every_page_is_photographed_once(self):
        self.sail(ONE_FIGHT, [*FIGHT, "ship", "loot"], [*FIGHT, "ship"])
        self.assertEqual(sorted(self.game.saved), sorted({*self.game.saved}))
        self.assertLessEqual({"sortie-enemy", "sortie-formation", "sortie-battle_result", "sortie-ship", "sortie-after-result"},
                             {*self.game.saved})

    def test_each_node_gets_its_own_choice(self):
        node = ["enemy", "formation", ("fight", 30), "result", "exp"]
        result = self.sail(TWO_FIGHTS, [*node, "advance", ("sailing", 5), *node, "ship", "advance"],
                           ["formation", ("fight", 30), "result", "exp"])  # 第二趟走到死路，打一仗就回来了
        self.assertEqual(self.words(), ["开始出征", "开始战斗", "复纵阵", "前进", "开始战斗", "梯形阵", "回港", "开始出征", "复纵阵"])
        with self.subTest("比录制时多打一仗，照最近一次的选"):
            self.sail(TWO_FIGHTS, [*node, "advance", *node, *node, "advance"])
            self.assertEqual(self.words()[1:], ["开始战斗", "复纵阵", "前进", "开始战斗", "梯形阵", "开始战斗", "梯形阵", "回港"])
        self.assertEqual(result[0], "done")
        straight = (*BEGIN, at("formation", "复纵阵"), at("formation", "梯形阵"))  # 打完没有问前进还是回港，直接到了下一个点
        self.sail(straight, [*node[1:], *node[1:]])
        self.assertEqual(self.words(), ["开始出征", "复纵阵", "梯形阵"])

    def test_never_guesses_whether_to_advance(self):
        node = ["enemy", "formation", ("fight", 30), "result", "exp"]
        result, message = self.sail(ONE_FIGHT, [*node, "advance"])
        self.assertEqual((result, "该前进还是回港" in message, self.words()[-1]), ("failed", True, "复纵阵"))
        result, message = self.sail((*ONE_FIGHT, at("advance", "前进")), [*node, "advance", *node, "advance"])
        self.assertEqual((result, "该前进还是回港" in message, self.words()[-1]), ("failed", True, "复纵阵"))

    def test_heavy_damage_is_never_taken_further(self):
        node = ["enemy", "formation", ("fight", 30)]
        for route in ([*node, "hurt", "exp", "advance"], [*node, "result", "exp", "red"]):
            result, message = self.sail(TWO_FIGHTS, route)
            self.assertEqual((result, "大破" in message, self.words()[-1]), ("failed", True, "复纵阵"))
        result, message = self.sail(TWO_FIGHTS, [*node, "advance"])  # 没看到战斗结果
        self.assertEqual((result, "没看清战斗结果" in message, self.words()[-1]), ("failed", True, "复纵阵"))
        onward = (*ONE_FIGHT, at("advance", "前进"), at("advance", "前进"))  # 第一仗看清了，第二仗没有
        result, message = self.sail(onward, [*node, "result", "advance", *node, "advance"])
        self.assertEqual((result, "没看清战斗结果" in message, self.words().count("前进")), ("failed", True, 1))

    def test_damage_that_shows_after_the_decision_counts(self):
        """「前进」已经决定要点了，红字才显示出来，或者第一下没送到、再点之前才看到：都不点。"""
        node = ["enemy", "formation", ("fight", 30), "result", "exp"]
        slow = (*ONE_FIGHT, at("advance", "前进", 1.6), at("advance", "回港"))
        for seconds in (1.0, 1.4, 1.7):
            result, message = self.sail(slow, [*node, ("advance", seconds), "red"])
            self.assertEqual((result, "没有点「前进」" in message, self.words()[-1]), ("failed", True, "复纵阵"))
        result, message = self.sail(slow, [*node, "advance"], prepare=lambda sea: sea.lost.update(advance=[["red"]]))
        self.assertEqual((result, "没有点「前进」" in message, self.words().count("前进")), ("failed", True, 1))
        broken = page(*((b.text, b.x / W, b.y / W) for b in FLEET), ("大破", .1, .4))
        for gap in ([], [("nothing", 6)]):
            with mock.patch.dict(SCREENS, broken=broken):
                result, message = self.sail(slow, FIGHT, prepare=lambda sea: sea.lost.update(fleet=[[*gap, "broken"]]))
            self.assertEqual((result, "有舰船大破，没有出征" in message, self.words()), ("failed", True, ["开始出征"]))

    def test_badges_too_small_to_read_are_enlarged(self):
        """整图没认出大破的标记，放大左边再认一次；认出来的和直接看到的一样算。"""
        result, message = self.sail(TWO_FIGHTS, [*FIGHT, "advance"], prepare=lambda sea: sea.badges.append("撤退"))
        self.assertEqual((result, "没有点「前进」" in message), ("failed", True))
        result, message = self.sail(TWO_FIGHTS, [*FIGHT, "advance", *FIGHT, "advance"], prepare=lambda sea: sea.badges.append("南京"))
        self.assertEqual(result, "done")

    def test_does_not_leave_with_a_damaged_ship(self):
        broken = page(*((b.text, b.x / W, b.y / W) for b in FLEET), ("大破", .1, .4))
        asked = page(("舰队中有大破的舰船，确定出征？", .5, .4), ("确认", .4, .48), ("取消", .6, .48))
        for screens in ({"fleet": broken}, {"map": asked}, {"sailing": asked}):
            with mock.patch.dict(SCREENS, screens):
                result, message = self.sail(ONE_FIGHT, FIGHT, prepare=lambda sea: setattr(sea, "place", SCREENS["map"]))
                self.assertEqual(result, "failed")
                self.assertNotIn(("sailing", "确认"), self.game.clicked)
            if "map" not in screens:
                self.assertIn("有舰船大破，没有出征", message)

    def test_goes_home_with_heavy_damage_and_does_not_leave_again(self):
        home = (*ONE_FIGHT, at("advance", "回港"))
        node = ["enemy", "formation", ("fight", 30), "hurt", "exp"]
        for last in ("red", "flagship"):
            result, message = self.sail(home, [*node, last], [*node, last])
            self.assertEqual((result, self.words()[-1], len(self.game.trips)), ("failed", "回港", 1))
            self.assertIn("先修理，再接着执行。停在第 1/2 次", message)
        self.assertEqual(self.sail(home, [*node, "red"]), ("done", "共执行 1 次。有舰船大破，记得修理"))

    def test_clicks_that_were_swallowed_are_made_again(self):
        def deaf(sea):
            sea.deaf = {"map": 1, "fleet": 1, "formation": 2, "result": 3, "advance": 1}
        home = (*ONE_FIGHT, at("advance", "回港"))
        self.assertEqual(self.sail(home, [*FIGHT, "advance"], prepare=deaf)[0], "done")
        self.assertEqual(self.words(), ["开始出征"] * 2 + ["开始战斗"] + ["复纵阵"] * 3 + ["回港"] * 2)
        gaps = [after - before - 0.1 for (before, *_), (after, *_), click in zip(
            self.presses, self.presses[1:], self.game.clicked[1:]) if click == ("formation", "复纵阵")][1:]
        self.assertGreaterEqual(min(gaps), recorder_mod.PRESS_AGAIN - 0.1)
        result, message = self.sail(home, FIGHT, prepare=lambda sea: sea.deaf.update(map=99))
        self.assertEqual((len(self.presses), "这一步是在出征准备页点的，现在停在出征页" in message), (recorder_mod.PRESSES, True))
        for here in ("formation", "result", "fleet"):
            result, message = self.sail(home, [*FIGHT, "advance"], prepare=lambda sea: sea.deaf.update({here: 99}))
            self.assertEqual((result, "点了几次都没有反应" in message), ("failed", True))
            self.assertLessEqual(len(self.game.clicked), 12)

    def test_clicks_that_were_lost_are_made_again(self):
        """点了没送到，过一会儿又回到同一个画面：还是原来的选择，不是下一个点的，也不算录制里没有。"""
        old = complete_pages(tuple(old_recording()), "sortie", (1051.0, 820.0))
        home = (*ONE_FIGHT, at("advance", "回港"))
        for gap in ([("nothing", 6)], [("nothing", 6), "retry"], ["retry"], [("sailing", 3)], [("sailing", 3), "retry"], [("reconnect", 14)], [("reconnect", 14), ("nothing", 1)]):
            for here in ("fleet", "enemy", "formation", "advance"):
                for steps in (old, home, TWO_FIGHTS):
                    route = [*FIGHT, "advance", *FIGHT, "advance"] if steps is TWO_FIGHTS else [*FIGHT, "advance"]
                    with self.subTest(gap=gap, here=here):
                        result = self.sail(steps, route, prepare=lambda sea: sea.lost.update({here: [gap]}))
                        self.assertEqual(result, ("done", "共执行 1 次"))
                        words = [word for word in self.words() if word != "重试"]
                        lost = {"fleet": "开始出征", "enemy": "开始战斗", "formation": "复纵阵"}.get(here, words[3])
                        self.assertEqual(words.count(lost) - (steps is TWO_FIGHTS and here == "enemy"), 2)
                        expected = ["开始出征", "开始战斗", "复纵阵", "前进", "开始战斗", "梯形阵", "回港"] \
                            if steps is TWO_FIGHTS else ["开始出征", "开始战斗", "复纵阵", "回港"]
                        words.remove(lost)
                        self.assertEqual(words, expected)

    def test_a_page_that_always_comes_back_is_not_clicked_for_ever(self):
        home = (*ONE_FIGHT, at("advance", "回港"))
        for here in ("fleet", "formation", "advance"):
            result, message = self.sail(home, [*FIGHT, "advance"], prepare=lambda sea: sea.lost.update({here: [[("nothing", 6)]] * 99}))
            self.assertEqual((result, "点了几次都没有反应" in message), ("failed", True))
            self.assertLessEqual(len(self.game.clicked), 14)

    def test_network_dialogs_do_not_use_up_the_clicks(self):
        """连着弹了好几次「重试」，每次都要再点一下：不算没反应。点完「重试」要等一等，画面没变才再点。"""
        home = (*ONE_FIGHT, at("advance", "回港"))
        for here in ("map", "fleet", "formation", "advance"):
            result = self.sail(home, [*FIGHT, "advance"], prepare=lambda sea: sea.lost.update({here: [["retry"]] * 5}))
            self.assertEqual((result[0], self.words().count("重试")), ("done", 5))
            after = [next_ - before - 0.1 for (before, *_), (next_, *_), click in zip(
                self.presses, self.presses[1:], self.game.clicked) if click[1] == "重试"]
            self.assertGreaterEqual(min(after), recorder_mod.PRESS_AGAIN - 0.1)

    def test_slow_answers_are_waited_for(self):
        """点到了，但服务器 45 秒才回：只多点几下，不能当成没反应就停。"""
        home = (*ONE_FIGHT, at("advance", "回港"))
        for here, most in (("fleet", 3), ("formation", 3), ("exp", 8), ("advance", 3)):
            self.assertEqual(self.sail(home, [*FIGHT, "advance"], prepare=lambda sea: sea.lag.update({here: 45}))[0], "done")
            self.assertEqual(sum(click[0] == here for click in self.game.clicked), most)
        partly = UNEVEN

        def unread(sea):
            probe, sea.lag = sea.probe, {"formation": 45}

            def look():
                status = probe()
                if sea.boxes is FORMATION and len([click for click in sea.clicked if click[0] == "formation"]) >= clicks:
                    sea.boxes = partly
                return status
            sea.probe = look
        for clicks in (1, 2):  # 点过之后「复纵阵」一直没认出来：点到了，等着就好
            self.assertEqual(self.sail(home, [*FIGHT, "advance"], prepare=unread)[0], "done")
            self.assertEqual(self.words().count("复纵阵"), clicks)

    def test_time_away_from_the_game_does_not_count(self):
        """最小化了 6 分钟再回来，还在同一场战斗里；点了地图之后重新连接了 75 秒，又回到出征页。"""
        def away(sea):
            probe, gone = sea.probe, []

            def look():
                if sea.here == "fight" and not gone:
                    gone.append(1)
                    self.now, sea.until = self.now + 360, sea.until + 360
                return probe()
            sea.probe = look
        home = (*ONE_FIGHT, at("advance", "回港"))
        self.assertEqual(self.sail(home, [*FIGHT, "advance"], prepare=away)[0], "done")
        self.assertEqual(self.sail(home, [*FIGHT, "advance"], prepare=lambda sea: sea.lost.update(map=[[("reconnect", 75)]]))[0],
                         "done")
        self.assertEqual(self.game.clicked[:2], [("map", "")] * 2)

        def hidden(sea):  # 正在重新连接时又最小化了 5 分钟
            probe, gone = sea.probe, []

            def look():
                if sea.here == "reconnect" and self.now > sea.until - 20 and not gone:
                    gone.append(1)
                    self.now += 300
                    sea.until += 300
                    return "window_missing", None, "找不到游戏窗口"
                return probe()
            sea.probe = look
        self.assertEqual(self.sail(home, ["formation", ("fight", 30), ("reconnect", 60), "result", "exp", "advance"],
                                   prepare=hidden)[0], "done")

    def test_slow_blank_screen_before_the_next_page(self):
        """黑屏的时候已经点了几下，之后才出现获得舰船，或者没见过的画面：还会再点。"""
        home = (*ONE_FIGHT, at("advance", "回港"))
        for seconds in (10, 20, 40):
            for after in ("ship", "loot"):
                self.assertEqual(self.sail(home, [*FIGHT, ("nothing", seconds), after, "advance"], prepare=self.allow_taps)[0], "done")

    def test_pages_that_only_need_one_tap(self):
        """经验、获得舰船的画面上认不出「点击继续」，也点得掉；没反应就再点，一直没反应才停。"""
        home = (*ONE_FIGHT, at("advance", "回港"))
        node = ["enemy", "formation", ("fight", 30), "result", "gains", "ship"]
        for deaf in ({}, {"gains": 5, "ship": 7}):
            began = self.now
            self.assertEqual(self.sail(home, [*node, "advance"], prepare=lambda sea: sea.deaf.update(deaf))[0], "done")
            self.assertEqual([here for here, _ in self.game.clicked].count("ship"), 1 + deaf.get("ship", 0))
        self.assertGreater(self.now, began)
        result, message = self.sail(home, node, prepare=lambda sea: sea.deaf.update(ship=99))
        self.assertEqual((result, "在获得舰船点了几次都没有反应" in message), ("failed", True))
        self.assertEqual(self.sail(home, ["formation", ("fight", 30), "ship", "advance"])[0], "done")  # 没认出战斗结果

    def test_badges_that_show_late(self):
        """大破的标记比「点击继续」晚一点出来，也要看到。"""
        def late(sea):
            probe = sea.probe

            def look():
                if sea.here == "result" and self.now - sea.blank > 1.5 and not sea.badges:
                    sea.badges.append("大破")
                return probe()
            sea.probe = look
        home = (*ONE_FIGHT, at("advance", "回港"))
        result, message = self.sail(home, [*FIGHT, "advance"], [*FIGHT, "advance"], prepare=late)
        self.assertEqual((result, "打完有舰船大破" in message, self.words()), (
            "failed", True, ["开始出征", "开始战斗", "复纵阵", "回港"]))

    def test_button_that_flickers_long_after_the_first_look(self):
        """网络不通，重试了一分多钟；其间按钮有十来秒没认出来，不能马上就停。"""
        def patchy(sea):
            sea.lost["formation"] = [["retry"]] * 12
            probe, missed = sea.probe, []

            def look():
                seen = probe()
                if sea.here == "formation" and sea.boxes and len(sea.lost["formation"]) < 2 and len(missed) < 10:
                    missed.append(1)
                    sea.boxes = UNEVEN
                return seen
            sea.probe = look
        self.assertEqual(self.sail(ONE_FIGHT, FIGHT, prepare=patchy)[0], "done")

    def test_choices_stay_with_their_node(self):
        """第一个点没录到的，不能拿第二个点的「追击」「撤退」来用。"""
        node = ["enemy", "formation", ("fight", 30), "result", "exp", "advance"]
        chase = (*ONE_FIGHT, at("advance", "前进"), at("enemy", "开始战斗"), at("formation", "梯形阵"), at("night", "追击"),
                 at("advance", "回港"))
        result, _ = self.sail(chase, ["enemy", "formation", ("fight", 30), "night", ("fight", 30), "result", "exp", "advance", *node])
        self.assertEqual(self.words(), ["开始出征", "开始战斗", "复纵阵", "放弃", "前进", "开始战斗", "梯形阵", "回港"])
        for other in ("撤退", "战术迂回"):  # 上一趟、上一个点选的，也不能拿来用：没录到就是直接打
            steps = (*BEGIN, at("enemy", other), *BEGIN, at("formation", "复纵阵"), at("advance", "回港"))
            first = ["enemy"] if other == "撤退" else ["enemy", ("sailing", 5)]
            self.assertEqual(self.sail(steps, first, node, times=1)[0], "done")
            self.assertEqual(self.words(), ["开始出征", other, "开始出征", "开始战斗", "复纵阵", "回港"])
        retreat = (*BEGIN, at("formation", "复纵阵"), at("advance", "前进"), at("enemy", "撤退"))
        self.assertEqual(self.sail(retreat, [*node, "enemy"])[0], "done")
        self.assertEqual(self.words(), ["开始出征", "开始战斗", "复纵阵", "前进", "撤退"])

    def test_detour_to_the_next_node(self):
        """迂回之后很快又是敌舰情报，中间航行的画面没认出来：是下一个点。只有一眼没认出来的，还是同一个。"""
        steps = (*BEGIN, at("enemy", "战术迂回"), at("enemy", "开始战斗"), at("formation", "复纵阵"), at("advance", "回港"))
        for gap in (("nothing", 2), ("nothing", 6), ("sailing", 3)):
            self.assertEqual(self.sail(steps, ["enemy", gap, *FIGHT[1:], "advance"])[0], "done")
            self.assertEqual(self.words(), ["开始出征", "战术迂回", "开始战斗", "复纵阵", "回港"])

        def shaky(sea):
            sea.deaf, sea.flicker = {"enemy": 1}, 5
        self.sail(steps, ["enemy", ("sailing", 5), *FIGHT[1:], "advance"], prepare=shaky)
        self.assertEqual(self.words()[:4], ["开始出征", "战术迂回", "战术迂回", "开始战斗"])
        twice = (*BEGIN, *[at("enemy", "战术迂回")] * 2, *steps[3:])  # 连着绕过两个点，都没看到航行
        self.assertEqual(self.sail(twice, ["enemy", ("nothing", 3), "enemy", ("nothing", 3), *FIGHT[1:], "advance"])[0], "done")
        self.assertEqual(self.words(), ["开始出征", "战术迂回", "战术迂回", "开始战斗", "复纵阵", "回港"])

    def test_detour_that_failed(self):
        """迂回没成，得在这个点打：阵型照下一个点的选，但打完该前进还是回港，录制里没有。"""
        steps = (*BEGIN, at("enemy", "战术迂回"), at("formation", "复纵阵"), at("advance", "回港"))
        result, message = self.sail(steps, ["enemy", *FIGHT[2:], "advance"])
        self.assertEqual((result, "该前进还是回港" in message), ("failed", True))
        self.assertEqual(self.words(), ["开始出征", "战术迂回", "复纵阵"])
        for seconds in (.5, 1, 1.5):  # 地图露出来一下，不是绕过去了
            result, message = self.sail(steps, ["enemy", ("sailing", seconds), *FIGHT[2:], "advance"])
            self.assertEqual((result, "该前进还是回港" in message), ("failed", True))
        self.assertEqual(self.sail(steps, ["enemy", ("sailing", 5), *FIGHT[2:], "advance"])[0], "done")
        self.assertEqual(self.sail(steps, ["enemy", ("sailing", 5), "enemy", *FIGHT[2:], "advance"])[0], "done")

    def test_exercises_can_go_on_with_damaged_ships(self):
        """演习里打成大破，回来还是好的：接着打下一个对手。"""
        def listed(sea):
            sea.place = RIVALS
        steps = (at("sortie", "演习", x=893, y=263), *ONE_FIGHT[1:])
        hurt = [*FIGHT[1:4], "hurt", "exp"]
        self.assertEqual(self.sail(steps, hurt, hurt, hurt, prepare=listed), ("done", "共执行 3 次"))
        both = (*steps, at("sortie", "9-5", x=772, y=447), *ONE_FIGHT[1:])  # 之后出征，出征的大破照样算

        def then_the_map(sea):
            probe = sea.probe

            def look():
                sea.place = RIVALS if len(sea.trips) == 2 else MAP
                return probe()
            sea.probe = look
        self.assertIn("先修理", self.sail(both, hurt, hurt, prepare=then_the_map, times=2)[1])
        self.assertEqual(self.words().count("开始出征"), 2)

    def test_departure_clicked_twice_while_recording(self):
        twice = (BEGIN[0], BEGIN[1], tap(3, 525, 505), BEGIN[1], *ONE_FIGHT[2:], at("advance", "回港"))
        self.assertEqual(self.sail(twice, [*FIGHT, "advance"])[0], "done")
        self.assertEqual(self.words(), ["开始出征", "开始战斗", "复纵阵", "回港"])
        second = (BEGIN[0], BEGIN[1], BEGIN[1], at("formation", "单横阵"), at("advance", "回港"))
        self.assertEqual(self.sail((*twice, *second), [*FIGHT, "advance"], [*FIGHT, "advance"], times=1)[0], "done")
        self.assertEqual(self.words()[4:], ["开始出征", "开始战斗", "单横阵", "回港"])

    def test_advancing_without_a_recorded_departure_is_refused(self):
        """第二趟没录到「开始出征」：那一趟不会看着画面打，也就不知道有没有大破。一下都不点。"""
        steps = (*TWO_FIGHTS, BEGIN[0], tap(2, 500, 785), at("formation", "单横阵"), at("advance", "前进"))
        result, message = self.sail(steps, [*FIGHT, "advance"], times=1)
        self.assertEqual((result, "少了「开始出征」" in message, self.presses), ("failed", True, []))
        self.assertEqual(self.sail((*TWO_FIGHTS, BEGIN[0]), [*FIGHT, "advance", *FIGHT, "advance"], times=1)[0], "done")
        merged = tuple(replace(step, page="", button="") if step.button == "前进" else step for step in TWO_FIGHTS)
        result, message = self.sail(merged, [*FIGHT, "advance"])
        self.assertEqual((result, "少了一次「前进」" in message, self.presses), ("failed", True, []))
        merged = (*BEGIN, at("enemy", "开始战斗"), tap(.5, 741, 669), tap(45, 622, 525), at("enemy", "开始战斗"), at("formation", "复纵阵"))
        result, message = self.sail(merged, [*FIGHT, "advance"])  # 第一仗的阵型也没认出来
        self.assertEqual((result, "少了一次「前进」" in message, self.presses), ("failed", True, []))
        for first in (at("enemy", "开始战斗"), at("enemy", "战术迂回")):
            once = (*BEGIN, first, at("enemy", "开始战斗", 12.0 if first.button == "战术迂回" else 9.0), at("formation", "复纵阵", 9.0), at("advance", "回港"))
            self.assertEqual(cannot_play(once), "")
        result, message = self.sail((at("advance", "前进"), at("formation", "复纵阵")), times=1)  # 从半路开始录的
        self.assertEqual((result, "少了「开始出征」" in message, self.presses), ("failed", True, []))
        campaign = (at("formation", "复纵阵"), at("formation", "单横阵", 40.0))  # 战役打两场，没有出征，照时间点
        self.assertEqual((self.play(*campaign, page="sortie")[0], len(self.presses)), ("done", 2))

    def test_no_click_after_you_step_in(self):
        """正在认画面的时候你点了游戏，或者点了「停止」：这一下就不点了。"""
        create, case = recorder_mod.Player, self

        class Remembered(create):
            def __init__(self, *args, **options):
                super().__init__(*args, **options)
                case.player = self

        def step_in(sea):
            probe, looks = sea.probe, []

            def look():
                status = probe()
                if sea.here == "advance" and sea.boxes:
                    looks.append(1)
                    if len(looks) == number:
                        flag()
                return status
            sea.probe = look
        fast = (*ONE_FIGHT, at("advance", "回港", 0.2))
        for flag, result in ((lambda: setattr(self.player, "_meddled", True), "failed"), (lambda: self.player._stop.set(), "stopped")):
            for number in (1, 2):
                with mock.patch.object(base, "Player", Remembered):
                    self.assertEqual(self.sail(fast, [*FIGHT, "advance"], prepare=step_in)[0], result)
                self.assertEqual(self.words()[-1], "复纵阵")

    def test_the_network_note_goes_away(self):
        self.sail(ONE_FIGHT, FIGHT, prepare=lambda sea: sea.lost.update(formation=[["retry"]]))
        notes = [data["message"] for kind, data in self.events if kind == "progress"]
        bad = next(i for i, note in enumerate(notes) if "网络不通" in note)
        self.assertIn("在后台执行", notes[bad + 1])

    def test_dialog_that_is_just_closing(self):
        """上一步点了「确认」，对话框过一会儿才关：等它。一直不关的才停。"""
        steps = (tap(1, 405, 505), *ONE_FIGHT)
        for seconds, result in ((1.2, "done"), (6, "done"), (999, "failed")):
            def confirming(sea):
                pressed = sea.pressed

                def press():
                    if len(self.presses) == 1:
                        sea.here, sea.until, sea.route = "ask", self.now + seconds, ["map"]
                    else:
                        pressed()
                self.on_press = press
            self.assertEqual(self.sail(steps, FIGHT, prepare=confirming)[0], result)
            self.assertNotIn("ask", [here for here, _ in self.game.clicked])

    def test_stops_at_dialogs_it_does_not_know(self):
        for route, text in ((["dock"], "船坞满了"), (["ask"], "没见过的对话框"), ([*FIGHT, "ask"], "没见过的对话框"),
                            ([("sailing", 4), "ask"], "没见过的对话框")):
            result, message = self.sail(ONE_FIGHT, route)
            self.assertEqual((result, text in message, self.game.saved[-1]), ("failed", True, "sortie-stopped"))
            self.assertNotIn(self.game.clicked[-1][0], ("dock", "ask"))

    def test_bad_network(self):
        """提示盖住「前进 / 回港」之后又回到那里，还是录下的那一个。"""
        node = ["enemy", "formation", ("fight", 30), "result", "exp"]
        result = self.sail(TWO_FIGHTS, [*node, "advance", "retry", "retry", "advance", *node, "advance"])
        self.assertEqual(result[0], "done")
        self.assertEqual(self.words(), ["开始出征", "开始战斗", "复纵阵", "前进", "重试", "重试", "前进", "开始战斗", "梯形阵", "回港"])
        result = self.sail(TWO_FIGHTS, [*node, "advance", "retry", "retry", ("nothing", 4), "advance", *node, "advance"])
        self.assertEqual((result[0], self.words()[3:7]), ("done", ["前进", "重试", "重试", "前进"]))
        self.assertEqual(self.sail(ONE_FIGHT, ["enemy", ("reconnect", 60), "formation", ("fight", 30), "result"])[0], "done")
        result, message = self.sail(ONE_FIGHT, ["retry"], prepare=lambda sea: sea.deaf.update(retry=99))
        self.assertIn("网络不通", message)

    def test_waits_for_a_long_battle_but_not_for_ever(self):
        self.assertEqual(self.sail(ONE_FIGHT, ["enemy", "formation", ("fight", 240), "result"])[0], "done")
        self.assertEqual(self.sail(ONE_FIGHT, ["formation", ("sailing", 200), ("battle", 200), "result"])[0], "done")
        result, message = self.sail(ONE_FIGHT, ["formation", *[("battle", 9), ("fight", 9)] * 40])  # 一直在同一场战斗里
        self.assertEqual((result, "等了 5 分钟" in message), ("failed", True))
        result, message = self.sail(ONE_FIGHT, ["enemy", "formation", ("nothing", 9999)])
        self.assertEqual((result, "等了 5 分钟" in message), ("failed", True))
        result, message = self.sail(ONE_FIGHT, [*FIGHT, ("nothing", 9999)], prepare=self.allow_taps)
        self.assertEqual((result, len(self.game.after)), ("failed", 2 * recorder_mod.TAPS))

    def allow_taps(self, sea):
        """战斗结果之后认不出的画面，只点「点击继续」那个地方，点几下没用就等着。"""
        sea.after, pressed = [], sea.pressed

        def keep():
            pressed()
            if sea.clicked[-1][0] == "nothing":
                sea.clicked.pop()
                _, x, y = self.presses[-1][1][0]
                sea.after.append((x, y))
                self.assertAlmostEqual((x - base.GAME.x) / W, CONTINUE_SPOT[0])
        self.on_press = keep

    def test_flickering_text_changes_nothing(self):
        node = ["enemy", "formation", ("fight", 30), "result", "exp"]
        for every in (3, 4, 5):
            result = self.sail(TWO_FIGHTS, [*node, "advance", *node, "advance"],
                               prepare=lambda sea: setattr(sea, "flicker", every))
            self.assertEqual(result[0], "done")
            self.assertEqual([word for word in self.words() if word], [
                "开始出征", "开始战斗", "复纵阵", "前进", "开始战斗", "梯形阵", "回港"])

    def test_flicker_after_a_swallowed_click(self):
        """点了没反应，中间又有一眼没认出来：再点的还是同一个，不是下一个点的。"""
        def shaky(sea):
            sea.deaf, sea.flicker = {"formation": 2, "advance": 1}, 4
        node = ["formation", ("fight", 30), "result", "exp"]
        self.assertEqual(self.sail(TWO_FIGHTS, [*node, "advance", *node, "advance"], prepare=shaky)[0], "done")
        self.assertEqual(self.words(), ["开始出征", *["复纵阵"] * 3, *["前进"] * 2, "梯形阵", "回港"])

    def test_one_wrong_look_is_not_enough(self):
        """一眼认成了对话框（画面切换到一半），再看一眼就没有了：不停。"""
        def flash(sea):
            probe, seen = sea.probe, []

            def look():
                status = probe()
                if sea.here == "fight" and not seen:
                    seen.append(1)
                    sea.boxes = ASK
                return status
            sea.probe = look
        self.assertEqual(self.sail(ONE_FIGHT, FIGHT, prepare=flash)[0], "done")

    def test_buttons_that_can_not_be_read(self):
        """「点击继续」的位置是固定的，没认出来也能点；阵型没认出来就不点。"""
        self.assertEqual(self.sail(ONE_FIGHT, ["formation", ("fight", 30), "early", "exp"])[0], "done")
        rows = [box for box in FORMATION if box.text != "复纵阵/"]
        with mock.patch.dict(SCREENS, formation=rows):  # 只有它没认出来：上下几行认出来了，就知道它在哪里
            self.assertEqual(self.sail(ONE_FIGHT, FIGHT)[0], "done")
        partly = UNEVEN
        with mock.patch.dict(SCREENS, formation=partly):
            result, message = self.sail(ONE_FIGHT, FIGHT)
            self.assertEqual((result, "没有找到「复纵阵」" in message, self.words()[-1]), ("failed", True, "开始战斗"))
        old = complete_pages(tuple(old_recording()), "sortie", (1051.0, 820.0))  # 只记了位置的，也一样等按钮认出来
        with mock.patch.dict(SCREENS, partly=partly):
            self.assertEqual(self.sail(old, ["enemy", ("partly", 4), *FIGHT[2:], "advance"])[0], "done")
            self.assertEqual(self.words(), ["开始出征", "开始战斗", "复纵阵", "回港"])
            result, message = self.sail(old, ["enemy", "partly"])
            self.assertEqual((result, "录下的位置对不上" in message, self.words()[-1]), ("failed", True, "开始战斗"))

    def test_another_map_is_refused(self):
        other = page(*TABS, ("第八章", .09, .37), ("第九章", .09, .43), ("8-1/某处", .82, .24))
        nowhere = page(*TABS, ("第八章", .09, .37), ("第九章", .09, .43))
        for place, text in ((other, "录制时出征的是 9-5，现在选的是 8-1"), (nowhere, "没认出现在选的是什么，录制时是 9-5")):
            result, message = self.sail(ONE_FIGHT, FIGHT, prepare=lambda sea: setattr(sea, "place", place))
            self.assertEqual((result, text in message, self.presses), ("failed", True, []))

    def test_slow_page_is_waited_for(self):
        """出征准备 20 秒才打开：不能在出征页上点「开始出征」的位置。"""
        def slow(sea):
            go = sea.go
            sea.go = lambda here=None: go(("nothing", 20)) or sea.route.insert(0, "fleet") if here == "fleet" else go(here)
            probe = sea.probe

            def look():
                status = probe()
                if sea.boxes is FLEET:
                    shown.append(self.now)
                return status
            sea.probe = look
        shown = []
        self.assertEqual(self.sail(ONE_FIGHT, FIGHT, prepare=slow)[0], "done")
        self.assertEqual(self.game.clicked[:2], START)
        self.assertGreaterEqual(self.presses[1][0] - shown[0], recorder_mod.REACT_SECONDS)

    def test_window_that_moves_or_changes_size(self):
        """看完画面到点下去之间窗口缩放了，就重新看过再点。"""
        looks = []

        def scale(sea):
            probe = sea.probe

            def look():
                if sea.here == "formation" and self.now >= sea.blank:
                    looks.append(1)
                if len(looks) == recorder_mod.SURE_LOOKS:  # 看完这一眼就要点了
                    looks.append(1)
                    sea.win = types.SimpleNamespace(**{**vars(self.window), "width": 900.0})
                    sea.scale = W / 900
                    return probe()
                sea.win, sea.scale = self.window, 1.0
                return probe()
            sea.probe = look
        self.assertEqual(self.sail(ONE_FIGHT, FIGHT, prepare=scale)[0], "done")
        self.assertEqual(self.words(), ["开始出征", "开始战斗", "复纵阵"])

    def test_window_that_goes_away_between_looking_and_clicking(self):
        """窗口回来时画面可能已经变了，要重新看过再点。"""
        def hide(sea):
            probe = sea.probe

            def look():
                status = probe()
                if sea.here == "formation" and self.now - sea.blank > 1.5 and not away:
                    away.append(self.now + 5)
                    sea.here = "enemy"
                return status
            sea.probe = look
        away = []
        with mock.patch.object(recorder_mod, "find_game_window", lambda _: self.window if not away or self.now > away[0] else None):
            self.assertEqual(self.sail(ONE_FIGHT, FIGHT, prepare=hide)[0], "done")
        self.assertEqual(self.words(), ["开始出征", "开始战斗", "开始战斗"])

    def test_steps_after_coming_home_are_done(self):
        home = (*ONE_FIGHT, at("advance", "回港"), at("sortie", "9-5", x=772, y=447))
        self.assertEqual(self.sail(home, [*FIGHT, "advance"])[0], "done")
        self.assertEqual(self.game.clicked[-1], ("map", ""))
        supply = (*home, at("sortie_prepare", "", x=323, y=596), at("sortie_prepare", "", x=30, y=60))  # 回来之后补给、退出
        with mock.patch.object(Sea, "pressed", self.leaving(Sea.pressed)):
            self.assertEqual(self.sail(supply, FIGHT, FIGHT)[0], "done")

    def test_a_damaged_fleet_is_not_sent_out_by_the_next_steps(self):
        """后面还录了别的，可能是修理，但修的不一定是大破的那一艘：下一次「开始出征」之前都要停。"""
        home = (*ONE_FIGHT, at("advance", "回港"))
        hurt = ["formation", ("fight", 30), "hurt", "exp", "red"]
        again = (*BEGIN, at("formation", "单横阵"), at("advance", "回港"))
        repair = at("sortie_prepare", "", x=460, y=596)
        for steps, times in (((*home, at("sortie", "9-5", x=300, y=300)), 2), ((*home, tap(1, 300, 300)), 2), ((*home, *again), 1),
                             ((*home, again[0], repair, *again[1:]), 1)):
            result, message = self.sail(steps, hurt, [*FIGHT, "advance"], times=times)
            self.assertEqual((result, "先修理，再接着执行" in message, self.words().count("开始出征")), ("failed", True, 1))
            self.assertEqual(self.sail(steps, [*FIGHT, "advance"], [*FIGHT, "advance"], times=times)[0], "done")

    def test_repairs_on_the_fleet_page(self):
        """录了「快速修理」的：大破的标记还在时也照点，修好了再出征；修不好就不出征。"""
        broken = page(*((b.text, b.x / W, b.y / W) for b in FLEET), ("大破", .22, .35))
        steps = (BEGIN[0], at("sortie_prepare", "", x=460, y=596), at("sortie_prepare", "", x=231, y=368), *ONE_FIGHT[1:])
        for seconds, done in ((0.3, True), (4, True), (999, False)):
            def fix(sea):
                go, pressed = sea.go, sea.pressed
                sea.go = lambda here=None: go("broken" if here == "fleet" else here)

                def press():
                    _, x, y = self.presses[-1][1][0]
                    if sea.here != "broken":
                        pressed()
                    elif (x - base.GAME.x, y - base.GAME.y) == (231, 368):
                        sea.until, sea.route, sea.go = self.now + seconds, ["fleet"], go
                self.on_press = press
            with mock.patch.dict(SCREENS, broken=broken):
                result, message = self.sail(steps, FIGHT, prepare=fix)
            self.assertEqual((result == "done", "有舰船大破，没有出征" in message), (done, not done), message)
            self.assertEqual(("fleet", "开始出征") in self.game.clicked, done)

    @staticmethod
    def leaving(pressed):
        def press(sea):
            pressed(sea)
            _, x, y = sea.case.presses[-1][1][0]
            if sea.here == "fleet" and (x - base.GAME.x, y - base.GAME.y) == (30, 60):
                sea.go("map")
        return press

    def test_recordings_without_a_sortie_are_played_as_before(self):
        self.assertEqual(self.play(at("home", ""), at("expedition", "")), ("done", "共执行 1 次"))

    def test_two_trips_in_one_recording(self):
        """第一趟比录制时多一个点，也不会用到第二趟录下的选择。"""
        second = (at("sortie", "9-5", x=772, y=447), at("sortie_prepare", DEPART, 2.0, 900, 785), at("formation", "单横阵"),
                  at("advance", "回港"))
        node = ["formation", ("fight", 30), "result", "exp"]
        result = self.sail((*ONE_FIGHT, *second), [*node, "enemy", *node], [*node, "advance"], times=1)
        self.assertEqual(result[0], "done")
        self.assertEqual(self.words(), ["开始出征", "复纵阵", "开始战斗", "复纵阵", "开始出征", "单横阵", "回港"])

    def test_damage_marks_that_show_up_late_count(self):
        """战斗结果的动画还没放完时没有大破的标记，多看几眼才看得到。"""
        result, message = self.sail(TWO_FIGHTS, ["formation", ("fight", 30), ("early", 1.5), "hurt", "exp", "advance"])
        self.assertEqual((result, "有舰船大破" in message), ("failed", True))
        self.assertIn("有舰船大破", self.sail(TWO_FIGHTS, [*FIGHT[1:4], ("result", 1.6), "hurt", "exp", "advance"])[1])
        for seconds in (3, 7):  # 动画再长一点，也不急着点：点早了就看不到标记了
            result, message = self.sail(TWO_FIGHTS, ["formation", ("fight", 30), ("early", seconds), "hurt", "exp", "advance"])
            self.assertEqual((result, "有舰船大破" in message), ("failed", True))
            self.assertNotIn("early", [here for here, _ in self.game.clicked])
        home = (*ONE_FIGHT, at("advance", "回港"))  # 标题没认出来的，走到死路直接回来的，也要算
        self.assertIn("先修理", self.sail(home, ["formation", ("fight", 30), "untitled"], FIGHT)[1])
        result, message = self.sail(TWO_FIGHTS, ["formation", ("fight", 30), ("early", 2.0), "exp", "advance"])
        self.assertEqual((result, "没看清战斗结果" in message), ("failed", True))

    def test_no_departure_is_noticed(self):
        result, message = self.sail(ONE_FIGHT, [])
        self.assertEqual((result, "没有出发" in message), ("failed", True))

    def test_stop_button_works_at_sea(self):
        def stop(sea):
            probe = sea.probe
            sea.probe = lambda: (self.player._stop.set() if sea.here == "fight" else None) or probe()
        create, case = recorder_mod.Player, self

        class Remembered(create):
            def __init__(self, *args, **options):
                super().__init__(*args, **options)
                case.player = self
        with mock.patch.object(base, "Player", Remembered):
            self.assertEqual(self.sail(ONE_FIGHT, FIGHT, prepare=stop)[0], "stopped")


class RecordingPagesTests(base.RecordCase):
    def click_on(self, boxes, x, y):
        self.shown[:] = [types.SimpleNamespace(**{**vars(box), "x": box.x * 2, "y": box.y * 2}) for box in boxes]  # 两倍清晰度
        self.click(base.GAME.x + x, base.GAME.y + y)
        for thread in self.recorder._reading:
            thread.join()

    def test_remembers_page_and_button(self):
        self.game.pages, saved = ["sortie"], []
        self.game.save = saved.append
        self.start()
        for boxes, x, y in ((SHIP, 500, 400), (MAP, 772, 447), (FLEET, 900, 785), (SAILING, 500, 400), (ENEMY, 933, 773),
                            (ENEMY, 100, 300), (FORMATION, 598, 368), ([], 500, 400), (RESULT, 700, 400), (ADVANCE, 702, 514)):
            self.click_on(boxes, x, y)
        recording = self.recorder.finish("9-5")
        pages = [(step.page, step.button) for step in recording.steps]
        self.assertEqual(pages, [
            ("", ""), ("sortie", "9-5"), ("sortie_prepare", "开始出征"), ("", ""), ("enemy", "开始战斗"), ("", ""),
            ("formation", "复纵阵"), ("", ""), ("", ""), ("advance", "回港")])
        self.assertEqual((recording.sails, saved), (True, ["record-unknown"]))  # 出征之前认不出的不存
        again = Recording.from_dict(recording.to_dict())
        self.assertEqual([(step.page, step.button) for step in again.steps], pages)

    def shot(self, boxes):
        """录制时截下的一张图，两倍清晰度。"""
        return types.SimpleNamespace(shape=(1640, 2102, 3), boxes=[
            types.SimpleNamespace(**{**vars(box), "x": box.x * 2, "y": box.y * 2}) for box in boxes])

    def label(self, before, late, x, y):
        """点之前隔 0.3 秒截的几张，和点的时候截的一张；返回记下的画面和按钮。"""
        self.start()
        self.recorder._frames.extend((self.now + 1.0 - 0.3 * i, self.shot(boxes)) for i, boxes in reversed([*enumerate(reversed(before))]))
        self.recorder._frames.append((self.now + 1.05, self.shot(RETRY)))  # 点完之后截的不算
        self.shown[:] = self.shot(late).boxes
        self.click(base.GAME.x + x, base.GAME.y + y)
        for thread in self.recorder._reading:
            thread.join()
        step, = self.recorder.finish("x").steps
        return step.page, step.button

    def test_looks_at_the_picture_from_before_the_click(self):
        """点完马上就换了画面，点的时候才截就晚了；画面刚刚出来的，点之前的又太早。"""
        blank, row = [], (741, 669)
        for before, late, spot, expected in (
            ([FORMATION, FORMATION], blank, row, ("formation", "单横阵")),
            ([ENEMY, SLIDING], blank, row, ("formation", "单横阵")),
            ([FORMATION, blank], blank, row, ("formation", "单横阵")),  # 截的那一刻已经在换画面了
            ([ENEMY, blank], SLIDING, row, ("formation", "单横阵")),
            ([blank, ENEMY], FORMATION, row, ("formation", "单横阵")),
            ([SAILING, SAILING], ENEMY, (946, 788), ("enemy", "开始战斗")),
            ([MAP, MAP], FLEET, (925, 778), ("sortie", "9-5")),  # 点的是地图，不是「开始出征」
            ([EXP, EXP], ADVANCE, (357, 515), ("", "")),  # 点掉战斗经验的，不是「前进」
            ([SHIP, SHIP], ADVANCE, (357, 515), ("", "")),
            ([ADVANCE, ADVANCE], blank, (357, 515), ("advance", "前进")),
            ([BATTLE, SAILING], blank, row, ("", "")),
            ([], FORMATION, row, ("formation", "单横阵")),
            ([FLEET, FLEET], blank, (300, 600), ("sortie_prepare", "")),
            ([blank], MAP, (772, 447), ("sortie", "9-5")),
            ([MAP, blank], FLEET, (925, 778), ("sortie_prepare", "开始出征")),  # 点的时候地图已经不在了
            ([EXP, blank], ADVANCE, (357, 515), ("", "")),
            ([ADVANCE, SAILING], blank, (357, 515), ("", "")),  # 更早的那张是上一个画面
            ([FORMATION, blank, blank], ENEMY, row, ("", "")),
        ):
            with self.subTest(before=len(before), expected=expected):
                self.assertEqual(self.label(before, late, *spot), expected)

    def second(self, gap, frames, late, x, y):
        """点了一下，松开 gap 秒后又点一下。frames：离第一下松开多少秒开始截的、截到什么。返回第二下记下的画面和按钮。"""
        self.start()
        self.shown[:] = []
        self.click(base.GAME.x + 300, base.GAME.y + 600)
        for thread in self.recorder._reading:
            thread.join()
        self.recorder._frames.clear()
        self.recorder._frames.extend((self.now + offset, self.shot(boxes)) for offset, boxes in frames)
        self.shown[:] = self.shot(late).boxes
        self.click(base.GAME.x + x, base.GAME.y + y, after=gap)
        for thread in self.recorder._reading:
            thread.join()
        self.assertEqual(len(self.recorder.tracker.steps), 2)
        scene = self.recorder._pages.get(1)
        self.recorder.finish("x")
        if scene is None:
            return "", ""
        return scene[0].page, scene[0].hit(*scene[1:]) or scene[0].place

    def test_quick_clicks_do_not_look_at_the_page_before(self):
        """上一下之前截的图是上一个画面，不能拿来说明这一下点的是什么。"""
        forward, home = (357, 515), (702, 514)
        for gap, frames, late, spot, expected in (
            (0.4, [(-0.2, ADVANCE), (0.1, SAILING)], [], forward, ("unknown", "")),  # 点了「前进」又点一下：只前进了一次
            (0.4, [(-0.2, ADVANCE)], SAILING, forward, ("sailing", "")),
            (0.5, [(-0.2, MAP), (0.1, [])], FLEET, (925, 778), ("sortie_prepare", "开始出征")),  # 画面刚出来就点了
            (0.5, [(-0.2, EXP), (0.1, SAILING)], ADVANCE, home, ("advance", "回港")),
            (0.4, [(0.0, ENEMY), (0.3, FORMATION)], [], (741, 669), ("formation", "单横阵")),
            (0.4, [(0.0, FORMATION), (0.3, [])], [], (741, 669), ("formation", "单横阵")),
            (0.4, [(0.0, MAP)], [], (300, 600), ("unknown", "")),  # 地图多半已经在换了，不能说还在出征页
            (1.5, [(0.0, MAP), (1.2, MAP)], [], (300, 600), ("sortie", "9-5")),
        ):
            with self.subTest(gap=gap, expected=expected):
                self.assertEqual(self.second(gap, frames, late, *spot), expected)

    def test_pictures_that_look_the_same_are_read_once(self):
        reads = []
        with mock.patch.object(recorder_mod, "read_screen", lambda img: (reads.append(1), (img.boxes, None))[1]):
            self.label([SAILING, SAILING], SAILING, 741, 669)
            self.assertEqual(len(reads), 1)
            self.label([FORMATION, SAILING], ENEMY, 741, 669)
            self.assertEqual(len(reads), 3)  # 前一张上点中了，后面的不用再认

    def test_keeps_taking_pictures_while_recording(self):
        case, naps = self, []

        def sleep(seconds):
            naps.append(seconds)
            if len(naps) == 9:
                case.recorder.listening = False
        self.start()
        shots = iter([*range(4), recorder_mod.CaptureError("截不到"), *range(5, 20)])

        def capture(win):
            self.assertIs(win, self.recorder.win)
            self.now += 0.1
            shot = next(shots)
            if isinstance(shot, Exception):
                raise shot
            return shot, 2.0
        began = self.now
        self.assertTrue(self.watching.wait(5))  # 开始录就开始截
        with mock.patch.object(recorder_mod, "capture", capture), mock.patch.object(recorder_mod.time, "sleep", sleep):
            self.watch(self.recorder)
        self.assertEqual([shot for _, shot in self.recorder._frames], [3, 5, 6, 7, 8])
        self.assertAlmostEqual(self.recorder._frames[-1][0], began + 0.8)
        self.assertTrue(all(0.05 <= nap <= recorder_mod.FRAME_SECONDS for nap in naps))

    def test_says_so_when_the_formation_was_not_read(self):
        """录完就说，别等执行到那里才停下。"""
        for boxes, warned in ((FORMATION, False), ([], True)):
            self.start()
            for shown, x, y, after in ((MAP, 772, 447, 1), (FLEET, 925, 778, 1), (ENEMY, 946, 788, 5), (boxes, 300 if warned else 741, 669, 1),
                                       (RESULT, 500, 500, 40)):
                self.shown[:] = self.shot(shown).boxes
                self.click(base.GAME.x + x, base.GAME.y + y, after=after)
                for thread in self.recorder._reading:
                    thread.join()
            self.recorder.finish("x")
            self.assertEqual("没认出你选的是哪个阵型" in self.recorder.note, warned)

    def test_retry_is_not_recorded(self):
        """执行时会自己点「重试」，录下来就会点在别的东西上。"""
        self.start()
        for boxes, x, y in ((MAP, 772, 447), (RETRY, 525, 505), (FLEET, 900, 785)):
            self.click_on(boxes, x, y)
        self.assertEqual([step.page for step in self.recorder.finish("9-5").steps], ["sortie", "sortie_prepare"])
        self.start()
        self.click_on(RETRY, 525, 505)
        self.assertIsNone(self.recorder.finish("只有重试"))

    def test_failed_picture_does_not_spoil_the_recording(self):
        self.start()
        with mock.patch.object(recorder_mod, "capture", side_effect=recorder_mod.CaptureError("截不到")):
            self.click_on(MAP, 772, 447)
        self.assertEqual([(step.page, step.button) for step in self.recorder.finish("x").steps], [("", "")])

    def test_slow_reading_never_holds_up_the_recording(self):
        """认字很慢、又点得很快：最多同时认 8 张，结束时也不久等。"""
        gate, self.recorder = threading.Event(), None
        self.addCleanup(gate.set)
        self.start()
        with mock.patch.object(recorder_mod, "read_screen", lambda img: (gate.wait(5), None)[1:] * 2), \
                mock.patch.object(recorder_mod, "READING_PATIENCE", 0.02):
            for _ in range(20):
                self.click(600, 450, after=0.1)
            self.assertEqual(len(self.recorder._reading), recorder_mod.MAX_READING)
            began = time.monotonic()
            self.assertEqual(len(self.recorder.finish("x").steps), 20)
            self.assertLess(time.monotonic() - began, 2)
