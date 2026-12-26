"""图形界面的进程内测试。

窗口和控件是真的，但不显示出来；后台运行、系统权限、开机自启、菜单栏图标和弹窗都用替身，
配置和日志写在临时目录里。不会点击游戏，也不会改动真实设置。
"""
import calendar
import csv
import gc
import json
import logging
import tempfile
import time
import types
import unittest
import weakref
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

try:
    import AppKit as kit
    import objc
    from Foundation import (
        NSDate, NSIntersectionRect, NSMakeRange, NSNotFound, NSRunLoop, NSUndoManagerDidUndoChangeNotification,
    )

    import gui
    from wsgr_bot import calendar_ui, recordings_ui, ui_kit, ui_pages
    from wsgr_bot.recording import Recording, Step
except ImportError as exc:
    raise unittest.SkipTest(f"没有图形界面所需的依赖：{exc}")

GRANTED = {"屏幕录制": True, "辅助功能": True, "模拟输入": True}
CONFIG = {
    "bundle_id": "com.example.game",
    "expeditions": [
        {"fleet": 5, "chapter": "第八章", "name": "特遣舰队巡航", "enabled": True},
        {"fleet": 6, "chapter": "第五章", "name": "航空援护", "enabled": True},
        {"fleet": 7, "chapter": "第四章", "name": "突破封锁线", "enabled": False},
        {"fleet": 8, "chapter": "第二章", "name": "护航任务", "enabled": True},
    ],
    "schedule": {"mode": "always", "windows": ["08:00-12:00", "22:00-02:00"]},
    "collect_delay_minutes": [1, 5],
    "retention_hours": 24,
    "ui": {"done_words": ["收获奖励"]},
    "notifications": {"macos_enabled": True, "webhook_url": "", "extra": "保留"},
}


class FakeRunner:
    """只记录收到的命令。"""

    def __init__(self, cfg, schedule, *, dry_run=False, once=False, on_event=None, game_use=None):
        self.cfg, self.schedule, self.dry_run, self.once, self.emit = cfg, schedule, dry_run, once, on_event
        self.game_use, self.background = game_use, cfg["background_clicks"]
        self.calls, self.paused, self.alive, self.exit_code = [], False, False, None

    def start(self):
        self.alive = True

    def stop(self):
        self.calls.append("stop")

    def join(self, timeout=None):
        self.calls.append("join")

    def is_running(self):
        return self.alive

    def pause(self, seconds=None):
        self.paused = True
        self.calls.append(("pause", seconds))

    def resume(self):
        self.paused = False
        self.calls.append("resume")

    def check_now(self):
        self.calls.append("check_now")
        return True

    def update_config(self, cfg, schedule, *, dry_run=None):
        self.cfg, self.schedule, self.dry_run = cfg, schedule, dry_run
        self.calls.append("update_config")

    def finish(self, exit_code):
        self.alive, self.exit_code = False, exit_code


class FakeStatusBar:
    """不往真正的菜单栏里放图标。"""

    def __init__(self):
        self.title, self.picture, self.removed = "", None, False
        self.button = lambda: types.SimpleNamespace(
            setTitle_=lambda text: setattr(self, "title", text), setToolTip_=lambda text: None,
            setImage_=lambda image: setattr(self, "picture", image), setImagePosition_=lambda place: None,
            image=lambda: self.picture)

    systemStatusBar = statusItemWithLength_ = lambda self, *args: self

    def setMenu_(self, menu):
        self.menu = menu

    def removeStatusItem_(self, item):
        self.removed = True


class GuiTestCase(unittest.TestCase):
    config = CONFIG
    log_text = ""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "logs").mkdir()
        (self.root / "logs" / "wsgr.log").write_text(self.log_text, encoding="utf-8")
        self.config_path = self.root / "config.json"
        self.config_path.write_text(json.dumps(self.config, ensure_ascii=False), encoding="utf-8")
        self.write_stats({})

        self.permissions, self.login = dict(GRANTED), True
        self.alerts, self.opened, self.runners, self.timers, self.errors = [], [], [], [], []
        self.alert_answer = False
        self.login_result = (True, "已设置")
        self.bar = FakeStatusBar()

        def make_runner(*args, **kwargs):
            self.runners.append(FakeRunner(*args, **kwargs))
            return self.runners[-1]

        def show_alert(title, message, **kwargs):
            self.alerts.append(title)
            return self.alert_answer

        def after(seconds, callback, *, repeats=False):
            timer = types.SimpleNamespace(seconds=seconds, fire=callback, live=True, repeats=repeats)
            timer.invalidate = lambda: setattr(timer, "live", False)
            self.timers.append(timer)
            return timer

        for target, name, value in (
            (gui, "PROJECT_DIR", self.root), (gui, "CONFIG_PATH", self.config_path), (gui, "Runner", make_runner),
            (gui, "AppHelper", types.SimpleNamespace(callAfter=lambda function, *args: function(*args))),
            (gui, "after", after), (gui, "show_alert", show_alert), (calendar_ui, "show_alert", show_alert),
            (gui, "open_path", lambda path: self.opened.append(path)),
            (gui.permissions, "all_status", lambda: dict(self.permissions)),
            (gui.autostart, "is_enabled", lambda: self.login),
            (gui.autostart, "set_enabled", lambda enabled, **kwargs: self.login_result),
            (gui.Assistant, "show_window", lambda assistant: self.opened.append("window")),
            (kit, "NSStatusBar", self.bar),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        # 按钮回调里的异常只会写日志，这里收集起来，测试结束时检查
        handlers = list(gui.log.handlers)
        catcher = logging.Handler(logging.ERROR)
        catcher.emit = lambda record: self.errors.append(record.getMessage())
        gui.log.addHandler(catcher)
        gui.log.setLevel(logging.INFO)
        self.addCleanup(lambda: setattr(gui.log, "handlers", handlers))

        kit.NSApplication.sharedApplication()
        self.delegate = gui.AppDelegate.alloc().init()
        self.launch()

    def launch(self):
        self.app = self.delegate.assistant = gui.Assistant(self.delegate)
        self.app.launch()
        self.addCleanup(self.app.game_use.close)

    def reopen(self, **changes):
        """改一改配置文件，重新打开软件。"""
        self.config_path.write_text(json.dumps({**self.config, **changes}, ensure_ascii=False), encoding="utf-8")
        self.app.window.close()
        self.launch()

    def tearDown(self):
        self.assertEqual(self.errors, [])
        self.app.window.close()

    # ----- 模拟操作 -----
    def write_stats(self, days):
        (self.root / "logs" / "stats.json").write_text(json.dumps(days), encoding="utf-8")

    def saved(self):
        return json.loads(self.config_path.read_text(encoding="utf-8"))

    def click(self, control):
        self.assertTrue(control.isEnabled(), "按钮不可点")
        self.assertFalse(control.isHidden(), "按钮没有显示")
        control.sendAction_to_(control.action(), control.target())

    def toggle(self, control, value):
        ui_kit.set_on(control, value)
        self.click(control)

    def type(self, field, text):
        field.setStringValue_(text)
        kit.NSNotificationCenter.defaultCenter().postNotificationName_object_(
            kit.NSControlTextDidChangeNotification, field)

    def write(self, field, text):
        """像用户那样在输入框里打字：经过系统的编辑器，可以撤销。"""
        if field.currentEditor() is None:
            self.app.window.makeFirstResponder_(field)
            field.currentEditor().undoManager().removeAllActions()
        field.currentEditor().selectAll_(None)
        field.currentEditor().insertText_replacementRange_(text, NSMakeRange(NSNotFound, 0))
        field.currentEditor().breakUndoCoalescing()
        self.let_system_work()

    def let_system_work(self):
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.01))

    def press(self, action):
        kit.NSApplication.sharedApplication().sendAction_to_from_(action, self.app.window, None)
        self.let_system_work()

    def choose(self, popup, title):
        popup.selectItemWithTitle_(title)
        self.click(popup)

    def segment(self, control, key):
        control.select(key)
        self.click(control.view)

    def start(self, once=False):
        self.click(self.app.overview.buttons["once" if once else "start"])
        return self.runners[-1]

    def visible_buttons(self):
        return {name: bool(button.isEnabled()) for name, button in self.app.overview.buttons.items()
                if not button.isHidden()}

    def bar_text(self):
        return None if self.app.save_bar.view.isHidden() else self.app.save_bar.text.stringValue()

    def title(self):
        return self.app.overview.title.stringValue()


class WSTestAlert(kit.NSAlert):
    """真的弹窗，只是不显示出来，直接给出回答。"""

    def runModal(self):
        WSTestAlert.shown = (self.messageText(), self.informativeText(), self.alertStyle(),
                             [(button.title(), button.keyEquivalent()) for button in self.buttons()])
        return WSTestAlert.answer


REDRAWS = []  # 窗口不显示时，系统的 needsDisplay 不准，改为记录控件自己要求的重画
WATCHED = {
    kind: type(f"WSTest{kind.__name__}", (kind,), {"setNeedsDisplay_": lambda self, value: REDRAWS.append(value)})
    for kind in (ui_kit.WSDot, ui_kit.WSPill, ui_kit.WSProgressBar, ui_kit.WSBarChart, ui_kit.WSDayCell)
}


class ControlTests(unittest.TestCase):
    """ui_kit 里的基础件；别的测试用替身代替的弹窗和计时器，在这里用真的。"""

    def setUp(self):
        kit.NSApplication.sharedApplication()

    def ask(self, answer, *args, **kwargs):
        """弹一次窗，返回用户看到的内容和函数的结果。"""
        WSTestAlert.shown, WSTestAlert.answer = (), answer
        with mock.patch.object(kit, "NSAlert", WSTestAlert):
            result = ui_kit.show_alert(*args, **kwargs)
        return *WSTestAlert.shown, result

    def test_alert(self):
        first, second = kit.NSAlertFirstButtonReturn, kit.NSAlertSecondButtonReturn
        self.assertEqual(self.ask(first, "标题", "说明"),
                         ("标题", "说明", kit.NSAlertStyleWarning, [("好", "\r")], True))
        choices = [("停止", "\r"), ("取消", "\x1b")]
        self.assertEqual(self.ask(first, "停止？", "", confirm="停止"),
                         ("停止？", "", kit.NSAlertStyleWarning, choices, True))
        self.assertEqual(self.ask(second, "停止？", "", confirm="停止", info=True),
                         ("停止？", "", kit.NSAlertStyleInformational, choices, False))

    def test_timer_keeps_going_while_a_menu_is_open(self):
        fired = []
        once = ui_kit.after(0.01, lambda: fired.append("一次"))
        again = ui_kit.after(0.01, lambda: fired.append("重复"), repeats=True)
        try:
            for mode in (kit.NSDefaultRunLoopMode, kit.NSEventTrackingRunLoopMode, kit.NSModalPanelRunLoopMode):
                before, deadline = fired.count("重复"), time.monotonic() + 2
                while fired.count("重复") < before + 2 and time.monotonic() < deadline:
                    NSRunLoop.mainRunLoop().runMode_beforeDate_(mode, NSDate.dateWithTimeIntervalSinceNow_(0.05))
                self.assertGreaterEqual(fired.count("重复"), before + 2, mode)
        finally:
            again.invalidate()
        self.assertEqual((fired.count("一次"), once.isValid()), (1, False))

    def test_only_changes_are_drawn_again(self):
        """漏了重画，画面会停在旧的样子；没有变化时不必重画。"""
        bar = types.SimpleNamespace
        for kind, old, new in (
            (ui_kit.WSDot, ("ok",), ("error",)),
            (ui_kit.WSPill, ("远征中", "active"), ("待收取", "ok")),
            (ui_kit.WSProgressBar, (0.5, "active"), (0.6, "active")),
            (ui_kit.WSProgressBar, (0.5, "active"), (0.5, "warn")),
            (ui_kit.WSProgressBar, (None, "idle"), (0.0, "idle")),
            (ui_kit.WSBarChart, ([bar(value=1, tooltip="1 次")],), ([bar(value=2, tooltip="2 次")],)),
        ):
            view = WATCHED[kind].alloc().initWithFrame_(((0, 0), (100, 40)))
            view.show(*old)
            for values, redraws in ((old, []), (new, [True]), (new, [])):
                REDRAWS.clear()
                view.show(*values)
                self.assertEqual(REDRAWS, redraws, (kind.__name__, values))
        view = WATCHED[ui_kit.WSDayCell].alloc().initWithFrame_(((0, 0), (60, 44)))
        REDRAWS.clear()
        view.show(day="1", caption="3", ratio=0.5, in_month=True, today=False, selected=False, tip="明细")
        self.assertEqual(REDRAWS, [True])

    def test_menu_item_without_a_condition_is_always_available(self):
        plain, closed = ui_kit.menu_item("关于", print), ui_kit.menu_item("停止", print, enabled=lambda: False)
        self.assertEqual([item.target().validateMenuItem_(item) for item in (plain, closed)], [True, False])


