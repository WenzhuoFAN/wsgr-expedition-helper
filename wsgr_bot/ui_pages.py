"""主窗口的四个页面：总览、远征设置、值守与通知、日志（收益页在 calendar_ui.py）。

页面只负责显示和收集输入。app 是 gui.py 里的 Assistant，按钮直接调用它的方法。
"""
from __future__ import annotations

from collections import deque
from datetime import date

import AppKit as kit
from Foundation import NSAttributedString, NSMakeRange, NSMakeSize, NSMaxY

from .dashboard_model import LOG_FILTERS, FleetView, LogEntry, StateView, earning_details, earning_texts
from .gui_model import (
    CHAPTERS, FLEETS, TIME_OPTIONS, auto_window_spec, describe_window, known_missions, mission_hint, window_pairs,
)
from .ui_kit import (
    ERROR_TEXT, MEDIUM, PRIMARY, SECONDARY, SEMIBOLD, TONE_COLORS, WARN_TEXT, Segmented, StatGrid, WSBarChart, WSPill,
    WSProgressBar, button, card, column, combo_box, fill_width, fix, hairline, icon, is_on, label, note_label, observe, on,
    pin, popup, pull_down, release, row, scroll_page, section, set_on, set_text, setting, setting_card, spacer, switch,
    symbol, text_field,
)

MAX_LOG_LINES = 1000
TRIM_LOG_LINES = 100  # 从开头删行要重排全文（约 50 毫秒），攒够这么多再一起删
PAUSE_OPTIONS = (("30 分钟", 30 * 60), ("1 小时", 3600), ("2 小时", 2 * 3600), ("直到手动恢复", None))


# ----- 总览 -----
class FleetCard:
    def __init__(self, fleet: int):
        self.mission = label(color=SECONDARY)
        self.tag = WSPill.alloc().init()
        self.time = label("—", size=24, weight=SEMIBOLD, digits=True, firm=True)
        self.note = label(size=11, color=SECONDARY, lines=2)  # 派不出去的原因比较长
        self.note.setAlignment_(kit.NSTextAlignmentRight)
        self.progress = WSProgressBar.alloc().init()
        self.progress.setAccessibilityLabel_(f"第{fleet}舰队远征进度")
        self.view = card(column([
            row([label(f"第{fleet}舰队", weight=SEMIBOLD, firm=True), self.mission, spacer(), self.tag]),
            row([self.time, spacer(), self.note], align=kit.NSLayoutAttributeLastBaseline),
            self.progress,
        ], spacing=9))

    def show(self, view: FleetView):
        set_text(self.mission, f"{view.mission} · {view.chapter}")
        self.tag.show(view.tag, view.tone)
        set_text(self.time, view.time_text)
        set_text(self.note, view.note)
        self.progress.show(view.progress, view.tone)


