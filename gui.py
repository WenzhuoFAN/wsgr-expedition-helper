"""战舰少女R 远征助手的 macOS 图形界面：窗口、菜单栏，以及界面与后台运行的衔接。"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from copy import deepcopy
from datetime import date
from functools import wraps
from pathlib import Path

import AppKit as kit
from Foundation import (
    NSMakeRect, NSMakeSize, NSObject, NSUndoManagerDidRedoChangeNotification, NSUndoManagerDidUndoChangeNotification,
    NSURL,
)
from PyObjCTools import AppHelper

from wsgr_bot import autostart, permissions
from wsgr_bot.bot import DEFAULT_BUNDLE_ID, Controller, GameUse
from wsgr_bot.calendar_ui import EarningsPage
from wsgr_bot.dashboard_model import (
    LogEntry, MissionDurations, StateView, available_actions, current_status, describe_fleet, describe_state, next_return_text,
    parse_log_text, recent_bars,
)
from wsgr_bot.gui_model import (
    build_schedule, config_from_form, describe_row, form_from_config, format_status_line, window_fields,
)
from wsgr_bot.notify import Notifier, validate_webhook_url
from wsgr_bot.recorder import Player, Recorder
from wsgr_bot.recording import Recording, RecordingStore, parse_times
from wsgr_bot.recordings_ui import IDLE as TASK_IDLE, RecordingsPage, TaskPanel
from wsgr_bot.retention import (
    RetentionFileHandler,
    cleanup_logs,
    load_retention_hours,
    parse_retention_hours,
    prune_shots,
    prune_stdout_log,
)
from wsgr_bot.runner import EXIT_CONFIG, EXIT_ERROR, EXIT_OK, EXIT_SAFETY, Runner, active_config
from wsgr_bot.stats import DAILY_SUMMARY_FILENAME, StatsStore, format_daily_summary
from wsgr_bot.ui_kit import (
    WSSidebar, after, column, editing_field, is_on, menu_item, observe, pin, set_on, show_alert, symbol,
)
from wsgr_bot.ui_pages import MAX_LOG_LINES, PAUSE_OPTIONS, AutomationPage, ExpeditionPage, LogPage, OverviewPage, SaveBar

PROJECT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT_DIR / "config.json"
WINDOW_TITLE = "战舰少女R 远征助手"
PRIVACY_URL = "x-apple.systempreferences:com.apple.preference.security?"
CLEANUP_INTERVAL_SECONDS = 15 * 60
QUIT_WAIT_SECONDS = 60  # 退出时最多等正在处理的一轮这么久；一次收取 11～16 秒，中途用户还在动鼠标就更久
PAGES = (
    ("overview", "总览", "square.grid.2x2"),
    ("expedition", "远征设置", "sailboat"),
    ("recordings", "操作录制", "record.circle"),
    ("automation", "值守与通知", "bell"),
    ("earnings", "收益", "chart.bar"),
    ("log", "日志", "list.bullet.rectangle"),
)
EXIT_MESSAGES = {
    EXIT_OK: "", EXIT_ERROR: "运行失败，请到「日志」页查看原因", EXIT_CONFIG: "配置无效",
    EXIT_SAFETY: "安全停止，请到「日志」页查看原因",
}
CHECKING_TEXT = "马上检查…"
RECORDING_IDLE_SECONDS = 10 * 60  # 录制时这么久没点过，当作忘了结束：录制期间不收远征，不能一直占着
NOTIFY_AFTER_SECONDS = 60  # 执行了这么久才做完，你可能已经走开了，发个通知
log = logging.getLogger("wsgr_gui")


def setup_logging():
    path = PROJECT_DIR / "logs" / "wsgr.log"
    path.parent.mkdir(exist_ok=True)
    retention_hours = load_retention_hours(CONFIG_PATH)
    runner_log = logging.getLogger("wsgr")
    for handler in runner_log.handlers:
        if isinstance(handler, RetentionFileHandler) and Path(handler.baseFilename) == path:
            handler.max_age_hours = retention_hours
            break
    else:
        handler = RetentionFileHandler(path, max_age_hours=retention_hours)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    for logger in (runner_log, log):
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    prune_shots(PROJECT_DIR / "logs" / "shots", retention_hours)
    prune_stdout_log(PROJECT_DIR / "logs" / "gui-stdout.log", retention_hours)


def read_config() -> dict:
    """读取 config.json；写错时说清是哪一处。"""
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError("还没有 config.json：把 config.example.json 复制一份，改名为 config.json") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"config.json 第 {exc.lineno} 行附近格式不对，检查有没有漏掉逗号、引号或括号") from exc
    except UnicodeDecodeError as exc:
        raise ValueError("config.json 要用 UTF-8 编码保存") from exc
    try:
        form_from_config(cfg)
    except ValueError as exc:
        raise ValueError(f"config.json 有一处不对：{exc}") from exc
    return cfg


def save_config(cfg):
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=CONFIG_PATH.parent,
            prefix=".config-", suffix=".tmp", delete=False,
        ) as file:
            temporary_path = Path(file.name)
            json.dump(cfg, file, ensure_ascii=False, indent=2)
            file.write("\n")
        os.replace(temporary_path, CONFIG_PATH)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def guarded(callback):
    @wraps(callback)
    def invoke(*args):
        try:
            return callback(*args)
        except Exception:
            log.exception("界面回调 %s 出错", callback.__name__)
    return invoke


def open_path(path: Path):
    kit.NSWorkspace.sharedWorkspace().openURL_(NSURL.fileURLWithPath_(str(path)))


class PageLogHandler(logging.Handler):
    """把界面自己的日志也送到日志页；运行日志由 Runner 的事件送来。"""

    def __init__(self, show):
        super().__init__(logging.INFO)
        self.show = show

    def emit(self, record):
        AppHelper.callAfter(self.show, {
            "level": record.levelname, "message": record.getMessage(), "time": record.created,
        })


class Assistant:
    """主程序：管理窗口、菜单栏、设置和后台运行。界面方法都在主线程调用。"""

    def __init__(self, delegate):
        self.delegate = delegate
        self.window = None
        self.runner: Runner | None = None
        self.run_token = None  # 只接收当前这次运行的事件
        self.once = False
        self.stop_pending = False
        self.dry_run = False
        self.state, self.message, self.next_check = "stopped", "", None
        self.before_check = self.state, self.message, self.next_check  # 按「立即检查」之前的样子
        self.actions: dict[str, bool] = {}
        self.statuses: dict[int, dict] = {}
        self.dirty = False
        self.closing = False
        self.quitting = False
        self.testing_notify = False
        self.recorder: Recorder | None = None  # 正在录制（或准备录制）
        self.player: Player | None = None  # 正在执行录好的操作
        self.task_action = "record"  # 「操作录制」页现在显示哪个按钮：record / finish / stop
        self.timers = []
        self.status_item = None
        self.game_use: GameUse | None = None

    # ----- 启动与界面搭建 -----
    def launch(self):
        try:
            self.base_cfg = read_config()
        except ValueError as exc:
            raise ValueError(f"{exc}。改好后重新打开。\n\n{CONFIG_PATH}") from exc
        logs = PROJECT_DIR / "logs"
        self.stats_store = StatsStore(logs / "stats.json", summary_log_path=logs / DAILY_SUMMARY_FILENAME)
        try:
            self.stats_store.sync_summary_log()
        except OSError:
            log.debug("无法更新每日汇总日志", exc_info=True)
        self.durations = MissionDurations()
        self.game_use = GameUse(self.base_cfg.get("bundle_id", DEFAULT_BUNDLE_ID))
        self.game_use.open()
        self.recordings = RecordingStore(PROJECT_DIR / "recordings.json")
        self._build_window()
        self._build_main_menu()
        self._build_status_bar()
        self._load_form()
        self.recordings_page.load()
        self._show_task(TASK_IDLE, "record")
        self._load_log_history()
        log.addHandler(PageLogHandler(self._append_log))
        self._refresh_stats()
        self.refresh_permissions()
        self.show_page("overview")

    def show_and_schedule(self):
        """显示窗口、启动计时器，并按设置自动开始值守。"""
        self.window.center()
        self.window.setFrameAutosaveName_("WSGRMainWindow")
        self.show_window()
        self.timers = [
            after(1.0, self._tick, repeats=True),
            after(5.0, self.refresh_permissions, repeats=True),
            # 空闲待机时也按保留期持续清理旧截图和日志
            after(CLEANUP_INTERVAL_SECONDS, self._cleanup_logs, repeats=True),
        ]
        if self.base_cfg.get("auto_start_on_launch"):
            after(0.8, self._auto_start)

    def _build_window(self):
        style = (kit.NSWindowStyleMaskTitled | kit.NSWindowStyleMaskClosable | kit.NSWindowStyleMaskMiniaturizable
                 | kit.NSWindowStyleMaskResizable | kit.NSWindowStyleMaskFullSizeContentView)
        self.window = kit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, 960, 700), style, kit.NSBackingStoreBuffered, False)
        self.window.setReleasedWhenClosed_(False)
        self.window.setDelegate_(self.delegate)
        self.window.setToolbar_(kit.NSToolbar.alloc().initWithIdentifier_("main"))
        self.window.setToolbarStyle_(kit.NSWindowToolbarStyleUnified)
        self.window.setAutorecalculatesKeyViewLoop_(True)  # 时段会增减，按 Tab 的顺序要跟着更新
        self.undo_observer = observe(
            None, (NSUndoManagerDidUndoChangeNotification, NSUndoManagerDidRedoChangeNotification), self._text_undone)

        self.overview = OverviewPage(self)
        self.expedition = ExpeditionPage(self)
        self.recordings_page = RecordingsPage(self)
        self.task_panel = TaskPanel(self.press_task)
        self.automation = AutomationPage(self)
        self.earnings = EarningsPage(self.stats_store, self.open_summary_log)
        self.log_page = LogPage(self)
        self.save_bar = SaveBar(self)
        self.pages = {"overview": self.overview, "expedition": self.expedition, "recordings": self.recordings_page,
                      "automation": self.automation, "earnings": self.earnings, "log": self.log_page}
        host = kit.NSView.alloc().init()
        for page in self.pages.values():
            pin(page.view, host)
        content = kit.NSView.alloc().init()
        pin(column([host, self.save_bar.view], spacing=0), content, guide=content.safeAreaLayoutGuide())

        self.sidebar = WSSidebar.alloc().init().setup(PAGES, self.show_page)
        split = kit.NSSplitViewController.alloc().init()
        for view, make, width in (
            (self.sidebar.view, kit.NSSplitViewItem.sidebarWithViewController_, 190),
            (content, kit.NSSplitViewItem.splitViewItemWithViewController_, 640),
        ):
            controller = kit.NSViewController.alloc().init()
            controller.setView_(view)
            item = make(controller)
            item.setMinimumThickness_(width)
            item.setCanCollapse_(False)
            split.addSplitViewItem_(item)
        split.splitViewItems()[0].setMaximumThickness_(240)
        self.window.setContentViewController_(split)
        self.window.setContentMinSize_(NSMakeSize(860, 560))
        self.window.setContentSize_(NSMakeSize(960, 700))

    def _run_items(self) -> dict[str, object]:
        """值守操作的菜单项；主菜单和菜单栏图标各用一份。"""
        items = {}
        for name, title, callback, key in (
            ("start", "开始值守", self.start, "r"), ("once", "只检查一次", self.run_once, ""),
            ("check", "立即检查", self.check_now, "k"), ("pause", "暂停", None, ""), ("resume", "继续", self.resume, ""),
            ("stop", "停止值守", self.stop, "."),
        ):
            items[name] = menu_item(title, callback, key, enabled=lambda name=name: self.actions.get(name, False))
        pause = kit.NSMenu.alloc().initWithTitle_("暂停")
        for title, seconds in PAUSE_OPTIONS:
            pause.addItem_(menu_item(title, lambda seconds=seconds: self.pause(seconds),
                                     enabled=lambda: self.actions.get("pause", False)))
        items["pause"].setSubmenu_(pause)
        return items

    def _build_main_menu(self):
        def system(title, selector, key="", shift=False):
            item = kit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, selector, key)
            if shift:
                item.setKeyEquivalentModifierMask_(kit.NSEventModifierFlagCommand | kit.NSEventModifierFlagShift)
            return item

        line = kit.NSMenuItem.separatorItem
        main_menu = kit.NSMenu.alloc().init()
        for title, items in (
            (WINDOW_TITLE, [system("隐藏远征助手", "hide:", "h"), line(), system("退出远征助手", "terminate:", "q")]),
            ("值守", [*self._run_items().values(), line(),
                    menu_item("保存设置", self.save, "s", enabled=lambda: self.dirty),
                    menu_item("还原未保存的更改", self.revert, enabled=lambda: self.dirty)]),
            ("编辑", [system("撤销", "undo:", "z"), system("重做", "redo:", "z", shift=True), line(),
                    system("剪切", "cut:", "x"), system("复制", "copy:", "c"), system("粘贴", "paste:", "v"),
                    system("全选", "selectAll:", "a"), line(), menu_item("搜索日志", self.search_log, "f")]),
            ("显示", [menu_item(name, lambda key=key: self.sidebar.select(key), str(number))
                    for number, (key, name, _) in enumerate(PAGES, 1)]),
            ("窗口", [system("最小化", "performMiniaturize:", "m"), system("关闭窗口", "performClose:", "w")]),
        ):
            parent = kit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, None, "")
            menu = kit.NSMenu.alloc().initWithTitle_(title)
            for item in items:
                menu.addItem_(item)
            parent.setSubmenu_(menu)
            main_menu.addItem_(parent)
        kit.NSApplication.sharedApplication().setMainMenu_(main_menu)

    def _build_status_bar(self):
        self.status_item = kit.NSStatusBar.systemStatusBar().statusItemWithLength_(kit.NSVariableStatusItemLength)
        button = self.status_item.button()
        image = kit.NSImage.alloc().initWithContentsOfFile_(str(PROJECT_DIR / "assets" / "icon.png"))
        if image is not None:
            image.setSize_(NSMakeSize(18, 18))
        else:
            image = symbol("sailboat")
        button.setImage_(image)
        button.setImagePosition_(kit.NSImageLeading)
        self.menu_state = menu_item("")
        self.menu_stats = menu_item("")
        self.menu_fleets = {row["fleet"]: menu_item("") for row in form_from_config(self.base_cfg)["rows"]}
        self.menu_actions = self._run_items()
        self.menu_task = menu_item("停止", self.press_task)
        line = kit.NSMenuItem.separatorItem
        menu = kit.NSMenu.alloc().init()
        for item in (
            self.menu_task, self.menu_state, self.menu_stats, line(), *self.menu_fleets.values(), line(), *self.menu_actions.values(),
            line(), menu_item("打开主窗口", self.show_window), menu_item("查看收益…", self.show_earnings), line(),
            menu_item("退出远征助手", self.quit),
        ):
            menu.addItem_(item)
        for item in self.menu_actions.values():
            item.setKeyEquivalent_("")  # 快捷键只在主菜单里显示一份
        self.status_item.setMenu_(menu)

    def show_page(self, key: str):
        self.page = key
        for name, page in self.pages.items():
            page.view.setHidden_(name != key)
        self.window.setTitle_(next(title for name, title, _ in PAGES if name == key))
        self.log_page.scroll_to_end()  # 离开时也回到底部，不停在旧内容上
        self._sync()

    def show_window(self):
        self.window.makeKeyAndOrderFront_(None)
        kit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)

    def show_earnings(self):
        self.sidebar.select("earnings")
        self.show_window()

    def search_log(self):
        self.sidebar.select("log")
        self.window.makeFirstResponder_(self.log_page.search)

    # ----- 设置 -----
    def _load_form(self):
        """把已保存的配置填进界面。"""
        form = form_from_config(self.base_cfg)
        self.fleet_rows = form["rows"]
        self.expedition.load(form)
        self.automation.load(form)
        set_on(self.automation.login_item, autostart.is_enabled())
        self.saved_fields = self._fields()
        self.dirty = False
        self.save_bar.hide()

    def _fields(self) -> dict:
        return {**self.expedition.fields(), **self.automation.fields()}

    def settings_changed(self):
        self.dirty = self._fields() != self.saved_fields
        if self.dirty:
            self.save_bar.show("有未保存的更改", "active", actions=True)
            field = editing_field(self.window)
            if field is not None:  # 提示条可能盖住正在输入的框，滚到看得见的地方
                self.window.contentView().layoutSubtreeIfNeeded()
                field.scrollRectToVisible_(field.bounds())
        else:
            self.save_bar.hide()

    def _text_undone(self):
        """用 ⌘Z 撤销或重做输入框的内容时，系统不通知「内容变了」，在这里补上。"""
        field = editing_field(self.window)
        if field is not None:
            field.target().invoke_(None)

    def revert(self):
        self.window.makeFirstResponder_(None)
        self._load_form()

    def save(self) -> bool:
        """保存设置；正在值守时会在两轮之间换上，不用先停止。"""
        self.window.makeFirstResponder_(None)  # 提交正在编辑的文本
        try:
            cfg = self._form_config(read_config() if CONFIG_PATH.exists() else self.base_cfg)
            self._run_config(cfg)  # 先确认后台会接受，再写入文件
            save_config(cfg)
        except (ValueError, OSError) as exc:
            log.warning("无法保存设置：%s", exc)
            self.save_bar.show(str(exc), "error", actions=True)
            return False
        self.base_cfg = cfg
        self._load_form()
        notice = "设置已保存"
        if self.runner is not None:
            self._apply_settings()
            notice = ("已保存，恢复值守后生效" if self.runner.paused else
                      "已保存，这一轮结束后生效" if self.state == "running" else "已保存，下一轮按新设置处理")
        log.info(notice)
        self.save_bar.show(notice, "ok", actions=False)
        after(2.5, lambda: self.dirty or self.save_bar.hide())
        self._sync()
        return True

    def _form_config(self, base: dict) -> dict:
        """在 base 上换掉页面里改过的项目。没改过的沿用 base，软件开着时手工改的文件就不会被盖掉。"""
        form = form_from_config(base)
        changed = {key: value for key, value in self._fields().items() if value != self.saved_fields[key]}
        if "rows" in changed:  # 四支舰队各算一项
            changed["rows"] = [mine if mine != saved else theirs for mine, saved, theirs in
                               zip(changed["rows"], self.saved_fields["rows"], form["rows"])]
        form.update(changed)
        if "windows" in changed:
            form.update(window_fields(changed["windows"], required=form["mode"] == "windows"))
        return config_from_form(form, base)

    @staticmethod
    def _run_config(cfg: dict) -> dict:
        """运行用的配置：只含已启用的远征，并经过校验。"""
        return {**active_config(cfg), "_base_dir": str(PROJECT_DIR)}

    def _apply_settings(self):
        cfg = self._run_config(self.base_cfg)
        self.runner.update_config(cfg, build_schedule(cfg), dry_run=self.dry_run)

    def toggle_dry_run(self):
        wanted = is_on(self.expedition.dry_run)
        missing = self._missing_permissions()
        if self.runner is not None and not wanted and missing:
            set_on(self.expedition.dry_run, True)
            show_alert("缺少运行权限", f"关闭演练模式后会真的点击游戏，但还没有获得：{'、'.join(missing)}。")
            return
        self.dry_run = wanted
        if self.runner is not None:
            self._apply_settings()
        effect = "，这一轮处理完后生效" if self.state == "running" else "，只识别不点击" if wanted else ""
        log.info("演练模式已%s%s", "打开" if wanted else "关闭", effect)
        self._sync()

    def toggle_login_item(self):
        ok, message = autostart.set_enabled(is_on(self.automation.login_item), project_dir=PROJECT_DIR)
        if ok:
            log.info("%s", message)
        else:
            set_on(self.automation.login_item, autostart.is_enabled())
            log.warning("%s", message)
            show_alert("开机自启设置失败", message)

    def test_notify(self):
        if self.testing_notify:
            return
        self.window.makeFirstResponder_(None)
        fields = self.automation.fields()
        webhook_url = fields["webhook_url"].strip()
        ok, error = validate_webhook_url(webhook_url)
        if not ok:
            show_alert("Webhook 地址无效", error)
            return
        self.testing_notify = True
        self.automation.test.setEnabled_(False)

        def worker():
            notifier = Notifier(macos_enabled=fields["macos_notify"], webhook_url=webhook_url, logger=log)
            AppHelper.callAfter(self._finish_test_notify, *notifier.send_test())

        threading.Thread(target=worker, name="wsgr-test-notify", daemon=True).start()

    @guarded
    def _finish_test_notify(self, success, detail):
        self.testing_notify = False
        if self.closing:
            return
        self.automation.test.setEnabled_(True)
        log.log(logging.INFO if success else logging.WARNING, "%s", detail)
        show_alert("测试通知已发送" if success else "测试通知失败", detail, info=success)

    # ----- 运行控制 -----
    def start(self, once: bool = False):
        if self.runner is not None:
            return
        if self.dirty and not self.save():
            self.show_window()
            show_alert("无法开始", "设置里有一项填写不对，改好后再开始。具体原因见窗口底部的提示。")
            return
        if not self.dry_run and not self._permitted():
            return
        token = object()

        def on_event(kind, data):
            try:
                # Runner 会在下一轮继续更新同一份舰队状态列表。
                AppHelper.callAfter(self._receive_event, token, kind, deepcopy(data))
            except Exception:
                log.exception("无法转发运行事件 %s", kind)

        try:
            # 手工改过的文件写法不一定规范，整理成页面上显示的样子。不读页面：输入法里可能有没打完的字
            self.base_cfg = config_from_form(form_from_config(self.base_cfg), self.base_cfg)
            cfg = self._run_config(self.base_cfg)
            self.game_use.forget()
            runner = Runner(cfg, build_schedule(cfg), dry_run=self.dry_run, once=once, on_event=on_event,
                            game_use=self.game_use)
            runner.start()
        except Exception as exc:
            log.exception("无法开始运行")
            show_alert("无法开始运行", str(exc))
            return
        self.runner, self.run_token, self.once = runner, token, once
        self.statuses = {}
        self._set_state("running", "正在启动…")

    def run_once(self):
        self.start(once=True)

    def check_now(self):
        if self.runner is not None and self.runner.check_now():
            self.before_check = self.state, self.message, self.next_check
            self._set_state("running", CHECKING_TEXT)

    def pause(self, seconds: float | None):
        if self.runner is not None:
            self.runner.pause(seconds)
            if self.message == CHECKING_TEXT:  # 还没开始的检查被暂停取消了
                self._set_state(*self.before_check)
            self._sync()

    def resume(self):
        if self.runner is not None:
            self.runner.resume()
            self._sync()

    def stop(self):
        if self.runner is not None and not self.stop_pending:
            self.stop_pending = True
            self.runner.stop()
            self._set_state("running", "正在停止…")

    def _auto_start(self):
        if self.closing or self.runner is not None:
            return
        missing = self._missing_permissions()
        if missing and not self.dry_run:
            log.warning("已开启「打开软件后自动开始值守」，但还缺少权限（%s），授权后请手动开始。", "、".join(missing))
            return
        self.start()

    def _finish_run(self):
        exit_code = self.runner.exit_code
        self.runner = None
        self.stop_pending = False
        if exit_code is None:
            log.error("后台运行意外结束，未返回退出码")
        state = "stopped" if exit_code == EXIT_OK else "error"
        if self.state != state:  # 正常情况下 Runner 的最后一个事件已经给出了状态和原因
            self._set_state(state, EXIT_MESSAGES.get(exit_code, "运行意外结束，请到「日志」页查看原因"))

    @guarded
    def _receive_event(self, token, kind, data):
        if self.closing or token is not self.run_token:
            return
        if kind == "state":
            state = data["state"]
            if self.runner is None and state != self.state:
                return
            if self.stop_pending and state not in ("stopped", "error"):
                return
            self._set_state(state, data.get("message", ""), data.get("next_check"))
        elif kind == "status":
            self.statuses = {status["fleet"]: status for status in data["expeditions"]}
            for status in data["expeditions"]:
                self.durations.learn(status["name"], status["remaining"])
            self._sync()
        elif kind == "stats":
            self._refresh_stats()
        elif kind == "log":
            self._append_log(data)

    # ----- 录制与执行 -----
    def _game(self) -> Controller:
        return Controller(self.base_cfg.get("bundle_id", DEFAULT_BUNDLE_ID), False, PROJECT_DIR / "logs" / "shots")

    def _show_task(self, view: StateView, action: str, *, enabled: bool = True):
        self.task_action = action
        self.recordings_page.show(view, action, enabled=enabled)
        text = "结束录制" if action == "finish" else "停止"
        self.task_panel.show(view, text)
        self.menu_task.setTitle_(f"{text}：{view.title}")
        self.menu_task.setHidden_(action == "record")

    def _end_task(self, view: StateView):
        self.recorder = self.player = None
        self.task_panel.hide()
        self._show_task(view, "record")

    def press_task(self):
        """录制时的小浮窗和菜单栏里的按钮。"""
        if self.task_action == "finish":
            self.finish_recording()
        else:
            self.stop_task()

    def stop_task(self):
        if self.player is not None:
            self.player.stop()
            self._show_task(StateView("正在停止…", "", "active", "stop.circle"), "stop", enabled=False)
        elif self.recorder is not None:  # 还在准备；后台准备完会自己收尾
            self.recorder.cancelled = True
            self._end_task(TASK_IDLE)

    def start_recording(self):
        if self.recorder is not None or self.player is not None or not self._permitted():
            return
        recorder = self.recorder = Recorder(self._game(), self._recording_changed)
        self._show_task(StateView("正在打开游戏…", "值守正在处理远征的话，要等这一轮做完", "active", "hourglass"), "stop")
        try:
            recorder.listen()
        except Exception as exc:
            self._recording_ready(recorder, str(exc))
            return

        def worker():
            error = ""
            try:
                recorder.prepare()
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            AppHelper.callAfter(self._recording_ready, recorder, error)

        threading.Thread(target=worker, name="wsgr-prepare-recording", daemon=True).start()

    @guarded
    def _recording_ready(self, recorder: Recorder, error: str):
        if self.closing or recorder is not self.recorder:
            recorder.close()
            return
        if error:
            recorder.close()
            log.warning("没有开始录制：%s", error)
            self._end_task(StateView("没有开始录制", error, "warn", "exclamationmark.triangle.fill"))
            return
        log.info("开始录制操作")
        self._recording_changed()
        self.task_panel.place(recorder.win)

    def _recording_changed(self):
        recorder = self.recorder
        detail = f"已录 {recorder.count} 步，点完后点「结束录制」" if recorder.count else "照平时那样点游戏"
        if recorder.note:
            detail = f"已录 {recorder.count} 步。{recorder.note}"
        self._show_task(StateView("正在录制", detail, "warn" if recorder.note else "active", "record.circle.fill"), "finish")

    def finish_recording(self, *, abandoned: bool = False):
        if self.recorder is None or not self.recorder.listening:
            return
        recording = self.recorder.finish(self.recordings.new_name(), abandoned=abandoned)
        note = self.recorder.note
        if recording is None:
            log.info("录制结束，没有录到操作")
            self._end_task(StateView("没有录到操作", note or "只录游戏画面里的点击，标题栏和别的窗口不算",
                                     "warn" if note else "idle", "record.circle"))
            return
        self.recordings.items.insert(0, recording)
        self.save_recordings()
        self.recordings_page.load()
        log.info("录好了「%s」：%s", recording.name, recording.describe())
        why = f"{RECORDING_IDLE_SECONDS // 60} 分钟没有点游戏，已自动结束录制。" if abandoned else ""
        if note:
            why += f"注意：{note}。"
        self._end_task(StateView(f"录好了 {len(recording.steps)} 步", f"{why}在下面起个名字，填好次数就可以执行",
                                 "warn" if note else "ok",
                                 "exclamationmark.triangle.fill" if note else "checkmark.circle.fill"))
        if not abandoned:
            self.sidebar.select("recordings")
            self.show_window()
            self.window.makeFirstResponder_(self.recordings_page.rows[0].name)

    def play_recording(self, recording: Recording, times: str):
        if self.recorder is not None or self.player is not None:
            return
        try:
            recording.times = parse_times(times)
        except ValueError as exc:
            show_alert("执行次数不对", f"{exc}。")
            return
        if self.dry_run:
            show_alert("演练模式开着", "演练模式只识别画面、不点击。先在「远征设置」里关掉，再执行录好的操作。")
            return
        if not self._permitted():
            return

        def on_event(kind, data):
            AppHelper.callAfter(self._receive_task_event, player, kind, data)

        player = Player(recording, self._game(), realistic=self.recordings.realistic, on_event=on_event)
        self.player, self.task_name, self.task_began = player, recording.name or "未命名", time.monotonic()
        log.info("开始执行「%s」，共 %d 次", self.task_name, recording.times)
        self._show_task(StateView(f"正在执行「{self.task_name}」", "", "active", "play.circle.fill"), "stop")
        player.start()

    @guarded
    def _receive_task_event(self, player: Player, kind: str, data: dict):
        if self.closing or player is not self.player:
            return
        name, message = self.task_name, data["message"]
        if kind != "end":
            if not self.recordings_page.buttons["stop"].isEnabled():  # 已经点了「停止」
                return
            view = StateView(f"正在执行「{name}」", message, "active", "play.circle.fill")
            if kind == "waiting":
                view = StateView(f"「{name}」在等游戏窗口", message, "warn", "hourglass")
                if data["remind"]:
                    self._notify_task(view.title, message, "warning")
            self._show_task(view, "stop")
            return
        player.close()
        result = data["result"]
        title, tone, image = {
            "done": (f"「{name}」执行完了", "ok", "checkmark.circle.fill"),
            "stopped": (f"「{name}」已停止", "idle", "stop.circle"),
            "failed": (f"「{name}」没有执行完", "warn", "exclamationmark.triangle.fill"),
        }[result]
        log.log(logging.WARNING if result == "failed" else logging.INFO, "%s：%s", title, message)
        self._end_task(StateView(title, message, tone, image))
        if result == "failed" or (result == "done" and time.monotonic() - self.task_began > NOTIFY_AFTER_SECONDS):
            self._notify_task(title, message, "warning" if result == "failed" else "info")

    def _notify_task(self, title: str, message: str, level: str):
        Notifier.from_config(self.base_cfg, logger=log).notify(title, message, level=level)

    def delete_recording(self, recording: Recording):
        if show_alert(f"删除「{recording.name or '未命名'}」？", "删除后不能恢复。", confirm="删除"):
            self.recordings.items.remove(recording)
            self.save_recordings()
            self.recordings_page.load()

    def save_recordings(self) -> bool:
        try:
            self.recordings.save()
        except OSError as exc:
            log.warning("录好的操作没有保存成功：%s", exc)
            show_alert("没有保存成功", str(exc))
            return False
        return True

    # ----- 刷新界面 -----
    def _set_state(self, state, message="", next_check=None):
        self.state, self.message, self.next_check = state, message, next_check
        self._sync()

    def _tick(self):
        if self.runner is not None and not self.runner.is_running():
            self._finish_run()
        if self.recorder is not None and self.recorder.listening \
                and self.recorder.idle_seconds() > RECORDING_IDLE_SECONDS:
            self.finish_recording(abandoned=True)
        if date.today() != self.today:
            self._refresh_stats()  # 过了零点，「今天」要重新从零算
            self.log_page.refresh()
        self._sync()

    def _sync(self):
        """按当前状态刷新总览、侧边栏、窗口副标题和菜单栏。"""
        now, runner = time.time(), self.runner
        pausing = runner is not None and runner.paused and self.state != "paused" and not self.stop_pending
        dry_run = runner is not None and runner.dry_run
        view = describe_state(self.state, self.message, self.next_check, now=now, pausing=pausing, dry_run=dry_run,
                              background=runner is not None and runner.background)
        self.actions = available_actions(self.state, running=runner is not None, once=self.once, pausing=pausing,
                                         stopping=self.stop_pending)
        self.overview.show_state(view, self.actions)
        self.sidebar.show_status(view.title, view.tone)
        self.window.setSubtitle_("" if self.page == "overview" else " · ".join(filter(None, (view.title, view.detail))))
        statuses = [current_status(row, self.statuses.get(row["fleet"])) for row in self.fleet_rows]
        for row, status in zip(self.fleet_rows, statuses):
            card = describe_fleet(row, status, self.durations.get(row["name"]), now=now)
            self.overview.fleets[row["fleet"]].show(card)
            text = describe_row(status, now) if status else card.tag
            self.menu_fleets[row["fleet"]].setTitle_(f"第{row['fleet']}舰队：{text}")

        line = format_status_line(self.state, self.message, self.next_check, now=now, dry_run=dry_run)
        self.menu_state.setTitle_(f"状态：{line}")
        for name, item in self.menu_actions.items():
            item.setHidden_(name not in self.actions)
        if self.status_item is not None:
            button = self.status_item.button()
            button.setToolTip_(f"{WINDOW_TITLE}｜{line}")
            countdown = next_return_text(filter(None, statuses), now=now) if runner is not None else ""
            button.setTitle_(f" {countdown}" if countdown and self.base_cfg.get("menubar_countdown") else "")

    def _refresh_stats(self):
        self.today = date.today()
        self.stats_store.reload()
        day = self.stats_store.today()
        self.menu_stats.setTitle_(format_daily_summary(day))
        self.overview.show_earnings(day, recent_bars(self.stats_store.all_days(), self.today))
        self.earnings.refresh()

    def _load_log_history(self):
        try:
            text = (PROJECT_DIR / "logs" / "wsgr.log").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        self.log_page.entries.extend(parse_log_text(text, MAX_LOG_LINES))
        self.log_page.refresh()
        for entry in self.log_page.entries:
            self.durations.learn_from_log(entry.message)

    @guarded
    def _append_log(self, data):
        if not self.closing:
            entry = LogEntry(data.get("time", time.time()), data.get("level", "INFO"), data["message"])
            self.log_page.append(entry)
            self.durations.learn_from_log(entry.message)

    def _cleanup_logs(self):
        stats = cleanup_logs(PROJECT_DIR, parse_retention_hours(self.base_cfg.get("retention_hours")))
        if stats.get("errors"):
            log.warning("清理旧日志/截图时出错：%s", "；".join(stats["errors"]))

    # ----- 权限 -----
    def refresh_permissions(self, status=None) -> dict:
        status = permissions.all_status() if status is None else status
        self.automation.show_permissions(status)
        self.overview.show_missing_permissions([name for name, allowed in status.items() if allowed is not True])
        return status

    def _missing_permissions(self) -> list[str]:
        return [name for name, allowed in self.refresh_permissions().items() if allowed is not True]

    def _permitted(self) -> bool:
        """能不能操作游戏；缺权限时问要不要马上申请。"""
        missing = self._missing_permissions()
        if missing and show_alert("缺少运行权限", f"还没有获得：{'、'.join(missing)}。", confirm="立即申请权限"):
            self.request_permissions()
        return not missing

    def request_permissions(self):
        result = permissions.request_missing_permissions()
        self.refresh_permissions(result["status"])
        if not result["missing"]:
            log.info("屏幕录制、辅助功能和模拟输入权限均已获得。")
            return
        only_post_event_stale = (
            result["missing"] == ["模拟输入"]
            and result["status"].get("辅助功能") is True
            and result["status"].get("模拟输入") is False
        )
        if only_post_event_stale:
            message = "辅助功能已开启，但 macOS 需要完全退出（⌘Q）并重新打开「远征助手」后「模拟输入」才会生效。"
        else:
            message = f"仍缺少权限：{'、'.join(result['missing'])}。请在「系统设置 → 隐私与安全性」中授权。"
            if result["needs_restart_hint"]:
                message += "勾选开关后可能需要按 ⌘Q 退出并重新打开一次远征助手生效。"
        log.warning(message)
        show_alert("需要完成权限生效" if only_post_event_stale else "仍缺少权限", message)
        if not only_post_event_stale:
            for pane in result["panes"]:
                self._open_privacy_pane(pane)

    def open_permission(self, name: str):
        """打开某一项权限所在的系统设置页，没授权时顺便触发系统的申请。"""
        if name == "屏幕录制":
            permissions.request_screen_access()
            self._open_privacy_pane("Privacy_ScreenCapture")
        else:
            permissions.request_input_access()
            self._open_privacy_pane("Privacy_Accessibility")
        self.refresh_permissions()

    def _open_privacy_pane(self, pane: str):
        if not kit.NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(PRIVACY_URL + pane)):
            show_alert("无法打开系统设置", "请手动打开「系统设置 → 隐私与安全性」。")

    # ----- 打开文件 -----
    def open_shots(self):
        folder = PROJECT_DIR / "logs" / "shots"
        folder.mkdir(parents=True, exist_ok=True)
        open_path(folder)

    def open_log_file(self):
        open_path(PROJECT_DIR / "logs" / "wsgr.log")

    def open_summary_log(self):
        self.stats_store.reload()
        open_path(self.stats_store.sync_summary_log())

    # ----- 关闭与退出 -----
    def stays_in_menubar(self) -> bool:
        return not self.quitting and bool(self.base_cfg.get("minimize_to_menubar", True))

    def quit(self):
        if not self.quitting:  # 正在等一轮收尾时又点了一次「退出」：再调用一次会不等它收尾就结束
            kit.NSApplication.sharedApplication().terminate_(None)

    def prepare_to_quit(self) -> int:
        """停下后台再退出。正在处理远征时，等已经点开的收取走完，免得把游戏留在结算页。"""
        self.quitting = True
        if self.task_action == "stop":  # 不然等值守这一轮做完，它又会把游戏切到最前面
            self.stop_task()
        runner = self.runner
        if runner is None or not runner.is_running():
            return kit.NSTerminateNow
        deadline = time.monotonic() + (QUIT_WAIT_SECONDS if self.state == "running" else 3)
        self.stop()

        def check():
            if not runner.is_running() or time.monotonic() > deadline:
                timer.invalidate()
                kit.NSApplication.sharedApplication().replyToApplicationShouldTerminate_(True)

        timer = after(0.1, check, repeats=True)
        return kit.NSTerminateLater

    def shutdown(self):
        if self.closing:
            return
        self.finish_recording(abandoned=True)  # 正在录的留下来
        self.closing = self.quitting = True
        for timer in self.timers:
            timer.invalidate()
        if self.recorder is not None:
            self.recorder.cancelled = True
        if self.player is not None:
            self.player.stop()
            self.player.join(30.0)  # 平时马上就停；正按着时要等它松开
            self.player.close()
        if self.runner is not None:
            self.runner.stop()
            self.runner.join(1.0)
        if self.game_use is not None:
            self.game_use.close()
        if self.status_item is not None:
            kit.NSStatusBar.systemStatusBar().removeStatusItem_(self.status_item)
            self.status_item = None


class AppDelegate(NSObject):
    """把 AppKit 的应用和窗口回调转给 Assistant。"""

    @guarded
    def applicationDidFinishLaunching_(self, notification):
        self.assistant = Assistant(self)
        try:
            self.assistant.launch()
            self.assistant.show_and_schedule()
        except Exception as exc:
            log.exception("无法打开远征助手")
            try:
                show_alert("无法打开远征助手", str(exc))
            finally:
                self.assistant.quit()

    def applicationShouldTerminate_(self, app):
        try:
            return self.assistant.prepare_to_quit()
        except Exception:
            log.exception("退出前停止运行时出错")
            return kit.NSTerminateNow

    @guarded
    def applicationWillTerminate_(self, notification):
        self.assistant.shutdown()

    def applicationShouldTerminateAfterLastWindowClosed_(self, app):
        return not self.assistant.stays_in_menubar()

    def applicationShouldHandleReopen_hasVisibleWindows_(self, app, has_visible_windows):
        if not has_visible_windows:
            self.assistant.show_window()
        return True

    def windowShouldClose_(self, window):
        if self.assistant.stays_in_menubar():
            window.orderOut_(None)
            return False
        return True

    @guarded
    def windowDidBecomeKey_(self, notification):
        self.assistant.refresh_permissions()


def main():
    setup_logging()
    # 程序坞和菜单栏显示「远征助手」而不是「Python」
    info = kit.NSBundle.mainBundle().infoDictionary()
    try:
        info["CFBundleName"] = "远征助手"
    except Exception:
        pass
    app = kit.NSApplication.sharedApplication()
    app.setActivationPolicy_(kit.NSApplicationActivationPolicyRegular)
    icon_path = PROJECT_DIR / "assets" / "icon.icns"
    try:
        if icon_path.is_file():
            icon = kit.NSImage.alloc().initWithContentsOfFile_(str(icon_path))
            if icon is None:
                log.warning("无法读取应用图标 %s", icon_path)
            else:
                app.setApplicationIconImage_(icon)
    except Exception:
        log.warning("无法设置应用图标 %s", icon_path, exc_info=True)
    delegate = AppDelegate.alloc().init()
    app.setDelegate_(delegate)
    AppHelper.runEventLoop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log.exception("远征助手启动失败")
        raise SystemExit(1)