class LaunchTests(GuiTestCase):
    log_text = ("2020-01-02 03:04:05 INFO ✅ 已通过「继续远征」续派 武装侦察（第 6 舰队），00:29:58 后回港\n"
                "2020-01-02 03:04:06 WARNING 临时受阻\n")

    def test_opens_on_the_overview_with_saved_settings(self):
        self.assertEqual((self.app.page, self.app.sidebar.table.selectedRow()), ("overview", 0))
        self.assertEqual([name for name, page in self.app.pages.items() if not page.view.isHidden()], ["overview"])
        self.assertEqual((self.title(), self.visible_buttons()), ("未在值守", {"once": True, "start": True}))
        self.assertIsNone(self.bar_text())
        self.assertFalse(self.app.dirty)
        self.assertTrue(self.app.overview.banner.isHidden())

    def test_shows_earlier_log_and_learns_durations_from_it(self):
        self.assertEqual(len(self.app.log_page.entries), 2)
        self.assertIn("01-02 03:04:05  ✅", self.app.log_page.text.string())
        self.assertEqual(self.app.durations.get("武装侦察"), 1800)

    def test_sidebar_and_menu_switch_pages(self):
        for key, title, _ in gui.PAGES:
            self.app.sidebar.select(key)
            self.assertEqual((self.app.page, self.app.window.title()), (key, title))
            self.assertEqual([name for name, page in self.app.pages.items() if not page.view.isHidden()], [key])
        self.app.sidebar.select("overview")
        self.app.search_log()
        self.assertEqual(self.app.page, "log")
        self.assertIs(ui_kit.editing_field(self.app.window), self.app.log_page.search)  # 可以直接输入
        self.app.show_earnings()
        self.assertEqual((self.app.page, self.opened), ("earnings", ["window"]))

    def test_shortcuts_are_unique_and_follow_the_current_actions(self):
        menu = kit.NSApplication.sharedApplication().mainMenu()
        items = [item for parent in menu.itemArray() for item in parent.submenu().itemArray()]
        keys = [(item.keyEquivalent(), item.keyEquivalentModifierMask()) for item in items if item.keyEquivalent()]
        self.assertEqual(len(keys), len(set(keys)))
        by_title = {item.title(): item for item in items}

        def enabled(title):
            return by_title[title].target().validateMenuItem_(by_title[title])

        pause = by_title["暂停"].submenu().itemArray()[0]
        self.assertFalse(pause.target().validateMenuItem_(pause))
        self.assertEqual([enabled(title) for title in ("开始值守", "停止值守", "立即检查", "保存设置")],
                         [True, False, False, False])
        self.start()
        self.assertEqual([enabled(title) for title in ("开始值守", "停止值守")], [False, True])

    def test_opening_starts_the_timers_and_auto_start_only_when_wanted(self):
        self.app.window = mock.Mock()  # 真窗口会把位置写进系统偏好
        regular = [(1.0, True), (5.0, True), (900, True)]
        for wanted, expected in ((False, regular), (True, [*regular, (0.8, False)])):
            with self.subTest(auto_start=wanted):
                self.app.base_cfg["auto_start_on_launch"] = wanted
                self.opened.clear(), self.timers.clear()
                self.app.show_and_schedule()
                self.assertEqual((self.opened, [(timer.seconds, timer.repeats) for timer in self.timers]),
                                 (["window"], expected))
        self.app.window.center.assert_called()
        self.app.window.setFrameAutosaveName_.assert_called_with("WSGRMainWindow")  # 记住窗口的位置和大小
        self.timers[-1].fire()
        self.assertEqual(len(self.runners), 1)

    def test_mistake_in_the_config_file_is_explained_before_quitting(self):
        for text, reason in (
            ('{\n  "expeditions": [],\n  "retention_hours": 24\n  "ui": {}\n}', "第 4 行附近格式不对"),
            ('{"schedule": {"mode": "window"}}', "schedule.mode 应为 always 或 windows，现在是 window"),
            ('{"collect_delay_minutes": 5}', "collect_delay_minutes 应为两个数字"), ("[]", "花括号"),
        ):
            with self.subTest(text=text):
                self.config_path.write_text(text, encoding="utf-8")
                told = []
                with mock.patch.object(gui, "show_alert", lambda title, message: told.append(message)), \
                     mock.patch.object(gui.Assistant, "quit", lambda assistant: told.append("退出")):
                    gui.AppDelegate.alloc().init().applicationDidFinishLaunching_(None)
                self.assertIn(reason, told[0])
                self.assertIn(str(self.config_path), told[0])
                self.assertEqual(told[1:], ["退出"])
                self.assertEqual(self.errors, ["无法打开远征助手"])
                self.errors.clear()
        self.config_path.write_bytes("设置".encode("gbk"))
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            gui.read_config()
        self.config_path.unlink()
        with self.assertRaisesRegex(ValueError, "把 config.example.json 复制一份，改名为 config.json"):
            gui.read_config()

    def test_texts_refreshed_every_second_do_not_pile_up(self):
        """同一个 Python 字符串交给系统两次，每次都会留下一份不释放；倒计时每秒刷新，一天就是上百 MB。"""
        given = []
        field = types.SimpleNamespace(stringValue=lambda: "", setStringValue_=given.append, setToolTip_=given.append)
        ui_kit.set_text(field, "01:23:45")
        self.assertEqual(given, ["01:23:45", "01:23:45"])
        cell = types.SimpleNamespace(setToolTip_=given.append, setAccessibilityLabel_=given.append,
                                     setNeedsDisplay_=lambda value: None)
        ui_kit.WSDayCell.show(cell, day="1", caption="", ratio=0, in_month=True, today=False, selected=False, tip="明细")
        self.assertEqual(given[2:], ["明细", "明细"])
        self.assertTrue(all(isinstance(value, objc.pyobjc_unicode) for value in given))

    def test_auto_start_needs_permissions(self):
        self.app.base_cfg["auto_start_on_launch"] = True
        self.permissions["辅助功能"] = False
        self.app._auto_start()
        self.assertEqual((self.runners, self.alerts), ([], []))
        self.permissions["辅助功能"] = True
        self.app._auto_start()
        self.assertEqual(len(self.runners), 1)

    def test_auto_start_does_nothing_once_running_or_quitting_and_allows_a_dry_run(self):
        self.permissions["辅助功能"] = False
        self.app.dry_run = True
        self.app._auto_start()
        self.assertTrue(self.runners[0].dry_run)
        self.app.dry_run = False
        self.app._auto_start()  # 已经在值守，不用再提醒缺权限
        self.assertNotIn("授权后请手动开始", self.app.log_page.text.string())
        self.app.runner, self.app.closing = None, True
        self.permissions["辅助功能"] = True
        self.app._auto_start()
        self.assertEqual(len(self.runners), 1)

    def test_application_callbacks_reach_the_window(self):
        shown = []
        with mock.patch.object(gui.Assistant, "show_and_schedule", lambda assistant: shown.append(assistant.page)):
            delegate = gui.AppDelegate.alloc().init()
            delegate.applicationDidFinishLaunching_(None)
        self.addCleanup(delegate.assistant.window.close)
        self.assertEqual((shown, self.alerts), (["overview"], []))
        for already_visible in (True, False):  # 点程序坞图标
            self.assertTrue(self.delegate.applicationShouldHandleReopen_hasVisibleWindows_(None, already_visible))
        self.assertEqual(self.opened, ["window"])
        self.permissions["屏幕录制"] = False
        self.delegate.windowDidBecomeKey_(None)  # 从系统设置回来，马上看到最新的授权情况
        self.assertFalse(self.app.overview.banner.isHidden())
        self.delegate.applicationWillTerminate_(None)
        self.assertTrue(self.app.closing)