class OverviewPage:
    def __init__(self, app):
        self.missing = label(size=12, color=SECONDARY)
        self.banner = card(row([
            icon("exclamationmark.triangle.fill", size=20, color=TONE_COLORS["warn"]),
            column([label("还缺少运行权限", weight=SEMIBOLD), self.missing], spacing=2),
            spacer(),
            button("一键申请权限", app.request_permissions),
        ], spacing=12), tone="warn")

        self.symbol = "stop.circle"
        self.icon = icon(self.symbol, size=28)
        fix(self.icon, width=38)
        self.title = label(size=20, weight=SEMIBOLD)
        self.detail = label(size=12, color=SECONDARY, lines=3)
        self.buttons = {
            "once": button("只检查一次", app.run_once, tip="处理一轮远征，然后停下"),
            "start": button("开始值守", app.start, image="play.fill", primary=True),
            "check": button("立即检查", app.check_now, image="arrow.clockwise", tip="不等倒计时，马上处理一轮"),
            "pause": pull_down("暂停", [(title, lambda seconds=seconds: app.pause(seconds))
                                      for title, seconds in PAUSE_OPTIONS], image="pause.fill"),
            "resume": button("继续", app.resume, image="play.fill", primary=True),
            "stop": button("停止", app.stop, image="stop.fill"),
        }
        self.status = card(row([
            self.icon, column([self.title, self.detail], spacing=3), spacer(), *self.buttons.values(),
        ], spacing=10), insets=(16, 16, 16, 16))

        self.fleets = {fleet: FleetCard(fleet) for fleet in FLEETS}
        cards = [item.view for item in self.fleets.values()]
        pairs = [row(cards[i:i + 2], spacing=12, equal=True) for i in range(0, len(cards), 2)]
        for left, right in zip(cards[::2], cards[1::2]):  # 说明折成两行时，旁边那张一起变高
            left.heightAnchor().constraintEqualToAnchor_(right.heightAnchor()).setActive_(True)

        self.today = StatGrid([("收取次数", "大成功率"), ("油", "弹", "钢", "铝")])
        self.chart = WSBarChart.alloc().init()
        self.chart.setTranslatesAutoresizingMaskIntoConstraints_(False)
        earnings = row([
            section("今天", card(self.today.view)), section("最近 7 天资源合计", card(self.chart)),
        ], spacing=12, equal=True, align=kit.NSLayoutAttributeTop)
        self.chart.heightAnchor().constraintEqualToAnchor_(self.today.view.heightAnchor()).setActive_(True)
        self.view = scroll_page([self.banner, self.status, section("远征舰队", column(pairs, spacing=12)), earnings])

    def show_state(self, view: StateView, actions: dict[str, bool]):
        """actions 为当前要显示的按钮，值表示能否点。"""
        if view.symbol != self.symbol:
            self.symbol = view.symbol
            self.icon.setImage_(symbol(view.symbol, size=28))
        self.icon.setContentTintColor_(TONE_COLORS[view.tone])
        set_text(self.title, view.title)
        set_text(self.detail, view.detail)
        tone = view.tone if view.tone in ("warn", "error") else None
        if tone != self.status.tone:
            self.status.tone = tone
            self.status.setNeedsDisplay_(True)
        for name, control in self.buttons.items():
            control.setHidden_(name not in actions)
            control.setEnabled_(actions.get(name, False))

    def show_missing_permissions(self, missing: list[str]):
        self.banner.setHidden_(not missing)
        set_text(self.missing, f"{'、'.join(missing)}未授权，授权后才能识别画面和点击")

    def show_earnings(self, day: dict, bars):
        self.today.show(earning_texts(day), tips=earning_details(day))
        self.chart.show(bars)


# ----- 远征设置 -----
class FleetRow:
    def __init__(self, fleet: int, changed):
        self.fleet, self.changed = fleet, changed
        self.enabled = switch(self._edited, f"启用第{fleet}舰队")
        self.chapter = popup(CHAPTERS, self._chapter_changed, f"第{fleet}舰队章节", width=92)
        self.name = combo_box([], self._edited, f"第{fleet}舰队任务名", width=184, placeholder="任务名")
        self.alert = icon("exclamationmark.triangle.fill", size=11, color=TONE_COLORS["warn"])
        self.hint = label(size=11)
        title = fix(label(f"第{fleet}舰队"), width=52)
        self.view = row([self.enabled, title, self.chapter, self.name, row([self.alert, self.hint], spacing=4), spacer()],
                        spacing=10, insets=(9, 14, 9, 14))

    def load(self, values: dict):
        set_on(self.enabled, values["enabled"])
        if self.chapter.indexOfItemWithTitle_(values["chapter"]) < 0:
            self.chapter.addItemWithTitle_(values["chapter"])
        self.chapter.selectItemWithTitle_(values["chapter"])
        self._list_missions()
        self.name.setStringValue_(values["name"])
        self._refresh()

    def fields(self) -> dict:
        return {"fleet": self.fleet, "enabled": is_on(self.enabled), "chapter": self.chapter.titleOfSelectedItem(),
                "name": self.name.stringValue()}

    def _list_missions(self):
        """下拉框里列出当前章节的任务。"""
        self.name.removeAllItems()
        self.name.addItemsWithObjectValues_(known_missions(self.chapter.titleOfSelectedItem()))

    def _refresh(self):
        values = self.fields()
        for control in (self.chapter, self.name):
            control.setEnabled_(values["enabled"])
        text, attention = mission_hint(values["chapter"], values["name"]) if values["enabled"] else ("未启用", False)
        set_text(self.hint, text)
        self.hint.setTextColor_(PRIMARY if attention else SECONDARY)
        self.alert.setHidden_(not attention)

    def _chapter_changed(self):
        self._list_missions()
        missions = known_missions(self.chapter.titleOfSelectedItem())
        if missions and self.name.stringValue() not in missions:
            self.name.setStringValue_("")  # 换了章节，原来的任务不在这一章
        self._edited()

    def _edited(self):
        self._refresh()
        self.changed()


class WindowRow:
    def __init__(self, start: str, end: str, changed, remove):
        self.changed = changed
        self.start = combo_box(TIME_OPTIONS, self._edited, "开始时间", width=84, placeholder="08:00")
        self.end = combo_box(TIME_OPTIONS, self._edited, "结束时间", width=84, placeholder="23:30")
        self.start.setStringValue_(start)
        self.end.setStringValue_(end)
        self.note = label(size=11, color=SECONDARY)
        self.remove = button("", lambda: remove(self), image="minus", tip="删除这个时段")
        self.view = row([self.start, label("到", firm=True), self.end, self.note, spacer(), self.remove], spacing=8)
        self._describe()

    def discard(self):
        self.view.removeFromSuperview()
        release(self.start, self.end, self.remove)

    def times(self) -> tuple[str, str]:
        return self.start.stringValue(), self.end.stringValue()

    def _describe(self):
        try:
            set_text(self.note, describe_window(auto_window_spec(*self.times())))
        except ValueError:
            set_text(self.note, "时间写成 08:00 这样")

    def _edited(self):
        self._describe()
        self.changed()


class ExpeditionPage:
    def __init__(self, app):
        self.changed = app.settings_changed
        self.rows = [FleetRow(fleet, self.changed) for fleet in FLEETS]

        self.mode = Segmented((("always", "全天"), ("windows", "按时段")), self._mode_changed, "运行时间")
        self.windows: list[WindowRow] = []
        self.window_list = column([], spacing=8)
        window_box = column([self.window_list, row([button("添加时段", self._add_window, image="plus"), spacer()])],
                            spacing=10, insets=(11, 14, 11, 14))
        self.window_area = column([hairline(), window_box], spacing=0)
        schedule = card(column([
            setting("每天什么时候收取", "全天，或者只在指定的时段里操作游戏", self.mode.view), self.window_area,
        ], spacing=0), insets=(2, 0, 2, 0))

        self.delay_min = text_field(self.changed, "最短延迟分钟数", width=52)
        self.delay_max = text_field(self.changed, "最长延迟分钟数", width=52)
        self.background = switch(self._background_changed, "在后台收远征")
        self.idle = text_field(self.changed, "停手秒数", width=52)
        self.idle_note = note_label()
        self.dry_run = switch(app.toggle_dry_run, "演练模式")
        pace = setting_card([
            setting("回港后延迟收取", "每次在这个范围里随机等一会儿，不卡着点收",
                    self.delay_min, label("～", firm=True), self.delay_max, label("分钟", firm=True)),
            setting("在后台收远征", "不占鼠标，也不把游戏切到最前面，可以照常用电脑。只是别把游戏最小化或放到别的桌面", self.background),
            setting("等你停手再操作", self.idle_note, self.idle, label("秒", firm=True)),
            setting("演练模式", "只识别画面，不点击。从下一轮起生效，不用保存；重新打开软件后自动关闭", self.dry_run),
        ])
        self.view = scroll_page([
            section("远征舰队", setting_card([item.view for item in self.rows])),
            section("运行时间", schedule), section("收取节奏", pace),
        ])

    def load(self, form: dict):
        for item, values in zip(self.rows, form["rows"]):
            item.load(values)
        self.mode.select(form["mode"])
        self.delay_min.setStringValue_(f"{form['delay_min']:g}")
        self.delay_max.setStringValue_(f"{form['delay_max']:g}")
        self.idle.setStringValue_(f"{form['idle_seconds']:g}")
        set_on(self.background, form["background_clicks"])
        for item in self.windows:
            item.discard()
        self.windows = []
        for start, end in window_pairs(form):
            self._insert_window(start, end)
        self._refresh()

    def fields(self) -> dict:
        return {
            "rows": [item.fields() for item in self.rows],
            "mode": self.mode.key,
            "windows": [item.times() for item in self.windows],
            "delay_min": self.delay_min.stringValue(),
            "delay_max": self.delay_max.stringValue(),
            "idle_seconds": self.idle.stringValue(),
            "background_clicks": is_on(self.background),
        }

    def _insert_window(self, start: str, end: str):
        item = WindowRow(start, end, self.changed, self._remove_window)
        self.windows.append(item)
        self.window_list.addArrangedSubview_(item.view)
        fill_width(item.view, self.window_list)

    def _refresh(self):
        set_text(self.idle_note, "你在操作游戏时先让开，离开游戏或停手这么久之后再点" if is_on(self.background) else
                 "鼠标键盘空闲这么久之后才会点击游戏")
        self.window_area.setHidden_(self.mode.key != "windows")
        for item in self.windows:
            item.remove.setEnabled_(len(self.windows) > 1)

    def _mode_changed(self):
        self._refresh()
        self.changed()

    _background_changed = _mode_changed

    def _add_window(self):
        self._insert_window("08:00", "12:00")
        self._mode_changed()

    def _remove_window(self, item: WindowRow):
        self.windows.remove(item)
        item.discard()
        self._mode_changed()