class PermissionTests(GuiTestCase):
    def setUp(self):
        super().setUp()
        self.asked, self.panes, self.pane_opens = [], [], True

        def open_url(url):
            self.panes.append(url.absoluteString().split("?")[-1])
            return self.pane_opens

        workspace = types.SimpleNamespace(openURL_=open_url)
        for target, name, value in (
            (gui.permissions, "_request_screen", lambda: self.asked.append("屏幕录制")),
            (gui.permissions, "_request_input", lambda status: self.asked.append("输入")),
            (gui.permissions, "request_screen_access", lambda: self.asked.append("屏幕录制")),
            (gui.permissions, "request_input_access", lambda: self.asked.append("输入")),
            (kit, "NSWorkspace", types.SimpleNamespace(sharedWorkspace=lambda: workspace)),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_asking_for_everything_that_is_missing(self):
        for missing, asked, panes, alert in (
            (["屏幕录制", "辅助功能", "模拟输入"], ["屏幕录制", "输入"], ["Privacy_ScreenCapture", "Privacy_Accessibility"], ["仍缺少权限"]),
            (["模拟输入"], ["输入"], [], ["需要完成权限生效"]),  # 只差重新打开软件，不用再去系统设置
            ([], [], [], []),
        ):
            with self.subTest(missing=missing):
                self.asked.clear(), self.panes.clear(), self.alerts.clear()
                self.permissions = {name: name not in missing for name in GRANTED}
                self.app.request_permissions()
                self.assertEqual((self.asked, self.panes, self.alerts), (asked, panes, alert))
                self.assertEqual(self.app.overview.banner.isHidden(), not missing)

    def test_starting_offers_to_ask_for_permissions(self):
        self.permissions["屏幕录制"] = False
        for answer, asked in ((False, []), (True, ["屏幕录制", "输入"])):
            self.alert_answer = answer
            self.app.start()
            self.assertEqual((self.asked, self.runners), (asked, []))

    def test_opening_one_permission(self):
        for name, asked, pane in (("屏幕录制", "屏幕录制", "Privacy_ScreenCapture"), ("辅助功能", "输入", "Privacy_Accessibility"),
                                  ("模拟输入", "输入", "Privacy_Accessibility")):
            self.asked.clear(), self.panes.clear()
            self.app.open_permission(name)
            self.assertEqual((self.asked, self.panes), ([asked], [pane]))
        self.assertEqual(self.alerts, [])
        self.permissions["辅助功能"], self.pane_opens = None, False
        self.app.open_permission("辅助功能")
        self.assertEqual(self.alerts, ["无法打开系统设置"])
        texts = {name: pill.text.stringValue() for name, pill in self.app.automation.pills.items()}
        self.assertEqual(texts, {"屏幕录制": "已授权", "辅助功能": "无法确认", "模拟输入": "已授权"})


class RunTests(GuiTestCase):
    def statuses(self, now):
        return {"at": now, "expeditions": [
            {"fleet": 5, "chapter": "第八章", "name": "特遣舰队巡航", "state": "running", "remaining": 14400,
             "due_at": now + 14400},
            {"fleet": 6, "chapter": "第五章", "name": "航空援护", "state": "done", "remaining": None, "due_at": None},
            {"fleet": 8, "chapter": "第二章", "name": "护航任务", "state": "running", "remaining": 600, "due_at": now + 600},
        ]}

    def test_start_uses_the_enabled_expeditions(self):
        runner = self.start()
        self.assertEqual([e["fleet"] for e in runner.cfg["expeditions"]], [5, 6, 8])
        self.assertEqual((runner.cfg["_base_dir"], runner.dry_run, runner.once), (str(self.root), False, False))
        self.assertEqual((self.title(), self.visible_buttons()),
                         ("正在启动…", {"check": False, "pause": True, "stop": True}))
        self.app.start()
        self.assertEqual(len(self.runners), 1)
        self.assertIs(runner.game_use, self.app.game_use)
        self.assertEqual(runner.game_use.bundle_id, CONFIG["bundle_id"])
        with mock.patch.object(self.app, "_refresh_stats") as refresh:
            self.app._tick()  # 每秒刷新一次：不会把还在运行的当成结束，也不会每次都重读统计
        self.assertEqual((self.app.runner, refresh.called), (runner, False))

    def test_starting_does_not_wait_for_you_to_have_left_the_game(self):
        """刚从游戏切过来点「开始值守」，就是要它现在动手。"""
        self.app.game_use.activated(CONFIG["bundle_id"])
        self.app.game_use.activated("com.apple.finder")
        self.assertLess(self.app.game_use.idle(), 60)
        self.start()
        self.assertGreater(self.app.game_use.idle(), 1e9)

    def test_page_says_whether_the_mouse_is_needed(self):
        runner = self.start()
        for background, told in ((True, "可以照常用电脑"), (False, "请先别动鼠标")):
            runner.background = background
            runner.emit("state", {"state": "running", "message": "正在处理远征", "next_check": None})
            self.assertIn(told, self.app.overview.detail.stringValue())

    def test_menus_offer_the_same_actions_as_the_buttons(self):
        def shown():
            return [name for name, item in self.app.menu_actions.items() if not item.isHidden()]

        self.assertEqual(shown(), ["start", "once"])
        self.start()
        self.assertEqual(shown(), ["check", "pause", "stop"])

    def test_commands_without_a_run_do_nothing(self):
        for command in (self.app.check_now, lambda: self.app.pause(60), self.app.resume, self.app.stop):
            command()
        self.assertEqual((self.title(), self.runners), ("未在值守", []))

    def test_durations_of_other_missions_are_learned_while_running(self):
        runner, data = self.start(), self.statuses(time.time())
        data["expeditions"][0].update(name="没见过的任务", remaining=1790)
        runner.emit("status", data)
        runner.emit("log", {"level": "INFO", "message": "✅ 已派遣 另一个任务（第 6 舰队），00:44:58 后回港", "time": time.time()})
        self.assertEqual([self.app.durations.get(name) for name in ("没见过的任务", "另一个任务")], [1800, 2700])

    def test_earnings_follow_the_running_round(self):
        runner = self.start()
        self.write_stats({date.today().isoformat(): {"collects": 3, "great_successes": 3}})
        runner.emit("stats", {"today": {}, "summary": ""})
        self.assertEqual(self.app.overview.today.values["收取次数"].stringValue(), "3")

    def test_single_check_only_offers_stop(self):
        runner = self.start(once=True)
        self.assertTrue(runner.once)
        self.assertEqual(self.visible_buttons(), {"stop": True})
        runner.emit("state", {"state": "stopped", "message": "已完成一轮", "next_check": None})
        runner.finish(gui.EXIT_OK)
        self.app._tick()
        self.assertEqual((self.title(), self.app.overview.detail.stringValue()), ("未在值守", "已完成一轮"))
        self.assertEqual(self.visible_buttons(), {"once": True, "start": True})

    def test_missing_permissions_block_start_except_in_dry_run(self):
        self.permissions["屏幕录制"] = False
        self.app.start()
        self.assertEqual((self.alerts, self.runners), (["缺少运行权限"], []))
        self.assertFalse(self.app.overview.banner.isHidden())
        self.assertIn("屏幕录制", self.app.overview.missing.stringValue())
        self.toggle(self.app.expedition.dry_run, True)
        self.assertTrue(self.start().dry_run)

    def test_events_update_every_part_of_the_window(self):
        runner, now = self.start(), time.time()
        runner.emit("status", self.statuses(now))
        runner.emit("state", {"state": "sleeping", "message": "等待舰队回港", "next_check": now + 700})
        runner.emit("log", {"level": "WARNING", "message": "窗口被遮挡", "time": now})
        cards = {fleet: card.tag.text.stringValue() for fleet, card in self.app.overview.fleets.items()}
        self.assertEqual(cards, {5: "远征中", 6: "已回港", 7: "未启用", 8: "远征中"})
        self.assertAlmostEqual(self.app.overview.fleets[5].progress.value, 0.5, places=2)
        self.assertEqual(self.title(), "等待舰队回港")
        self.assertEqual(self.visible_buttons(), {"check": True, "pause": True, "stop": True})
        self.assertEqual(self.app.sidebar.status.stringValue(), "等待舰队回港")
        self.assertIn("已回港", self.app.menu_fleets[6].title())
        self.assertIn("窗口被遮挡", self.app.log_page.text.string())
        self.app.sidebar.select("log")
        self.assertTrue(self.app.window.subtitle().startswith("等待舰队回港 · "))

    def test_fleet_that_cannot_leave_is_explained_on_its_card(self):
        runner, now = self.start(), time.time()
        data = self.statuses(now)
        data["expeditions"][1].update(state="stuck", reason="没能出发，请检查大破、补给和舰队条件")
        data["expeditions"][2].update(state=None)
        runner.emit("status", data)
        card = self.app.overview.fleets[6]
        self.assertEqual((card.tag.text.stringValue(), card.time.stringValue(), card.note.stringValue()),
                         ("派不出去", "需要处理", "没能出发，请检查大破、补给和舰队条件"))
        self.assertEqual([self.app.menu_fleets[fleet].title() for fleet in (6, 7, 8)],
                         ["第6舰队：派不出去，需要处理", "第7舰队：未启用", "第8舰队：尚未检查"])

    def test_cards_stay_equal_and_complete_in_the_smallest_window(self):
        runner, data = self.start(), self.statuses(time.time())
        data["expeditions"][0].update(state="stuck", reason="没能出发，请检查大破、补给和舰队条件")
        runner.emit("status", data)
        for size in ((860, 560), (960, 700)):
            self.app.window.setContentSize_(size)
            self.app.window.contentView().layoutSubtreeIfNeeded()
            cards = [self.app.overview.fleets[fleet] for fleet in (5, 6)]
            sizes = {(card.view.frame().size.width, card.view.frame().size.height) for card in cards}
            self.assertEqual(len(sizes), 1, sizes)
            for text in (cards[0].time, cards[0].note):  # 状态和原因都没有被截断
                needed = text.cell().cellSizeForBounds_(((0, 0), (text.frame().size.width, 1000)))
                self.assertLessEqual(needed.height, text.frame().size.height + 1)
            self.assertGreaterEqual(cards[0].time.frame().size.width + 4, cards[0].time.cell().cellSize().width)

    def test_old_results_are_dropped_once_a_fleet_is_changed(self):
        runner = self.start()
        runner.emit("status", self.statuses(time.time()))
        runner.finish(gui.EXIT_OK)
        self.app._tick()
        self.assertIn("远征中，剩", self.app.menu_fleets[8].title())
        rows = {row.fleet: row for row in self.app.expedition.rows}
        self.toggle(rows[8].enabled, False)
        self.type(rows[5].name, "加勒比海域航空作战")
        self.click(self.app.save_bar.save)
        for fleet, text in ((5, "尚未检查"), (8, "未启用")):
            self.assertEqual(self.app.menu_fleets[fleet].title(), f"第{fleet}舰队：{text}")
            self.assertEqual(self.app.overview.fleets[fleet].tag.text.stringValue(), text)
        self.app.base_cfg["menubar_countdown"] = True
        self.app.runner = runner  # 值守中改设置，下一轮结果出来之前也不能按旧的倒计时
        self.app._sync()
        self.assertEqual(self.bar.title, "")

    def test_status_shared_with_the_runner_is_copied(self):
        runner, data = self.start(), self.statuses(time.time())
        runner.emit("status", data)
        data["expeditions"][0]["state"] = "unknown"
        self.app._sync()
        self.assertEqual(self.app.overview.fleets[5].tag.text.stringValue(), "远征中")

    def test_controls_reach_the_runner(self):
        runner = self.start()
        runner.emit("state", {"state": "sleeping", "message": "等待舰队回港", "next_check": time.time() + 600})
        self.click(self.app.overview.buttons["check"])
        self.assertEqual(self.title(), "马上检查…")
        pause = {item.title(): item for item in self.app.overview.buttons["pause"].itemArray()}
        pause["1 小时"].target().invoke_(None)
        self.assertEqual(self.visible_buttons(), {"resume": True, "stop": True})
        self.assertEqual(self.title(), "等待舰队回港")  # 还没开始的检查取消了
        runner.emit("state", {"state": "paused", "message": "", "next_check": None})
        self.assertEqual(self.title(), "已暂停")
        self.click(self.app.overview.buttons["resume"])
        self.assertEqual(runner.calls, ["check_now", ("pause", 3600), "resume"])
        runner.emit("state", {"state": "running", "message": "正在处理远征", "next_check": None})
        pause["1 小时"].target().invoke_(None)
        self.assertEqual(self.app.overview.detail.stringValue(), "这一轮处理完就暂停")
        self.click(self.app.overview.buttons["resume"])  # 这一轮还没处理完就反悔
        self.assertNotEqual(self.app.overview.detail.stringValue(), "这一轮处理完就暂停")
        self.assertEqual(self.visible_buttons(), {"check": False, "pause": True, "stop": True})

    def test_stop_waits_for_the_round_and_ignores_later_progress(self):
        runner = self.start()
        self.click(self.app.overview.buttons["stop"])
        self.app.stop()
        self.assertEqual(runner.calls, ["stop"])
        self.assertEqual((self.title(), self.visible_buttons()),
                         ("正在停止…", {"check": False, "pause": False, "stop": False}))
        runner.emit("state", {"state": "sleeping", "message": "等待舰队回港", "next_check": time.time() + 60})
        self.assertEqual(self.title(), "正在停止…")
        runner.emit("state", {"state": "stopped", "message": "已停止", "next_check": None})
        runner.finish(gui.EXIT_OK)
        self.app._tick()
        self.assertEqual(self.title(), "未在值守")
        self.app.statuses = {8: self.statuses(time.time())["expeditions"][2]}
        self.assertIsNot(self.start(), runner)
        self.assertEqual(self.app.overview.fleets[8].tag.text.stringValue(), "尚未检查")  # 不显示上一次的结果

    def test_stopping_is_shown_even_after_asking_for_a_pause(self):
        runner = self.start()
        runner.emit("state", {"state": "running", "message": "正在处理远征", "next_check": None})
        self.app.pause(60)
        self.assertEqual(self.app.overview.detail.stringValue(), "这一轮处理完就暂停")
        self.app.stop()
        self.assertEqual((self.title(), self.visible_buttons()),
                         ("正在停止…", {"check": False, "pause": False, "stop": False}))
        self.assertNotEqual(self.app.overview.detail.stringValue(), "这一轮处理完就暂停")

    def test_reason_of_a_safety_stop_stays_visible(self):
        runner = self.start()
        runner.emit("state", {"state": "error", "message": "安全停止：出现危险对话框", "next_check": None})
        runner.finish(gui.EXIT_SAFETY)
        self.app._tick()
        self.app._tick()
        self.assertEqual((self.title(), self.app.overview.detail.stringValue()), ("已停止，需要你处理", "出现危险对话框"))

    def test_status_card_shows_the_state_with_icon_and_color(self):
        overview = self.app.overview
        idle = overview.icon.image()
        runner = self.start()
        running = overview.icon.image()
        self.assertIsNot(running, idle)
        self.app._sync()
        self.assertIs(overview.icon.image(), running)  # 状态没变就不重画
        self.assertIsNone(overview.status.tone)
        runner.emit("state", {"state": "error", "message": "安全停止：出现危险对话框", "next_check": None})
        self.assertEqual((overview.status.tone, self.app.sidebar.dot.tone), ("error", "error"))
        self.assertIsNot(overview.icon.image(), running)
        runner.finish(gui.EXIT_SAFETY)
        self.app._tick()
        self.start()
        self.assertIsNone(overview.status.tone)

    def test_last_event_arriving_after_the_thread_ended_still_counts(self):
        runner = self.start()
        runner.finish(gui.EXIT_SAFETY)
        self.app._tick()
        self.assertEqual(self.title(), "已停止，需要你处理")
        runner.emit("state", {"state": "error", "message": "安全停止：出现危险对话框", "next_check": None})
        self.assertEqual(self.app.overview.detail.stringValue(), "出现危险对话框")

    def test_events_of_an_earlier_run_are_ignored(self):
        old = self.start()
        old.finish(gui.EXIT_OK)
        self.app._tick()
        self.start()
        old.emit("state", {"state": "error", "message": "旧的", "next_check": None})
        self.assertEqual(self.title(), "正在启动…")

    def test_crashed_thread_is_reported(self):
        self.start().finish(None)
        self.app._tick()
        self.assertEqual(self.title(), "已停止，需要你处理")
        self.assertEqual(self.errors, ["后台运行意外结束，未返回退出码"])
        self.errors.clear()

    def test_menu_bar_countdown_is_optional(self):
        runner = self.start()
        runner.emit("status", self.statuses(time.time()))
        self.assertEqual(self.bar.title, "")
        self.app.base_cfg["menubar_countdown"] = True
        self.app._sync()
        self.assertEqual(self.bar.title, " 10分")
        runner.finish(gui.EXIT_OK)
        self.app._tick()
        self.assertEqual(self.bar.title, "")

    def test_menu_bar_shows_the_sailboat_unless_there_is_an_icon(self):
        """仓库里不带图标，assets/icon.png 要自己放。"""
        self.assertTrue(self.bar.picture.isTemplate())
        (self.root / "assets").mkdir()
        bitmap = kit.NSBitmapImageRep.imageRepWithData_(ui_kit.symbol("bell").TIFFRepresentation())
        bitmap.representationUsingType_properties_(kit.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(
            str(self.root / "assets" / "icon.png"), True)
        self.app._build_status_bar()
        self.assertFalse(self.bar.picture.isTemplate())
        self.assertEqual(tuple(self.bar.picture.size()), (18, 18))

    def test_a_new_day_starts_from_zero(self):
        today = date.today()
        self.write_stats({today.isoformat(): {"collects": 7, "great_successes": 7, "resources": {"fuel": 70}}})
        self.app._refresh_stats()
        self.assertEqual(self.app.overview.today.values["收取次数"].stringValue(), "7")
        self.app.today = today - timedelta(days=1)  # 上次刷新是昨天
        self.write_stats({(today - timedelta(days=1)).isoformat(): {"collects": 7, "great_successes": 7}})
        with mock.patch.object(self.app.log_page, "refresh") as refresh:
            self.app._tick()
        self.assertEqual(self.app.overview.today.values["收取次数"].stringValue(), "0")
        self.assertTrue(refresh.called)  # 昨天的日志要补上日期


class SettingsTests(GuiTestCase):
    def launch(self):
        super().launch()
        self.page, self.automation = self.app.expedition, self.app.automation

    def save(self):
        self.click(self.app.save_bar.save)

    def test_editing_and_undoing_by_hand(self):
        self.type(self.page.delay_max, "9")
        self.assertEqual((self.app.dirty, self.bar_text()), (True, "有未保存的更改"))
        self.type(self.page.delay_max, "5")
        self.assertEqual((self.app.dirty, self.bar_text()), (False, None))

    def test_undo_and_redo_keys_count_as_edits(self):
        field = self.page.delay_max
        self.write(field, "9")
        self.write(field, "5")
        self.assertEqual((self.app.dirty, self.bar_text()), (False, None))
        self.press("undo:")
        self.assertEqual((field.stringValue(), self.app.dirty, self.bar_text()), ("9", True, "有未保存的更改"))
        self.press("redo:")
        self.assertEqual((field.stringValue(), self.app.dirty, self.bar_text()), ("5", False, None))
        self.app.window.makeFirstResponder_(None)
        kit.NSNotificationCenter.defaultCenter().postNotificationName_object_(  # 没有在输入时（比如别的窗口里撤销）
            NSUndoManagerDidUndoChangeNotification, None)
        self.assertFalse(self.app.dirty)

    def test_saving_or_reverting_ends_the_current_input(self):
        """用输入法打到一半的字，要先确定下来再保存。"""
        for button, shown in (("revert", "5"), ("save", "9")):
            with self.subTest(button=button):
                self.write(self.page.delay_max, "9")
                self.assertIs(ui_kit.editing_field(self.app.window), self.page.delay_max)
                self.click(getattr(self.app.save_bar, button))
                self.assertIsNone(ui_kit.editing_field(self.app.window))
                self.assertEqual((self.page.delay_max.stringValue(), self.app.dirty), (shown, False))

    def test_tab_key_goes_through_every_time_field(self):
        def names(presses):
            fields = {id(control): name for index, row in enumerate(self.page.windows)
                      for name, control in ((f"{index} 开始", row.start), (f"{index} 结束", row.end))}
            fields[id(self.page.delay_min)] = "延迟"
            seen = []
            for _ in range(presses):
                self.app.window.firstResponder().insertTab_(None)
                seen.append(fields.get(id(ui_kit.editing_field(self.app.window))))
            return seen

        self.app.sidebar.select("expedition")
        self.segment(self.page.mode, "windows")
        self.save()
        self.app.window.makeFirstResponder_(self.page.rows[3].name)
        self.assertEqual(names(5), ["0 开始", "0 结束", "1 开始", "1 结束", "延迟"])
        self.page._add_window()
        self.app.window.makeFirstResponder_(self.page.windows[1].end)
        self.assertEqual(names(3), ["2 开始", "2 结束", "延迟"])

    def test_unsaved_bar_never_covers_the_field_being_edited(self):
        window, field = self.app.window, self.automation.retention

        def covered():
            """输入框有多少像素被挡在可见范围外。"""
            clip = self.automation.view.contentView()
            frame = clip.convertRect_fromView_(field.bounds(), field)
            return frame.size.height - NSIntersectionRect(frame, clip.bounds()).size.height

        self.app.sidebar.select("automation")
        for size in ((960, 700), (860, 560)):
            with self.subTest(size=size):
                self.app.revert()
                window.setContentSize_(size)
                window.layoutIfNeeded()
                document = self.automation.view.documentView()
                document.scrollPoint_((0, document.frame().size.height))
                self.assertEqual(covered(), 0)
                self.write(field, "25")
                self.assertEqual(self.bar_text(), "有未保存的更改")
                window.layoutIfNeeded()
                self.assertEqual(covered(), 0)

    def test_replaced_time_rows_are_released(self):
        with objc.autorelease_pool():  # 打开软件时建的那几行还被系统的自动释放池拿着，先换一批
            self.app.revert()
        old = [weakref.ref(item) for item in self.page.windows]
        with objc.autorelease_pool():
            self.app.revert()
        gc.collect()
        self.assertEqual([item() for item in old], [None, None])

    def test_revert_restores_every_page(self):
        self.type(self.page.delay_max, "9")
        self.toggle(self.page.rows[2].enabled, True)
        self.segment(self.page.mode, "windows")
        self.click(self.page.windows[0].remove)
        self.toggle(self.automation.macos_notify, False)
        before = self.saved()
        self.click(self.app.save_bar.revert)
        self.assertEqual((self.app.dirty, self.bar_text(), self.saved()), (False, None, before))
        self.assertEqual((self.page.delay_max.stringValue(), self.page.mode.key, len(self.page.windows)), ("5", "always", 2))
        self.assertFalse(ui_kit.is_on(self.page.rows[2].enabled))
        self.assertTrue(ui_kit.is_on(self.automation.macos_notify))

    def test_saving_writes_changes_and_keeps_everything_else(self):
        self.type(self.page.delay_max, "9")
        self.type(self.page.idle, "45")
        self.type(self.automation.retention, "72")
        self.toggle(self.automation.switches["menubar_countdown"], True)
        self.save()
        self.assertTrue(self.app.save_bar.save.isHidden() and self.app.save_bar.revert.isHidden())
        saved = self.saved()
        self.assertEqual((saved["collect_delay_minutes"], saved["require_user_idle_seconds"], saved["retention_hours"],
                          saved["menubar_countdown"]), ([1, 9], 45, 72, True))
        self.assertEqual((saved["ui"], saved["bundle_id"], saved["notifications"]["extra"], saved["schedule"]),
                         (CONFIG["ui"], CONFIG["bundle_id"], "保留", CONFIG["schedule"]))
        self.assertEqual((self.app.dirty, self.bar_text()), (False, "设置已保存"))
        self.timers[-1].fire()
        self.assertIsNone(self.bar_text())

    def test_background_switch_is_on_unless_turned_off(self):
        note = self.page.idle_note.stringValue
        self.assertTrue(ui_kit.is_on(self.page.background))
        self.assertIn("你在操作游戏时先让开", note())
        self.toggle(self.page.background, False)
        self.assertIn("鼠标键盘空闲", note())
        self.save()
        self.assertIs(self.saved()["background_clicks"], False)
        self.reopen(background_clicks=False)
        self.assertFalse(ui_kit.is_on(self.app.expedition.background))
        self.assertIn("鼠标键盘空闲", self.app.expedition.idle_note.stringValue())

    def test_notice_at_the_bottom_shows_its_kind_with_icon_and_color(self):
        shown = []
        for change in (lambda: self.type(self.page.delay_max, "0"), self.app.save, lambda: self.type(self.page.delay_max, "9"),
                       self.app.save):
            change()
            shown.append((self.app.save_bar.icon.image(), self.app.save_bar.icon.contentTintColor()))
        self.assertEqual([color for _, color in shown], [ui_kit.TONE_COLORS[tone] for tone in ("active", "error", "active", "ok")])
        self.assertEqual(len({id(image) for image, _ in shown}), 4)

    def test_saved_notice_does_not_hide_newer_edits(self):
        self.type(self.page.delay_max, "9")
        self.save()
        self.type(self.page.delay_max, "8")
        self.timers[-1].fire()
        self.assertEqual(self.bar_text(), "有未保存的更改")

    def test_saving_while_running_updates_the_runner(self):
        runner = self.start()
        runner.emit("state", {"state": "sleeping", "message": "等待舰队回港", "next_check": time.time() + 600})
        self.toggle(self.page.rows[2].enabled, True)
        self.save()
        self.assertEqual(runner.calls, ["update_config"])
        self.assertEqual([e["fleet"] for e in runner.cfg["expeditions"]], [5, 6, 7, 8])
        self.assertEqual(runner.cfg["_base_dir"], str(self.root))
        self.assertNotIn("_base_dir", self.saved())
        self.assertEqual(self.bar_text(), "已保存，下一轮按新设置处理")
        for state, paused, notice in (
            ("running", False, "已保存，这一轮结束后生效"), ("running", True, "已保存，恢复值守后生效"),
            ("paused", True, "已保存，恢复值守后生效"),
        ):
            runner.emit("state", {"state": state, "message": "", "next_check": None})
            runner.paused = paused
            self.toggle(self.page.rows[2].enabled, not ui_kit.is_on(self.page.rows[2].enabled))
            self.save()
            self.assertEqual(self.bar_text(), notice)
        self.assertEqual(len(self.runners), 1)

    def test_changes_made_to_the_file_meanwhile_survive_a_save(self):
        edited = {**CONFIG, "max_consecutive_errors": 20, "collect_delay_minutes": [3, 8], "ui": {"done_words": ["领取"]}}
        self.config_path.write_text(json.dumps(edited, ensure_ascii=False), encoding="utf-8")
        self.toggle(self.automation.switches["menubar_countdown"], True)
        self.save()
        saved = self.saved()
        self.assertEqual((saved["max_consecutive_errors"], saved["collect_delay_minutes"], saved["ui"],
                          saved["menubar_countdown"], saved["schedule"]),
                         (20, [3, 8], {"done_words": ["领取"]}, True, CONFIG["schedule"]))
        self.assertEqual((self.page.delay_max.stringValue(), self.app.dirty), ("8", False))

    def test_hand_edit_of_another_fleet_survives_a_save(self):
        """文件里四支舰队是一个列表；在界面里改第 8 舰队，手工改过的第 5、7 舰队不能被换回去。"""
        def fleets(**changes):
            return [{**e, **changes.get(f"fleet{e['fleet']}", {})} for e in CONFIG["expeditions"]]

        by_hand = {"fleet5": {"chapter": "第三章", "name": "手工改的任务"}, "fleet7": {"enabled": True},
                   "fleet8": {"name": "也改了"}}
        self.config_path.write_text(json.dumps({**CONFIG, "expeditions": fleets(**by_hand)}, ensure_ascii=False),
                                    encoding="utf-8")
        self.type(self.page.rows[3].name, "远航训练")
        self.save()
        self.assertEqual(self.saved()["expeditions"], fleets(**{**by_hand, "fleet8": {"name": "远航训练"}}))
        self.assertEqual(([row.fields()["name"] for row in self.page.rows], self.app.dirty),
                         (["手工改的任务", "航空援护", "突破封锁线", "远航训练"], False))

    def test_logs_are_kept_as_long_as_set_even_if_the_file_is_broken_meanwhile(self):
        """手工改坏了 config.json，不能因此按默认的 24 小时删掉想留的日志。"""
        self.reopen(retention_hours=720)
        with mock.patch.object(gui, "cleanup_logs", return_value={}) as clean:
            for text in (None, '{"retention_hours": '):
                if text is not None:
                    self.config_path.write_text(text, encoding="utf-8")
                self.app._cleanup_logs()
                self.assertEqual(clean.call_args.args, (self.root, 720.0))

    def test_unfinished_change_to_the_file_is_not_overwritten(self):
        self.config_path.write_text('{"expeditions": [', encoding="utf-8")
        self.toggle(self.automation.switches["menubar_countdown"], True)
        self.save()
        self.assertIn("第 1 行附近格式不对", self.bar_text())
        self.assertEqual((self.config_path.read_text(encoding="utf-8"), self.app.dirty), ('{"expeditions": [', True))
        self.config_path.unlink()
        self.save()
        self.assertEqual((self.saved()["menubar_countdown"], self.saved()["ui"]), (True, CONFIG["ui"]))

    def test_invalid_settings_are_not_saved_or_applied(self):
        runner, before = self.start(), self.saved()
        for field, text in ((self.page.delay_max, "0"), (self.page.idle, "abc"), (self.automation.retention, "0"),
                            (self.automation.webhook, "没有协议")):
            old = field.stringValue()
            self.type(field, text)
            self.save()
            self.assertEqual((self.saved(), runner.calls, self.app.dirty), (before, [], True), text)
            self.assertNotIn(self.bar_text(), (None, "有未保存的更改"))
            self.type(field, old)
        self.assertIsNone(self.bar_text())

    def test_settings_the_runner_would_refuse_are_never_written(self):
        before = self.saved()
        self.type(self.page.delay_max, "9")
        with mock.patch.object(gui, "active_config", side_effect=ValueError("后台不接受")):
            self.save()
        self.assertEqual((self.bar_text(), self.saved()), ("后台不接受", before))

    def test_failed_write_keeps_the_old_settings(self):
        self.type(self.page.delay_max, "9")
        with mock.patch.object(gui, "save_config", side_effect=OSError("磁盘已满")):
            self.save()
        self.assertEqual((self.bar_text(), self.app.dirty), ("磁盘已满", True))
        self.assertEqual(self.app.base_cfg["collect_delay_minutes"], [1, 5])

    def test_start_saves_pending_edits_or_explains_what_is_wrong(self):
        self.type(self.page.delay_max, "0")
        self.app.start()
        self.assertEqual((self.runners, self.alerts), ([], ["无法开始"]))
        self.assertEqual(self.opened, ["window"])  # 可能是从菜单栏点的「开始值守」，窗口还关着
        self.type(self.page.delay_max, "9")
        self.app.start()
        self.assertEqual(self.runners[0].cfg["collect_delay_minutes"], [1, 9])
        self.assertEqual(self.saved()["collect_delay_minutes"], [1, 9])

    def test_unfinished_typing_does_not_get_in_the_way_of_starting(self):
        """输入法里没打完的字还不算改动：照已保存的设置开始，不弹窗。"""
        self.page.delay_max.setStringValue_("shi")
        self.app.start()
        self.assertEqual((self.alerts, self.runners[-1].cfg["collect_delay_minutes"]), ([], [1, 5]))

    def test_runs_exactly_what_the_page_shows(self):
        """手工改过的文件写法不一定规范，页面能显示的就要能照着运行。"""
        fleet5 = CONFIG["expeditions"][0]
        for changes, expected in (
            ({"auto_start_on_launch": 1, "minimize_to_menubar": "true"},
             {"auto_start_on_launch": True, "minimize_to_menubar": True}),
            ({"schedule": {"mode": "windows"}}, {"schedule": {"mode": "windows", "windows": ["08:00-23:30"]}}),
            ({"require_user_idle_seconds": None}, {"require_user_idle_seconds": 60}),
            ({"expeditions": [*CONFIG["expeditions"], {**fleet5, "enabled": False}]}, {}),
        ):
            with self.subTest(changes=changes):
                self.reopen(**changes)
                before = self.saved()
                self.app.start()
                runner = self.runners[-1]
                self.assertEqual({key: runner.cfg[key] for key in expected}, expected)
                self.assertEqual([entry["fleet"] for entry in runner.cfg["expeditions"]],
                                 [row.fleet for row in self.page.rows if ui_kit.is_on(row.enabled)])
                self.assertEqual((self.app.dirty, self.saved(), self.alerts), (False, before, []))
                self.toggle(self.page.dry_run, True)
                self.assertTrue(runner.dry_run)

    def test_unreadable_time_window_is_shown_and_kept(self):
        windows = ["08:00-12:00", "13:00–18:00"]  # 第二段用了长横线
        self.reopen(schedule={"mode": "always", "windows": windows})
        self.assertEqual([item.times() for item in self.page.windows], [("08:00", "12:00"), ("13:00–18:00", "")])
        self.assertEqual(self.page.windows[1].note.stringValue(), "时间写成 08:00 这样")
        self.type(self.page.delay_max, "9")
        self.save()
        self.assertEqual((self.bar_text(), self.saved()["schedule"]["windows"]), ("设置已保存", windows))
        self.segment(self.page.mode, "windows")
        self.save()
        self.assertIn("13:00–18:00", self.bar_text())  # 说得出是哪一段写错了
        self.assertEqual(self.saved()["schedule"]["mode"], "always")
        self.type(self.page.windows[1].start, "13:00")
        self.type(self.page.windows[1].end, "18:00")
        self.save()
        self.assertEqual(self.saved()["schedule"], {"mode": "windows", "windows": ["08:00-12:00", "13:00-18:00"]})

    def test_choosing_a_mission(self):
        row = self.page.rows[3]
        self.choose(row.chapter, "第五章")
        self.assertEqual(row.name.stringValue(), "")
        self.assertEqual((row.hint.stringValue(), row.alert.isHidden()), ("请选择或输入任务名", False))
        self.assertEqual(list(row.name.objectValues()), ["武装侦察", "主力舰出动", "航空援护", "夜间强袭作战"])
        row.name.selectItemAtIndex_(0)
        self.assertEqual((row.fields()["name"], self.app.dirty), ("武装侦察", True))
        self.assertTrue(row.alert.isHidden())
        self.type(row.name, "护航任务")
        self.assertEqual(row.hint.stringValue(), "这个任务在第二章")
        self.assertEqual(row.name.numberOfItems(), 4)

    def test_changing_the_chapter_only_drops_a_mission_known_to_be_elsewhere(self):
        row = self.page.rows[3]
        self.choose(row.chapter, "第二章")  # 选回同一章
        self.assertEqual((row.name.stringValue(), self.app.dirty), ("护航任务", False))
        self.choose(row.chapter, "第三章")  # 这一章没有收录任务，没法判断
        self.assertEqual((row.name.stringValue(), self.app.dirty), ("护航任务", True))

    def test_chapter_outside_the_list_is_kept(self):
        missions = [{**CONFIG["expeditions"][0], "chapter": "第十二章", "name": "新任务"}, *CONFIG["expeditions"][1:]]
        self.reopen(expeditions=missions)
        self.assertEqual(self.page.rows[0].fields(), {"fleet": 5, "enabled": True, "chapter": "第十二章", "name": "新任务"})
        self.type(self.page.delay_max, "9")
        self.save()
        self.assertEqual(self.saved()["expeditions"][0], missions[0])

    def test_mission_picked_from_the_list_is_treated_like_a_typed_one(self):
        """换章节会清空下拉列表，已经选好的任务只在确定不属于新章节时才清掉。"""
        row = self.page.rows[3]
        row.name.selectItemAtIndex_(1)
        self.assertEqual(row.name.stringValue(), "远航训练")
        self.choose(row.chapter, "第三章")
        self.assertEqual(row.name.stringValue(), "远航训练")
        self.choose(row.chapter, "第五章")
        self.assertEqual(row.name.stringValue(), "")

    def test_switch_reached_with_the_keyboard(self):
        """打开「键盘导航」后，焦点可以停在开关上，这时没有正在输入的框。"""
        control = self.page.rows[0].enabled
        self.assertTrue(self.app.window.makeFirstResponder_(control))
        self.assertIs(self.app.window.firstResponder(), control)
        self.toggle(control, False)
        self.assertTrue(self.app.dirty)

    def test_disabled_fleet_cannot_be_edited(self):
        row = self.page.rows[2]
        self.assertFalse(row.name.isEnabled() or row.chapter.isEnabled())
        self.toggle(row.enabled, True)
        self.assertTrue(row.name.isEnabled() and row.chapter.isEnabled())

    def test_time_windows(self):
        self.assertTrue(self.page.window_area.isHidden())
        self.segment(self.page.mode, "windows")
        self.assertFalse(self.page.window_area.isHidden())
        self.assertEqual([item.times() for item in self.page.windows], [("08:00", "12:00"), ("22:00", "02:00")])
        self.page._add_window()
        self.type(self.page.windows[2].start, "13:00")
        self.type(self.page.windows[2].end, "18:30")
        self.assertEqual(self.page.windows[2].note.stringValue(), "共 5 小时 30 分钟")
        self.click(self.page.windows[0].remove)
        self.save()
        self.assertEqual(self.saved()["schedule"], {"mode": "windows", "windows": ["22:00-02:00", "13:00-18:30"]})
        self.click(self.page.windows[1].remove)
        self.assertFalse(self.page.windows[0].remove.isEnabled())  # 至少留一段
        self.assertEqual(len(self.page.window_list.arrangedSubviews()), 1)  # 删掉的那行不再显示
        self.save()
        self.type(self.page.windows[0].start, "21:00")
        self.assertTrue(self.app.dirty)
        self.save()
        self.page._add_window()
        self.assertTrue(self.app.dirty and self.page.windows[0].remove.isEnabled())

    def test_unfinished_window_does_not_block_all_day_mode(self):
        self.segment(self.page.mode, "windows")
        self.type(self.page.windows[0].end, "9点")
        self.assertEqual(self.page.windows[0].note.stringValue(), "时间写成 08:00 这样")
        self.save()
        self.assertNotEqual(self.bar_text(), "设置已保存")
        self.segment(self.page.mode, "always")
        self.type(self.page.delay_max, "9")
        self.save()
        self.assertEqual((self.bar_text(), self.saved()["schedule"]), ("设置已保存", CONFIG["schedule"]))

    def test_dry_run_can_always_be_turned_on_and_turned_off_again_when_nothing_runs(self):
        self.permissions["模拟输入"] = False
        self.toggle(self.page.dry_run, True)
        self.toggle(self.page.dry_run, False)
        self.assertEqual((self.app.dry_run, self.alerts), (False, []))
        self.assertTrue(self.app.log_page.text.string().endswith("演练模式已关闭\n"))
        self.permissions["模拟输入"] = True
        runner = self.start()
        self.permissions["模拟输入"] = False
        self.toggle(self.page.dry_run, True)
        self.assertEqual((runner.dry_run, self.alerts), (True, []))

    def test_dry_run_applies_at_once_and_is_not_saved(self):
        runner, before = self.start(), self.saved()
        self.toggle(self.page.dry_run, True)
        self.assertEqual((runner.dry_run, self.app.dirty, self.saved()), (True, False, before))
        self.permissions["模拟输入"] = False
        self.toggle(self.page.dry_run, False)
        self.assertTrue(runner.dry_run and ui_kit.is_on(self.page.dry_run))
        self.assertEqual(self.alerts, ["缺少运行权限"])
        self.permissions["模拟输入"] = True
        self.toggle(self.page.dry_run, False)
        self.assertFalse(runner.dry_run)

    def test_dry_run_says_when_it_applies_and_stays_visible(self):
        runner = self.start()
        self.toggle(self.page.dry_run, True)
        self.assertIn("演练模式已打开，这一轮处理完后生效", self.app.log_page.text.string())
        runner.emit("state", {"state": "sleeping", "message": "等待舰队回港", "next_check": time.time() + 600})
        self.assertEqual((self.title(), self.app.sidebar.status.stringValue()), ("等待舰队回港（演练模式）",) * 2)
        self.assertIn("等待中（演练模式）", self.app.menu_state.title())
        self.toggle(self.page.dry_run, False)
        self.assertEqual(self.title(), "等待舰队回港")
        self.toggle(self.page.dry_run, True)
        self.assertIn("演练模式已打开，只识别不点击", self.app.log_page.text.string())

    def test_failed_login_item_change_is_undone(self):
        self.login_result = (False, "没有权限")
        self.toggle(self.automation.login_item, False)
        self.assertTrue(ui_kit.is_on(self.automation.login_item))
        self.assertEqual((self.alerts, self.app.dirty), (["开机自启设置失败"], False))

    def test_sending_a_test_notification(self):
        sent, results, usable = [], [(True, "已送达"), (False, "超时")], []

        class Notifier:
            def __init__(self, **kwargs):
                sent.append((kwargs["macos_enabled"], kwargs["webhook_url"]))

            def send_test(self):
                return results.pop(0)

        def thread(target, **kwargs):
            usable.append(bool(self.automation.test.isEnabled()))
            return types.SimpleNamespace(start=target)

        with mock.patch.object(gui, "Notifier", Notifier), \
             mock.patch.object(gui, "threading", types.SimpleNamespace(Thread=thread)):
            self.automation.webhook.setStringValue_("没有协议")
            self.click(self.automation.test)
            self.assertEqual((self.alerts, sent), (["Webhook 地址无效"], []))
            self.automation.webhook.setStringValue_(" https://example.com/hook ")
            self.click(self.automation.test)
            self.click(self.automation.test)
        self.assertEqual((self.alerts[1:], sent),
                         (["测试通知已发送", "测试通知失败"], [(True, "https://example.com/hook")] * 2))
        self.assertEqual(usable, [False, False])  # 发送期间按钮不能再点
        self.assertTrue(self.automation.test.isEnabled())


class LogPageTests(GuiTestCase):
    def add(self, *messages, level="INFO"):
        for message in messages:
            self.app._append_log({"message": message, "level": level, "time": time.time()})

    def lines(self):
        return [line.split("  ", 1)[1] for line in self.app.log_page.text.string().splitlines()]

    def fill(self, extra=0):
        """填到差 extra 条就要删旧内容。"""
        count = ui_pages.MAX_LOG_LINES + ui_pages.TRIM_LOG_LINES - 1 - extra
        self.add(*(f"第 {number} 条" for number in range(count)))
        return count

    def test_old_lines_are_dropped_together_with_their_text(self):
        page = self.app.log_page
        count = self.fill()
        self.assertEqual((len(page.entries), self.lines()[0]), (count, "第 0 条"))
        self.add("📊 最后一条")
        self.assertEqual((len(page.entries), len(page.lengths)), (ui_pages.MAX_LOG_LINES,) * 2)
        self.assertEqual((self.lines()[0], self.lines()[-1], len(self.lines())),
                         (f"第 {ui_pages.TRIM_LOG_LINES} 条", "📊 最后一条", ui_pages.MAX_LOG_LINES))
        self.assertEqual(sum(page.lengths), page.text.textStorage().length())

    def test_filters_and_search_apply_to_old_and_new_lines(self):
        page = self.app.log_page
        self.assertFalse(page.empty.isHidden())
        self.add("下次检查：18:00", "✅ 续派 航空援护")
        self.add("窗口被遮挡", level="WARNING")
        self.segment(page.filter, "key")
        self.assertEqual(self.lines(), ["✅ 续派 航空援护", "窗口被遮挡"])
        self.add("下次检查：19:00", "📊 结算")
        self.assertEqual(self.lines(), ["✅ 续派 航空援护", "窗口被遮挡", "📊 结算"])
        self.segment(page.filter, "all")
        page.search.setStringValue_("下次")
        page.refresh()
        self.assertEqual(self.lines(), ["下次检查：18:00", "下次检查：19:00"])
        self.assertTrue(page.empty.isHidden())
        page.search.setStringValue_("找不到")
        page.refresh()
        self.assertEqual((self.lines(), page.empty.isHidden()), ([], False))

    def test_changing_the_filter_drops_what_is_over_the_limit(self):
        page = self.app.log_page
        count = self.fill()
        page.refresh()
        self.assertEqual((len(page.entries), len(page.lengths), len(self.lines())), (ui_pages.MAX_LOG_LINES,) * 3)
        self.assertEqual(self.lines()[-1], f"第 {count - 1} 条")

    def test_warnings_and_errors_stand_out_and_wrapped_lines_are_indented(self):
        for level in ("INFO", "WARNING", "ERROR"):
            self.add("一行日志", level=level)
        storage, colors, start = self.app.log_page.text.textStorage(), [], 0
        for length in self.app.log_page.lengths:
            attributes, _ = storage.attributesAtIndex_effectiveRange_(start, None)
            colors.append(attributes[kit.NSForegroundColorAttributeName])
            self.assertGreater(attributes[kit.NSParagraphStyleAttributeName].headIndent(), 0)
            start += length
        self.assertEqual(colors, [ui_pages.PRIMARY, ui_pages.WARN_TEXT, ui_pages.ERROR_TEXT])
        self.assertEqual(len(set(colors)), 3)

    def test_trimming_with_a_filter_keeps_text_in_step(self):
        page = self.app.log_page
        self.segment(page.filter, "alert")
        self.add("第一条警告", level="WARNING")
        self.fill(extra=1)
        self.assertEqual(self.lines(), ["第一条警告"])
        self.add("普通")
        self.assertEqual(self.lines(), [])

    def test_follows_new_lines_only_while_at_the_bottom(self):
        page = self.app.log_page
        self.app.window.layoutIfNeeded()

        def top():
            return page.scroll.contentView().documentVisibleRect().origin.y

        self.fill()
        bottom = top()
        self.assertGreater(bottom, 1000)
        self.assertTrue(page._at_end())
        page.text.scrollRangeToVisible_((0, 0))
        self.assertLess(top(), 10)
        self.add("新的一条", "又一条")
        self.assertLess(top(), 10)
        self.assertEqual(self.lines()[0], "第 0 条")  # 正在看的内容不移动
        page.scroll_to_end()
        self.add("回到底部后的一条")
        self.assertTrue(page._at_end())
        self.assertEqual((self.lines()[0], len(page.entries)),
                         (f"第 {ui_pages.TRIM_LOG_LINES + 2} 条", ui_pages.MAX_LOG_LINES))

    def test_keeps_following_when_the_visible_part_gets_smaller(self):
        page, window = self.app.log_page, self.app.window
        self.app.sidebar.select("log")
        window.setContentSize_((1100, 900))
        window.layoutIfNeeded()
        self.add(*(f"第 {number} 条" + "，窗口变窄就要多折一行" * 8 for number in range(200)))
        for name, change in (
            ("变矮", lambda: window.setContentSize_((1100, 640))), ("只变窄", lambda: window.setContentSize_((870, 640))),
            ("变小", lambda: window.setContentSize_((860, 560))),
            ("底部出现未保存提示", lambda: self.type(self.app.expedition.delay_max, "9")),
            ("变大", lambda: window.setContentSize_((1000, 800))), ("提示消失", self.app.revert),
        ):
            with self.subTest(name):
                change()
                window.layoutIfNeeded()
                self.assertTrue(page._at_end())
                self.add("新的一条")
                self.assertTrue(page._at_end() and page.following)

    def test_stays_at_the_bottom_when_the_window_suddenly_gets_much_shorter(self):
        """例如双击标题栏还原窗口。文本框的高度跟着窗口一起变的话，会一下跳到最开头。"""
        page, window = self.app.log_page, self.app.window
        self.app.sidebar.select("log")
        window.setContentSize_((1100, 900))
        window.layoutIfNeeded()
        self.add(*(f"第 {number} 条" for number in range(300)))
        window.setContentSize_((1100, 560))
        window.layoutIfNeeded()
        self.assertTrue(page._at_end() and page.following)

    def test_jumping_back_to_the_bottom_resumes_following_even_if_lines_arrived_meanwhile(self):
        page = self.app.log_page
        self.app.window.layoutIfNeeded()
        self.add(*(f"第 {number} 条" for number in range(200)))
        page.text.scrollRangeToVisible_((0, 0))
        self.add("翻看时来的新内容")
        self.assertFalse(page.following)
        page.text.scrollRangeToVisible_((page.text.textStorage().length(), 0))  # 一步跳到底
        self.assertTrue(page.following)
        self.add("又一条")
        self.assertTrue(page.following and page._at_end())
        page.text.scrollRangeToVisible_((0, 0))  # 刚加完一行就往上翻，也不会被拉回底部
        self.assertFalse(page.following or page._at_end())

    def test_filtering_while_reading_old_lines_goes_back_to_following(self):
        page = self.app.log_page
        self.app.window.layoutIfNeeded()
        self.add(*(f"第 {number} 条" for number in range(300)))
        page.text.scrollRangeToVisible_((0, 0))
        self.assertFalse(page.following)
        self.segment(page.filter, "alert")  # 一条都不剩，不用滚动也算在底部
        self.assertTrue(page.following)
        self.segment(page.filter, "all")
        self.assertTrue(page.following and page._at_end())

    def test_reading_old_lines_cannot_pile_up_new_ones_forever(self):
        page = self.app.log_page
        self.app.window.layoutIfNeeded()
        self.fill()
        page.text.scrollRangeToVisible_((0, 0))
        self.assertFalse(page.following)
        self.add(*("又一条" for _ in range(ui_pages.MAX_LOG_LINES)))
        self.assertLess(len(page.entries), 2 * ui_pages.MAX_LOG_LINES)
        self.assertEqual(sum(page.lengths), page.text.textStorage().length())
        self.assertFalse(page.following)
        self.app.sidebar.select("expedition")  # 换到别的页面就回到底部，不停在旧内容上
        self.assertTrue(page.following and page._at_end())

    def test_undo_in_the_search_box_updates_the_list(self):
        page = self.app.log_page
        self.app.sidebar.select("log")
        self.add("✅ 续派 航空援护", "下次检查：18:00")
        self.write(page.search, "续派")
        page.refresh()
        self.assertEqual(len(self.lines()), 1)
        self.press("undo:")
        self.assertEqual((page.search.stringValue(), len(self.lines())), ("", 2))

    def test_messages_of_the_window_itself_are_shown(self):
        gui.log.info("演练模式已关闭")
        self.assertEqual(self.lines(), ["演练模式已关闭"])

    def test_opening_files(self):
        self.app.open_shots()
        self.app.open_log_file()
        self.write_stats({"2026-12-21": {"collects": 3, "great_successes": 3}})  # 值守期间后台写的
        self.app.open_summary_log()
        self.app.open_shots()  # 文件夹已经有了也能打开
        self.assertEqual([path.name for path in self.opened], ["shots", "wsgr.log", gui.DAILY_SUMMARY_FILENAME, "shots"])
        self.assertTrue(all(path.exists() for path in self.opened))
        self.assertIn("2026-12-21", self.opened[2].read_text(encoding="utf-8"))


class EarningsTests(GuiTestCase):
    def setUp(self):
        super().setUp()
        self.today = date.today()
        self.last_month = self.today.replace(day=1) - timedelta(days=1)
        self.write_stats({
            self.today.isoformat(): {"collects": 4, "great_successes": 3, "successes": 1,
                                     "resources": {"fuel": 1200, "ammo": 300}},
            self.last_month.isoformat(): {"collects": 9, "great_successes": 9, "resources": {"steel": 20000}},
        })
        self.app._refresh_stats()
        self.page = self.app.earnings

    def cells(self):
        return {cell.key: cell for view, cells in self.page.weeks if not view.isHidden() for cell in cells}

    def test_month_navigation(self):
        self.assertEqual(self.page.title.stringValue(), f"{self.today.year} 年 {self.today.month} 月")
        self.assertFalse(self.page.next.isEnabled())
        self.assertEqual(self.page.totals.values["收取次数"].stringValue(), "4")
        self.page._shift(-1)
        self.assertEqual(self.page.title.stringValue(), f"{self.last_month.year} 年 {self.last_month.month} 月")
        tiles = self.page.totals.values
        self.assertEqual((tiles["钢"].stringValue(), tiles["钢"].toolTip()), ("2万", "20,000"))
        self.assertEqual((tiles["收取次数"].toolTip(), tiles["大成功率"].toolTip()),
                         ("9 次，1 天有远征记录", "大成功 9 次，共收取 9 次"))
        self.assertEqual(self.app.overview.today.values["油"].toolTip(), "1,200")
        self.click(self.page.next)
        self.assertFalse(self.page.next.isEnabled())
        for _ in range(12):  # 有的月份占 4 周，有的占 6 周，多出来的行不显示
            self.page._shift(-1)
            weeks = calendar.monthcalendar(self.page.year, self.page.month)
            self.assertEqual([bool(view.isHidden()) for view, _ in self.page.weeks], [index >= len(weeks) for index in range(6)])

    def test_selecting_a_day_shows_its_details(self):
        self.assertIn("收取 4 次", self.page.day_counts.stringValue())
        self.assertIn("油 1,200", self.page.day_resources.stringValue())
        self.page._shift(-1)
        self.click(self.cells()[self.last_month.isoformat()])
        self.assertIn(self.last_month.isoformat(), self.page.day_title.stringValue())
        self.assertIn("收取 9 次", self.page.day_counts.stringValue())
        self.page._show_today()
        self.assertEqual((self.page.year, self.page.month), (self.today.year, self.today.month))

    def test_follows_today_past_midnight_unless_another_day_was_chosen(self):
        tomorrow = self.today + timedelta(days=1)
        later = type("Later", (date,), {"today": classmethod(lambda cls: tomorrow)})
        with mock.patch.object(calendar_ui, "date", later):
            self.app._refresh_stats()
            self.assertEqual((self.page.selected, self.page.year, self.page.month), (tomorrow, tomorrow.year, tomorrow.month))
            self.assertIn(tomorrow.isoformat(), self.page.day_title.stringValue())
        self.app._refresh_stats()
        self.page._shift((self.last_month.year - self.page.year) * 12 + self.last_month.month - self.page.month)
        self.click(self.cells()[self.last_month.isoformat()])
        with mock.patch.object(calendar_ui, "date", later):
            self.app._refresh_stats()
            self.assertEqual((self.page.selected, self.page.month), (self.last_month, self.last_month.month))

    def test_metric_changes_numbers_and_shades(self):
        def shown():
            cell = self.cells()[self.today.isoformat()]
            return cell.caption, round(cell.ratio, 2)

        other = self.today.replace(day=2 if self.today.day == 1 else 1)
        self.write_stats({self.today.isoformat(): {"collects": 4, "resources": {"fuel": 1200, "ammo": 300}},
                          other.isoformat(): {"collects": 8, "resources": {"ammo": 300}}})
        self.app._refresh_stats()
        self.assertEqual(shown(), ("4", 0.5))
        self.segment(self.page.metric, "ammo")
        self.assertEqual(shown(), ("300", 1.0))
        self.segment(self.page.metric, "bauxite")
        self.assertEqual(shown(), ("", 0.0))

    def test_future_days_cannot_be_selected(self):
        for key, cell in self.cells().items():
            self.assertEqual(bool(cell.isEnabled()), key <= self.today.isoformat(), key)

    def export_to(self, target, response=None):
        self.suggested = []
        panel = types.SimpleNamespace(
            setNameFieldStringValue_=self.suggested.append, URL=lambda: types.SimpleNamespace(path=lambda: str(target)),
            runModal=lambda: kit.NSModalResponseOK if response is None else response)
        shown = []
        workspace = types.SimpleNamespace(activateFileViewerSelectingURLs_=shown.append)
        with mock.patch.object(kit, "NSSavePanel", types.SimpleNamespace(savePanel=lambda: panel)), \
             mock.patch.object(kit, "NSWorkspace", types.SimpleNamespace(sharedWorkspace=lambda: workspace)):
            self.page._export()
        return shown

    def test_csv_export_opens_in_excel_with_chinese_headers(self):
        target = self.root / "收益.csv"
        self.assertEqual(len(self.export_to(target)), 1)
        self.assertEqual(self.suggested, [f"远征收益-{self.today:%Y%m%d}.csv"])
        self.assertTrue(target.read_bytes().startswith(b"\xef\xbb\xbf"))
        with target.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.reader(file))
        self.assertEqual((rows[0][0], len(rows)), ("日期", 3))
        self.assertEqual([row[0] for row in rows[1:]], [self.last_month.isoformat(), self.today.isoformat()])

    def test_cancelled_or_failed_export(self):
        target = self.root / "收益.csv"
        self.export_to(target, response=kit.NSModalResponseCancel)
        self.assertFalse(target.exists())
        self.assertEqual(self.export_to(self.root / "不存在" / "收益.csv"), [])
        self.assertEqual(self.alerts, ["导出失败"])


class FakeRecorder:
    """不监听真正的鼠标；每次点击由测试告诉它。"""

    def __init__(self, ctl, on_change):
        self.on_change, self.clicks, self.idle, self.note = on_change, 0, 0.0, ""
        self.cancelled = self.listening = self.closed = self.watching = False
        self.error = self.listen_error = None
        self.win = types.SimpleNamespace(x=100, y=100, width=1051, height=820)

    count = property(lambda self: self.clicks)

    def prepare(self):
        assert self.watching, "切到游戏之前就要开始监听"
        if self.error:
            raise self.error
        self.listening = True

    def listen(self):
        if self.listen_error:
            raise self.listen_error
        self.watching = True

    def click(self):
        self.clicks += 1
        self.on_change()

    def idle_seconds(self):
        return self.idle

    def finish(self, name, *, abandoned=False):
        self.close()
        return Recording(name, (Step(1.0, 0.1, ((0.0, 5.0, 50.0),)),) * self.clicks, 1.0, (1051, 820), "home") \
            if self.clicks else None

    def close(self):
        self.cancelled = self.closed = True
        self.listening = False


class FakePlayer:
    """只记录收到的命令；进度由测试发出。"""

    def __init__(self, recording, ctl, *, realistic, on_event):
        self.recording, self.realistic, self.emit = recording, realistic, on_event
        self.times, self.calls = recording.times, []

    start = lambda self: self.calls.append("start")
    stop = lambda self: self.calls.append("stop")
    join = lambda self, timeout: self.calls.append("join")
    close = lambda self: self.calls.append("close")

    def end(self, result, message=""):
        self.emit("end", {"result": result, "message": message})


class RecordingTests(GuiTestCase):
    def setUp(self):
        self.recorders, self.players, self.threads, self.placed, self.notices = [], [], [], [], []
        self.panel_shown = False
        self.error = self.listen_error = None

        def make_recorder(*args):
            recorder = FakeRecorder(*args)
            recorder.error, recorder.listen_error = self.error, self.listen_error
            self.recorders.append(recorder)
            return recorder

        def make_player(*args, **kwargs):
            self.players.append(FakePlayer(*args, **kwargs))
            return self.players[-1]

        def thread(target, **kwargs):
            return types.SimpleNamespace(start=lambda: self.threads.append(target))

        def place(panel, win):
            self.placed.append(win)
            self.panel_shown = True

        notifier = types.SimpleNamespace(from_config=lambda cfg, logger: types.SimpleNamespace(
            notify=lambda title, message, level: self.notices.append((title, level))))
        for target, name, value in (
            (gui, "Recorder", make_recorder), (gui, "Player", make_player), (gui, "Notifier", notifier),
            (gui, "threading", types.SimpleNamespace(Thread=thread)),
            (gui.TaskPanel, "place", place), (gui.TaskPanel, "hide", lambda panel: setattr(self, "panel_shown", False)),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        super().setUp()
        self.page = self.app.recordings_page

    def record(self, clicks=2):
        self.click(self.page.buttons["record"])
        if self.threads:
            self.threads.pop()()
        for _ in range(clicks):
            self.recorders[-1].click()
        return self.recorders[-1]

    def add(self, clicks=2):
        self.record(clicks)
        self.click(self.page.buttons["finish"])
        return self.page.rows[0]

    def play(self, row):
        self.click(row.play)
        return self.players[-1]

    def buttons(self):
        return [name for name, button in self.page.buttons.items() if not button.isHidden()]

    def stored(self):
        return json.loads((self.root / "recordings.json").read_text(encoding="utf-8"))

    def status(self):
        return self.page.title.stringValue(), self.page.detail.stringValue()

    def test_record_then_name_it_and_set_the_count(self):
        self.assertFalse(self.page.empty.superview().isHidden())
        self.record(clicks=0)
        self.assertEqual((self.buttons(), self.status()[0], self.placed), (["finish"], "正在录制", [self.recorders[0].win]))
        self.recorders[0].click()
        self.assertIn("已录 1 步", self.status()[1])
        self.assertIn("已录 1 步", self.app.task_panel.detail.stringValue())
        self.assertEqual((self.app.menu_task.title(), self.app.menu_task.isHidden()), ("结束录制：正在录制", False))
        self.assertTrue(self.panel_shown)
        self.click(self.page.buttons["finish"])
        self.assertFalse(self.panel_shown)
        self.assertEqual((self.buttons(), self.status()[0]), (["record"], "录好了 1 步"))
        self.assertTrue(self.app.menu_task.isHidden())
        self.assertTrue(self.page.empty.superview().isHidden())
        row = self.page.rows[0]
        self.assertIsNotNone(row.name.currentEditor())  # 直接就能打字起名
        self.type(row.name, " 演习 ")
        self.type(row.times, "12")
        self.assertEqual([(item["name"], item["times"]) for item in self.stored()["recordings"]], [("演习", 12)])
        self.type(row.times, "")  # 还没填完，先不存
        self.assertEqual(self.stored()["recordings"][0]["times"], 12)

    def enter(self, field, text):
        """打完字按回车。"""
        self.write(field, text)
        field.currentEditor().doCommandBySelector_("insertNewline:")
        self.let_system_work()

    def test_enter_confirms_and_leaves_the_field(self):
        later = []
        with mock.patch.object(recordings_ui, "after", lambda seconds, callback: later.append(callback)):
            row = self.add()
            for field, hint, text, shown, saved in (
                (row.name, row.name_hint, " 演习 ", "演习", ("演习", 1)), (row.times, row.times_hint, "１２", "12", ("演习", 12)),
            ):
                self.assertTrue(hint.view.isHidden())
                self.enter(field, text)
                self.assertIsNone(field.currentEditor())  # 光标不留在里面
                self.assertIsNone(ui_kit.editing_field(self.app.window))
                self.assertEqual((field.stringValue(), hint.view.isHidden(), hint.text.stringValue()), (shown, False, "已保存"))
                self.assertEqual([(item["name"], item["times"]) for item in self.stored()["recordings"]], [saved])
            self.assertTrue(row.name_hint.instead.isHidden())  # 让开位置，别的东西不挪动
            self.enter(row.name, "战役")  # 又存了一次：前一次的计时到了，不能把它关掉
            later[0]()
            self.assertFalse(row.name_hint.view.isHidden())
            later[-1]()
            later[1]()
            self.assertTrue(row.name_hint.view.isHidden() and row.times_hint.view.isHidden())
            self.assertFalse(row.name_hint.instead.isHidden())
            self.enter(row.name, "战役")
            self.write(row.name, "战役 2")  # 接着改，「已保存」就不算数了
            self.assertTrue(row.name_hint.view.isHidden())

    def test_enter_with_a_wrong_count_stays_in_the_field(self):
        row, later = self.add(), []
        with mock.patch.object(recordings_ui, "after", lambda seconds, callback: later.append(callback)):
            for text in ("0", "abc", "", "1000"):
                self.enter(row.times, text)
                self.assertIsNotNone(row.times.currentEditor())
                self.assertEqual((row.times_hint.view.isHidden(), row.times_hint.text.stringValue()), (False, "填 1～999 的整数"))
            self.assertEqual((self.stored()["recordings"][0]["times"], self.alerts, later), (1, [], []))
            self.write(row.times, "5")
            self.assertTrue(row.times_hint.view.isHidden())
            with mock.patch.object(self.app.recordings, "save", side_effect=OSError("磁盘满了")):
                self.enter(row.times, "7")
                self.enter(row.name, "x")
            self.assertTrue(row.times_hint.view.isHidden() and row.name_hint.view.isHidden())  # 没存成，不能说已保存

    def test_other_keys_and_fields_are_left_alone(self):
        field = self.add().name
        action = field.target()
        for command in ("insertTab:", "cancelOperation:", "moveLeft:"):
            self.assertFalse(action.control_textView_doCommandBySelector_(field, None, command))
        self.assertFalse(self.app.automation.webhook.target().control_textView_doCommandBySelector_(None, None, "insertNewline:"))

    def test_recordings_are_still_there_after_reopening(self):
        self.type(self.add().name, "早的")
        self.type(self.add().name, "晚的")
        self.toggle(self.page.realistic, False)
        self.reopen()
        page = self.app.recordings_page
        self.assertEqual([row.name.stringValue() for row in page.rows], ["晚的", "早的"])
        self.assertFalse(ui_kit.is_on(page.realistic))
        self.assertIn("从港口开始", page.rows[0].recording.describe())

    def test_play_uses_the_count_and_the_switch(self):
        row = self.add()
        self.assertTrue(ui_kit.is_on(self.page.realistic))  # 默认开着
        row.times.setStringValue_("３")  # 没有离开输入框就点了「执行」
        player = self.play(row)
        self.assertEqual((player.times, player.realistic, player.calls), (3, True, ["start"]))
        self.assertEqual(self.buttons(), ["stop"])
        self.assertFalse(row.play.isEnabled() or row.remove.isEnabled())
        player.emit("progress", {"message": "第 1/3 次"})
        self.assertIn("第 1/3 次", self.status()[1])
        self.assertFalse(self.panel_shown)  # 不占鼠标，不用浮窗；在这一页和菜单栏里停
        self.assertEqual((self.app.menu_task.title(), self.app.menu_task.isHidden()),
                         (f"停止：正在执行「{row.recording.name}」", False))
        player.end("done", "共执行 3 次")
        self.assertEqual(player.calls, ["start", "close"])
        self.assertEqual((self.buttons(), self.status()), (["record"], (f"「{row.recording.name}」执行完了", "共执行 3 次")))
        self.assertTrue(row.play.isEnabled())
        self.assertEqual(self.notices, [])  # 很快就做完了，你还在看着
        self.toggle(self.page.realistic, False)
        self.assertFalse(self.play(row).realistic)

    def test_wrong_count_is_explained(self):
        row = self.add()
        for text in ("0", "abc", "", "1000", "1.5"):
            row.times.setStringValue_(text)
            self.click(row.play)
        self.assertEqual((self.alerts, self.players), (["执行次数不对"] * 5, []))

    def test_stop_playing(self):
        player = self.play(self.add())
        self.click(self.page.buttons["stop"])
        self.assertEqual((player.calls, self.status()[0]), (["start", "stop"], "正在停止…"))
        player.emit("progress", {"message": "第 1/1 次"})  # 停下之前发出的，不能把按钮变回来
        self.assertEqual(self.status()[0], "正在停止…")
        player.end("stopped", "已停止")
        self.assertIn("已停止", self.status()[0])
        self.assertEqual((self.buttons(), self.notices), (["record"], []))

    def test_waiting_for_the_window_is_seen_without_the_main_window(self):
        row = self.add()
        player = self.play(row)
        waiting = f"「{row.recording.name}」在等游戏窗口"
        player.emit("waiting", {"message": "看不到游戏窗口", "remind": False})
        self.assertEqual((self.status(), self.app.menu_task.title()), ((waiting, "看不到游戏窗口"), f"停止：{waiting}"))
        self.assertEqual(self.notices, [])  # 切一下桌面很平常，等久了才提醒
        player.emit("waiting", {"message": "看不到游戏窗口", "remind": True})
        self.assertEqual(self.notices, [(waiting, "warning")])
        player.emit("progress", {"message": "第 1/1 次"})
        self.assertIn("正在执行", self.app.menu_task.title())

    def test_you_are_notified_when_it_fails_or_took_long(self):
        row = self.add()
        self.play(row).end("failed", "游戏断线了")
        self.assertIn("没有执行完", self.status()[0])
        player = self.play(row)
        self.app.task_began -= gui.NOTIFY_AFTER_SECONDS + 1
        player.end("done")
        self.assertEqual([level for _, level in self.notices], ["warning", "info"])

    def test_buttons_outside_the_page_finish_or_stop(self):
        self.record()
        self.click(self.app.task_panel.button)
        self.assertEqual(self.status()[0], "录好了 2 步")
        player = self.play(self.page.rows[0])
        self.app.press_task()  # 菜单栏里的「停止」
        self.assertEqual(player.calls, ["start", "stop"])

    def test_what_was_not_recorded_is_said_until_the_end(self):
        recorder = self.record()
        recorder.note = "滚轮不会录下"
        recorder.on_change()
        for detail in (self.page.detail, self.app.task_panel.detail):
            self.assertIn("已录 2 步。滚轮不会录下", detail.stringValue())
        self.assertEqual(self.page.status.tone, "warn")
        self.click(self.page.buttons["finish"])
        self.assertIn("滚轮不会录下", self.status()[1])
        self.assertEqual((self.status()[0], self.page.status.tone), ("录好了 2 步", "warn"))

    def test_nothing_recorded(self):
        self.record(clicks=0)
        self.click(self.page.buttons["finish"])
        self.assertEqual((self.status()[0], self.page.rows), ("没有录到操作", []))
        self.assertIn("标题栏", self.status()[1])
        self.record(clicks=0).note = "切回游戏的那一下没有录"
        self.click(self.page.buttons["finish"])
        self.assertEqual(self.status(), ("没有录到操作", "切回游戏的那一下没有录"))
        self.assertFalse((self.root / "recordings.json").exists())

    def test_cancelled_while_waiting_for_the_guard(self):
        self.click(self.page.buttons["record"])
        first = self.recorders[0]
        self.click(self.page.buttons["stop"])
        self.assertTrue(first.cancelled)
        self.assertEqual(self.buttons(), ["record"])
        self.click(self.page.buttons["record"])
        self.threads.pop(0)()  # 取消的那次这才准备好：不能当成新的这次
        self.assertEqual((first.closed, first.listening, self.status()[0]), (True, False, "正在打开游戏…"))
        self.threads.pop()()
        self.assertTrue(self.recorders[1].listening)

    def test_why_recording_did_not_start(self):
        self.error = RuntimeError("游戏没有运行，先打开游戏再试")
        self.record(clicks=0)
        self.assertEqual((self.status(), self.buttons()), (("没有开始录制", "游戏没有运行，先打开游戏再试"), ["record"]))
        self.assertTrue(self.recorders[0].closed)
        self.error, self.listen_error = None, RuntimeError("系统没有允许监听鼠标")
        self.assertTrue(self.record(clicks=0).closed)
        self.assertEqual(self.status()[1], "系统没有允许监听鼠标")

    def test_forgotten_recording_is_finished_and_kept(self):
        recorder = self.record()
        opened = list(self.opened)
        recorder.idle = gui.RECORDING_IDLE_SECONDS - 1
        self.app._tick()
        self.assertTrue(recorder.listening)
        recorder.idle += 2
        self.app._tick()
        self.assertEqual((len(self.page.rows), self.buttons(), self.opened), (1, ["record"], opened))  # 不弹窗口打扰
        self.assertIn("10 分钟没有点游戏", self.status()[1])

    def test_only_one_thing_at_a_time(self):
        row = self.add()
        self.record(clicks=0)
        self.app.play_recording(row.recording, "1")
        self.app.start_recording()
        self.assertEqual((len(self.recorders), self.players), (2, []))

    def test_permissions_and_dry_run(self):
        row = self.add()
        self.permissions["辅助功能"] = False
        self.click(self.page.buttons["record"])
        self.click(row.play)
        self.assertEqual(self.alerts, ["缺少运行权限"] * 2)
        self.permissions["辅助功能"] = True
        self.app.dry_run = True
        self.click(row.play)
        self.assertEqual((self.alerts[2:], self.players, len(self.recorders)), (["演练模式开着"], [], 1))

    def test_delete_asks_first(self):
        self.add()
        self.click(self.page.rows[0].remove)
        self.assertEqual(len(self.page.rows), 1)
        self.alert_answer = True
        self.click(self.page.rows[0].remove)
        self.assertEqual((self.page.rows, self.stored()["recordings"]), ([], []))
        self.assertFalse(self.page.empty.superview().isHidden())

    def test_quitting_keeps_what_was_recorded(self):
        recorder = self.record()
        self.app.shutdown()
        self.assertTrue(recorder.closed)
        self.assertEqual(len(self.stored()["recordings"]), 1)

    def test_quitting_while_preparing(self):
        self.click(self.page.buttons["record"])
        self.app.shutdown()
        self.threads.pop()()
        self.assertEqual((self.recorders[0].closed, self.recorders[0].listening), (True, False))

    def test_quitting_stops_playing(self):
        player = self.play(self.add())
        self.app.shutdown()
        self.assertEqual(player.calls, ["start", "stop", "join", "close"])

    def test_quitting_does_not_open_the_game_once_the_guard_is_done(self):
        """退出要等值守做完这一轮；这时还在排队的录制和执行也得取消，不然会把游戏切到最前面。"""
        self.start()
        self.click(self.page.buttons["record"])
        self.assertEqual(self.app.prepare_to_quit(), kit.NSTerminateLater)
        self.assertTrue(self.recorders[0].cancelled)
        self.app.player = player = FakePlayer(Recording("", (), 1.0, (1, 1)), None, realistic=True, on_event=None)
        self.app.task_action = "stop"
        self.app.prepare_to_quit()
        self.assertEqual(player.calls, ["stop"])

    def test_failing_to_save_is_told(self):
        with mock.patch.object(self.app.recordings, "save", side_effect=OSError("磁盘满了")):
            self.add()
        self.assertEqual((self.alerts, len(self.page.rows)), (["没有保存成功"], 1))


class PanelPlaceTests(unittest.TestCase):
    """小浮窗放在游戏窗口外面，不挡要点的地方。坐标以左下角为原点。"""
    screen = kit.NSMakeRect(0, 0, 1920, 1000)

    def test_first_free_side(self):
        size, gap = recordings_ui.PANEL_SIZE, recordings_ui.PANEL_GAP
        for name, window, expected in (
            ("上", (400, 50, 1000, 800), (900 - size[0] / 2, 850 + gap)),
            ("下", (400, 150, 1000, 840), (900 - size[0] / 2, 150 - gap - size[1])),
            ("右", (0, 20, 1200, 960), (1200 + gap, 500 - size[1] / 2)),
            ("左", (720, 20, 1200, 960), (720 - gap - size[0], 500 - size[1] / 2)),
            ("放不下", (100, 0, 1700, 1000), None),
            ("窗口有一半在屏幕外", (-600, 50, 1000, 800), (0, 850 + gap)),
        ):
            with self.subTest(name):
                self.assertEqual(recordings_ui.panel_origin(kit.NSMakeRect(*window), self.screen), expected)


class QuitTests(GuiTestCase):
    def setUp(self):
        super().setUp()
        self.replies, self.terminated = [], []
        app = types.SimpleNamespace(replyToApplicationShouldTerminate_=self.replies.append,
                                    terminate_=self.terminated.append)
        patcher = mock.patch.object(kit, "NSApplication", types.SimpleNamespace(sharedApplication=lambda: app))
        patcher.start()
        self.addCleanup(patcher.stop)

    def quit(self):
        return self.delegate.applicationShouldTerminate_(None)

    def fire_after(self, timer, seconds):
        now = time.monotonic()
        with mock.patch.object(gui.time, "monotonic", lambda: now + seconds):
            timer.fire()

    def test_quits_at_once_when_nothing_is_running(self):
        self.assertEqual((self.quit(), self.replies), (kit.NSTerminateNow, []))
        self.assertTrue(self.delegate.applicationShouldTerminateAfterLastWindowClosed_(None))  # 已经在退出，不再留在菜单栏

    def test_quits_at_once_when_the_run_has_just_ended(self):
        self.start().finish(gui.EXIT_OK)  # 界面还没来得及刷新
        self.assertEqual(self.quit(), kit.NSTerminateNow)

    def test_waits_until_the_round_has_finished(self):
        runner = self.start()
        runner.emit("state", {"state": "running", "message": "正在处理远征", "next_check": None})
        self.assertEqual((self.quit(), runner.calls), (kit.NSTerminateLater, ["stop"]))
        timer = self.timers[-1]
        self.assertTrue(timer.repeats)
        self.fire_after(timer, 30)
        self.assertEqual(self.replies, [])
        runner.finish(gui.EXIT_OK)
        timer.fire()
        self.assertEqual((self.replies, timer.live), ([True], False))

    def test_choosing_quit_again_does_not_cut_the_round_short(self):
        self.app.quit()
        self.assertEqual(self.terminated, [None])
        self.start()
        self.assertEqual(self.quit(), kit.NSTerminateLater)
        self.app.quit()
        self.assertEqual((self.terminated, self.replies), ([None], []))

    def test_quitting_after_pressing_stop_still_waits_for_the_round(self):
        self.start()
        self.click(self.app.overview.buttons["stop"])
        self.assertEqual(self.quit(), kit.NSTerminateLater)
        self.fire_after(self.timers[-1], 30)
        self.assertEqual(self.replies, [])

    def test_quitting_after_the_settings_could_not_be_read(self):
        self.config_path.write_text("{", encoding="utf-8")
        broken = gui.Assistant(self.delegate)
        with self.assertRaises(Exception):
            broken.launch()
        broken.shutdown()

    def test_an_error_while_quitting_does_not_keep_the_app_open(self):
        with mock.patch.object(self.app, "prepare_to_quit", side_effect=RuntimeError):
            self.assertEqual(self.quit(), kit.NSTerminateNow)
        self.assertEqual(self.errors, ["退出前停止运行时出错"])
        self.errors.clear()

    def test_does_not_wait_forever(self):
        for state, limit in (("running", gui.QUIT_WAIT_SECONDS), ("sleeping", 3)):
            with self.subTest(state=state):
                self.replies.clear()
                self.app.runner, self.app.stop_pending = None, False
                self.app.start()
                self.runners[-1].emit("state", {"state": state, "message": "", "next_check": None})
                self.quit()
                self.fire_after(self.timers[-1], limit - 0.5)
                self.assertEqual(self.replies, [])
                self.fire_after(self.timers[-1], limit + 0.5)
                self.assertEqual(self.replies, [True])

    def test_closing_the_window_follows_the_saved_setting(self):
        window = mock.Mock()
        self.assertIs(self.delegate.windowShouldClose_(window), False)
        window.orderOut_.assert_called_once()
        self.assertFalse(self.delegate.applicationShouldTerminateAfterLastWindowClosed_(None))
        self.app.base_cfg["minimize_to_menubar"] = False
        self.assertTrue(self.delegate.windowShouldClose_(window))
        window.orderOut_.assert_called_once()
        self.assertTrue(self.delegate.applicationShouldTerminateAfterLastWindowClosed_(None))

    def test_shutdown_stops_everything_once(self):
        runner = self.start()
        self.app.shutdown()
        self.app.shutdown()
        self.assertEqual(runner.calls, ["stop", "join"])
        self.assertTrue(self.bar.removed)
        runner.emit("state", {"state": "error", "message": "退出后", "next_check": None})
        self.app._append_log({"message": "退出后"})
        self.assertEqual(self.title(), "正在启动…")
        self.assertNotIn("退出后", self.app.log_page.text.string())


if __name__ == "__main__":
    unittest.main()