# ----- 值守与通知 -----
_SWITCHES = (
    ("auto_start_on_launch", "打开软件后自动开始值守", "权限不全时不会开始"),
    ("auto_relaunch_game", "游戏退出后自动重新打开", "两次之间至少隔 5 分钟"),
    ("minimize_to_menubar", "关闭窗口后留在菜单栏", "继续值守；按 ⌘Q 或从菜单栏退出才会停下"),
    ("menubar_countdown", "菜单栏显示回港倒计时", "显示最早回港的舰队还要多久"),
)
_PERMISSIONS = (
    ("屏幕录制", "读取游戏画面"), ("辅助功能", "控制鼠标，激活游戏窗口"), ("模拟输入", "在游戏里点击，跟随「辅助功能」一起授权"),
)


class AutomationPage:
    def __init__(self, app):
        changed = app.settings_changed
        self.switches = {key: switch(changed, title) for key, title, _ in _SWITCHES}
        rows = [setting(title, note, self.switches[key]) for key, title, note in _SWITCHES]
        self.login_item = switch(app.toggle_login_item, "登录后自动打开")
        rows.insert(1, setting("登录 Mac 后自动打开", "立即生效，不用保存", self.login_item))

        self.macos_notify = switch(changed, "macOS 通知")
        self.webhook = text_field(changed, "Bark 或 Webhook 地址", placeholder="https://api.day.app/你的Key", width=290)
        self.test = button("发送测试通知", app.test_notify)
        notify = setting_card([
            setting("macOS 通知", "受阻、有舰队派不出去、连续失败或安全停止时提醒", self.macos_notify),
            setting("推送到手机", "Bark 或 Webhook 地址，留空就不推送", self.webhook),
        ])

        self.pills = {name: WSPill.alloc().init() for name, _ in _PERMISSIONS}
        access = setting_card([
            setting(name, note, self.pills[name], button("打开设置", lambda name=name: app.open_permission(name)))
            for name, note in _PERMISSIONS
        ])

        self.retention = text_field(changed, "日志保留小时数", width=52)
        self.view = scroll_page([
            section("值守", setting_card(rows)),
            section("通知", notify, self.test),
            section("系统权限", access, button("一键申请", app.request_permissions)),
            section("日志", setting_card([
                setting("日志和截图保留", "更早的会自动清理；每日收益统计不受影响", self.retention, label("小时", firm=True)),
            ])),
        ])

    def load(self, form: dict):
        for key, control in self.switches.items():
            set_on(control, form[key])
        set_on(self.macos_notify, form["macos_notify"])
        self.webhook.setStringValue_(form["webhook_url"])
        self.retention.setStringValue_(f"{form['retention_hours']:g}")

    def fields(self) -> dict:
        return {
            **{key: is_on(control) for key, control in self.switches.items()},
            "macos_notify": is_on(self.macos_notify),
            "webhook_url": self.webhook.stringValue(),
            "retention_hours": self.retention.stringValue(),
        }

    def show_permissions(self, status: dict[str, bool | None]):
        for name, pill in self.pills.items():
            text, tone = {True: ("已授权", "ok"), False: ("未授权", "warn")}.get(status.get(name), ("无法确认", "warn"))
            pill.show(text, tone)


# ----- 日志 -----
class LogPage:
    """最近的日志，可以筛选和搜索；停在底部时自动跟随新内容。"""

    def __init__(self, app):
        self.entries: deque[LogEntry] = deque()
        self.lengths: deque[int] = deque()  # 每条在文本框里占的长度，被筛掉的为 0
        self.font = kit.NSFont.monospacedSystemFontOfSize_weight_(12, kit.NSFontWeightRegular)
        self.char_width = NSAttributedString.alloc().initWithString_attributes_(
            "0", {kit.NSFontAttributeName: self.font}).size().width
        self.filter = Segmented(LOG_FILTERS, self.refresh, "日志筛选")
        self.search = kit.NSSearchField.alloc().init()
        self.search.setPlaceholderString_("搜索日志")
        self.search.setSendsSearchStringImmediately_(True)
        fix(on(self.search, self.refresh), width=200)
        bar = row([self.filter.view, self.search, spacer(),
                   button("截图", app.open_shots, image="photo.on.rectangle", tip="在访达中打开截图文件夹"),
                   button("日志文件", app.open_log_file, image="doc.text", tip="打开完整的日志文件")])

        self.scroll = kit.NSTextView.scrollableTextView()
        self.scroll.setDrawsBackground_(False)
        self.text = self.scroll.documentView()
        self.text.layoutManager()  # 访问它会改用 TextKit 1：全文高度是准确值，才能判断是否停在底部
        self.text.setEditable_(False)
        self.text.setAutoresizingMask_(kit.NSViewWidthSizable)  # 高度只由内容决定，窗口突然变矮时才不会跳走
        self.text.setDrawsBackground_(False)
        self.text.setTextContainerInset_(NSMakeSize(8, 8))
        self.text.setAccessibilityLabel_("运行日志")
        self.empty = label("没有符合条件的日志", color=SECONDARY)
        box = card(self.scroll, insets=(4, 4, 4, 4))
        box.addSubview_(self.empty)
        self.empty.setTranslatesAutoresizingMaskIntoConstraints_(False)
        kit.NSLayoutConstraint.activateConstraints_([
            self.empty.centerXAnchor().constraintEqualToAnchor_(box.centerXAnchor()),
            self.empty.centerYAnchor().constraintEqualToAnchor_(box.centerYAnchor()),
        ])
        self.view = kit.NSView.alloc().init()
        pin(column([bar, box], spacing=12), self.view, top=6, leading=24, bottom=20, trailing=24)

        self.following, self.seen_size = True, None
        clip = self.scroll.contentView()
        self.observers = [
            observe(clip, (kit.NSViewBoundsDidChangeNotification, kit.NSViewFrameDidChangeNotification), self._moved),
            observe(self.text, (kit.NSViewFrameDidChangeNotification,), self._moved),
        ]

    def _moved(self):
        """可见范围或全文高度变了。大小没变就是用户自己在滚动，记下他是不是停在底部；大小变了就保持原样，该跟随的滚到底。"""
        size = self.scroll.contentView().bounds().size.height, self.text.frame().size.height
        if size == self.seen_size:
            self.following = self._at_end()
        else:
            self.seen_size = size
            if self.following:
                self.scroll_to_end()

    def append(self, entry: LogEntry):
        storage = self.text.textStorage()
        follow = self.following
        self.entries.append(entry)
        line = self._render(entry)
        self.lengths.append(line.length())
        storage.appendAttributedString_(line)
        # 正在往上翻看时尽量不删旧内容，免得看着的那几行移动
        if len(self.entries) >= MAX_LOG_LINES + (TRIM_LOG_LINES if follow else MAX_LOG_LINES):
            extra = len(self.entries) - MAX_LOG_LINES
            storage.deleteCharactersInRange_(NSMakeRange(0, sum(self.lengths.popleft() for _ in range(extra))))
            for _ in range(extra):
                self.entries.popleft()
        if follow:
            self.scroll_to_end()
        self.empty.setHidden_(storage.length() > 0)

    def refresh(self):
        """按当前筛选条件重新列出。"""
        storage = self.text.textStorage()
        while len(self.entries) > MAX_LOG_LINES:
            self.entries.popleft()
        lines = [self._render(entry) for entry in self.entries]
        storage.beginEditing()
        storage.deleteCharactersInRange_(NSMakeRange(0, storage.length()))
        for line in lines:
            storage.appendAttributedString_(line)
        storage.endEditing()
        self.lengths = deque(line.length() for line in lines)
        self.empty.setHidden_(storage.length() > 0)
        self.scroll_to_end()

    def scroll_to_end(self):
        self.following = True
        self.text.scrollRangeToVisible_(NSMakeRange(self.text.textStorage().length(), 0))

    def _at_end(self) -> bool:
        visible = self.scroll.contentView().documentVisibleRect()
        return NSMaxY(visible) >= self.text.frame().size.height - 30

    def _render(self, entry: LogEntry):
        if not entry.matches(self.filter.key, self.search.stringValue().strip()):
            return NSAttributedString.alloc().init()
        clock = entry.clock(date.today())
        style = kit.NSMutableParagraphStyle.alloc().init()
        style.setHeadIndent_(self.char_width * (len(clock) + 2))  # 折行后与正文对齐，不压在时间下面
        style.setParagraphSpacing_(3)
        # NSAttributedString 的长度就是 NSTextStorage 用的 UTF-16 单位
        return NSAttributedString.alloc().initWithString_attributes_(f"{clock}  {entry.message}\n", {
            kit.NSFontAttributeName: self.font,
            kit.NSForegroundColorAttributeName:
                PRIMARY if not entry.alert else WARN_TEXT if entry.level == "WARNING" else ERROR_TEXT,
            kit.NSParagraphStyleAttributeName: style,
        })


# ----- 未保存提示 -----
class SaveBar:
    """窗口底部的提示条：有未保存的更改、保存失败的原因、保存成功。"""

    def __init__(self, app):
        self.icon = icon("pencil.circle.fill", size=16)
        self.text = label(weight=MEDIUM, lines=2)
        self.revert = button("还原", app.revert)
        self.save = button("保存", app.save, primary=True)
        content = row([self.icon, self.text, spacer(), self.revert, self.save], insets=(10, 24, 10, 20))
        self.view = column([hairline(), content], spacing=0)
        self.view.setHidden_(True)

    def show(self, text: str, tone: str, *, actions: bool):
        name = {"error": "exclamationmark.octagon.fill", "ok": "checkmark.circle.fill"}.get(tone, "pencil.circle.fill")
        self.icon.setImage_(symbol(name, size=16))
        self.icon.setContentTintColor_(TONE_COLORS[tone])
        set_text(self.text, text)
        for control in (self.revert, self.save):
            control.setHidden_(not actions)
        self.view.setHidden_(False)

    def hide(self):
        self.view.setHidden_(True)
