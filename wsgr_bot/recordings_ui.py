"""「操作录制」页，以及录制时浮在游戏旁边的小窗。"""
from __future__ import annotations

import AppKit as kit
from Foundation import NSMakeRect, NSMaxX, NSMaxY, NSMidX, NSMidY, NSMinX, NSMinY, NSPointInRect

from .dashboard_model import StateView
from .recording import MAX_TIMES, Recording, parse_times
from .ui_kit import (
    SECONDARY, SEMIBOLD, TONE_COLORS, after, button, card, column, fill_width, fix, hairline, icon, is_on, label, on,
    on_enter, pin,
    release, row, scroll_page, section, set_on, set_text, setting, setting_card, spacer, switch, symbol, text_field,
)

IDLE = StateView("录制新的操作", "点「开始录制」会切到游戏，照平时那样点一遍（按住拖动也行），再点一次按钮结束", "idle", "record.circle")
PANEL_SIZE = (430.0, 58.0)
PANEL_GAP = 8.0
SAVED_SECONDS = 2.5  # 「已保存」显示这么久


class Hint:
    """输入框旁边的一句话：存好了，或者填得不对。instead：显示它的时候，先让开位置的那段文字。"""

    def __init__(self, instead=None):
        self.instead, self._turn = instead, 0
        self.icon, self.text = icon("checkmark.circle.fill", size=12), label(size=11, color=SECONDARY)
        self.view = row([self.icon, self.text], spacing=4)
        self.hide()

    def show(self, text: str, tone: str = "ok"):
        self._turn += 1
        self.icon.setImage_(symbol("checkmark.circle.fill" if tone == "ok" else "exclamationmark.triangle.fill", size=12))
        self.icon.setContentTintColor_(TONE_COLORS[tone])
        set_text(self.text, text)
        self._swap(True)
        if tone == "ok":
            turn = self._turn
            after(SAVED_SECONDS, lambda: turn == self._turn and self.hide())

    def hide(self):
        self._turn += 1
        self._swap(False)

    def _swap(self, shown: bool):
        self.view.setHidden_(not shown)
        if self.instead is not None:
            self.instead.setHidden_(shown)


class RecordingRow:
    def __init__(self, app, recording: Recording):
        self.app, self.recording = app, recording
        self.name = on_enter(text_field(self._renamed, "操作名称", placeholder="给这个操作起个名字", width=170), self._name_entered)
        self.name.setStringValue_(recording.name)
        self.times = on_enter(text_field(self._times_changed, "执行次数", width=44), self._times_entered)
        self.times.setStringValue_(str(recording.times))
        self.play = button("执行", lambda: app.play_recording(recording, self.times.stringValue()), image="play.fill")
        self.remove = button("", lambda: app.delete_recording(recording), image="trash", tip="删除这个操作")
        about = label(recording.describe(), size=11, color=SECONDARY)
        self.name_hint, self.times_hint = Hint(about), Hint()
        self.view = row([
            self.name, self.name_hint.view, about, spacer(), self.times_hint.view,
            self.times, label("次", firm=True), self.play, self.remove,
        ], spacing=10, insets=(9, 14, 9, 14))

    def discard(self):
        self.view.removeFromSuperview()
        release(self.name, self.times, self.play, self.remove)

    def _renamed(self):
        self.name_hint.hide()
        self.recording.name = self.name.stringValue().strip()
        self.app.save_recordings()

    def _times_changed(self) -> bool:
        self.times_hint.hide()
        try:
            self.recording.times = parse_times(self.times.stringValue())
        except ValueError:
            return False  # 还没填完；按回车或者点「执行」时再提示
        return self.app.save_recordings()

    def _name_entered(self):
        """按了回车：离开输入框，说一声存好了。"""
        self.name.window().makeFirstResponder_(None)
        self.name.setStringValue_(self.recording.name)
        if self.app.save_recordings():
            self.name_hint.show("已保存")

    def _times_entered(self):
        try:
            times = parse_times(self.times.stringValue())
        except ValueError:
            self.times.selectText_(None)  # 留在输入框里，接着打就是重填
            self.times_hint.show(f"填 1～{MAX_TIMES} 的整数", "warn")
            return
        self.times.window().makeFirstResponder_(None)
        self.times.setStringValue_(str(times))
        if self._times_changed():
            self.times_hint.show("已保存")


class RecordingsPage:
    def __init__(self, app):
        self.app = app
        self.icon = fix(icon(IDLE.symbol, size=28), width=38)
        self.title = label(size=17, weight=SEMIBOLD)
        self.detail = label(size=12, color=SECONDARY, lines=3)
        self.buttons = {
            "record": button("开始录制", app.start_recording, image="record.circle", primary=True),
            "finish": button("结束录制", app.finish_recording, image="stop.fill", primary=True),
            "stop": button("停止", app.stop_task, image="stop.fill"),
        }
        self.status = card(row([
            self.icon, column([self.title, self.detail], spacing=3), spacer(), *self.buttons.values(),
        ], spacing=10), insets=(16, 16, 16, 16))

        self.realistic = switch(self._realistic_changed, "真实模拟点击")
        self.rows: list[RecordingRow] = []
        self.list = column([], spacing=0)
        self.empty = label("还没有录好的操作", color=SECONDARY)
        self.view = scroll_page([
            self.status,
            section("执行方式", setting_card([
                setting("在后台执行", "不占鼠标，游戏被别的窗口盖着也行，可以照常用电脑。只是别把游戏最小化或放到别的桌面，也别在游戏里点"),
                setting("出征时看画面点", "没打完就等，到战斗结果就点继续；有舰船大破，或者画面拿不准，就停下来提醒你。录制里没有的夜战会选「放弃」"),
                setting("远征回港先去收", "值守开着时，做完当前这一次就先收取、续派，再自动接着执行剩下的次数"),
                setting("真实模拟点击", "每次点击的位置随机偏几个像素；间隔随机加长一点，不会缩短，免得点早了", self.realistic),
            ])),
            section("录好的操作", card(column([self.list, row([self.empty], insets=(11, 14, 11, 14))], spacing=0),
                                  insets=(2, 0, 2, 0))),
        ])

    def load(self):
        """按存下的内容重新列出。"""
        set_on(self.realistic, self.app.recordings.realistic)
        for item in self.rows:
            item.discard()
        for view in list(self.list.arrangedSubviews()):
            view.removeFromSuperview()
        self.rows = [RecordingRow(self.app, recording) for recording in self.app.recordings.items]
        for index, item in enumerate(self.rows):
            for view in ([hairline()] if index else []) + [item.view]:
                self.list.addArrangedSubview_(view)
                fill_width(view, self.list)
        self.empty.superview().setHidden_(bool(self.rows))

    def show(self, view: StateView, action: str, *, enabled: bool = True):
        """action 是当前显示的按钮；只有显示「开始录制」时才能执行和删除。"""
        self.icon.setImage_(symbol(view.symbol, size=28))
        self.icon.setContentTintColor_(TONE_COLORS[view.tone])
        set_text(self.title, view.title)
        set_text(self.detail, view.detail)
        self.status.tone = view.tone if view.tone in ("warn", "error") else None
        self.status.setNeedsDisplay_(True)
        for name, control in self.buttons.items():
            control.setHidden_(name != action)
            control.setEnabled_(enabled)
        for item in self.rows:
            for control in (item.play, item.remove):
                control.setEnabled_(action == "record")

    def _realistic_changed(self):
        self.app.recordings.realistic = is_on(self.realistic)
        self.app.save_recordings()


# ----- 小浮窗 -----
def panel_origin(window, screen, size=PANEL_SIZE):
    """小窗放在游戏窗口外面：上、下、右、左，哪边放得下就放哪边；都放不下时返回 None。坐标都是左下角为原点。"""
    width, height = size
    middle_x = min(max(NSMidX(window) - width / 2, NSMinX(screen)), NSMaxX(screen) - width)
    middle_y = min(max(NSMidY(window) - height / 2, NSMinY(screen)), NSMaxY(screen) - height)
    for x, y in (
        (middle_x, NSMaxY(window) + PANEL_GAP), (middle_x, NSMinY(window) - PANEL_GAP - height),
        (NSMaxX(window) + PANEL_GAP, middle_y), (NSMinX(window) - PANEL_GAP - width, middle_y),
    ):
        if NSMinX(screen) <= x <= NSMaxX(screen) - width and NSMinY(screen) <= y <= NSMaxY(screen) - height:
            return x, y
    return None


class WSPanelButton(kit.NSButton):
    """软件不在最前面时，第一下点击也算数。"""

    def acceptsFirstMouse_(self, event):
        return True


class TaskPanel:
    """浮在所有窗口上面，点它不会让游戏退到后面。"""

    def __init__(self, press):
        style = kit.NSWindowStyleMaskBorderless | kit.NSWindowStyleMaskNonactivatingPanel
        self.window = kit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, *PANEL_SIZE), style, kit.NSBackingStoreBuffered, False)
        self.window.setReleasedWhenClosed_(False)
        self.window.setLevel_(kit.NSFloatingWindowLevel)
        self.window.setHidesOnDeactivate_(False)
        self.window.setMovableByWindowBackground_(True)
        self.window.setOpaque_(False)
        self.window.setBackgroundColor_(kit.NSColor.clearColor())
        self.window.setTitle_("远征助手")
        self.dot = icon("record.circle.fill", size=18)
        self.title, self.detail = label(weight=SEMIBOLD), label(size=11, color=SECONDARY, lines=2)
        self.button = on(WSPanelButton.buttonWithTitle_target_action_("停止", None, None), press)
        self.button.setContentCompressionResistancePriority_forOrientation_(
            kit.NSLayoutPriorityRequired, kit.NSLayoutConstraintOrientationHorizontal)
        back = kit.NSVisualEffectView.alloc().init()
        back.setMaterial_(kit.NSVisualEffectMaterialPopover)
        back.setState_(kit.NSVisualEffectStateActive)
        back.setWantsLayer_(True)
        back.layer().setCornerRadius_(12)
        back.layer().setMasksToBounds_(True)
        pin(row([self.dot, column([self.title, self.detail], spacing=1), spacer(), self.button],
                spacing=10, insets=(0, 14, 0, 12)), back)
        self.window.setContentView_(back)

    def show(self, view: StateView, action: str):
        self.dot.setImage_(symbol(view.symbol, size=18))
        self.dot.setContentTintColor_(TONE_COLORS[view.tone])
        set_text(self.title, view.title)
        set_text(self.detail, view.detail)
        self.button.setTitle_(action)

    def place(self, game):
        """放到游戏窗口旁边并显示，已经显示着就不动。没有空位时放在屏幕右上角。"""
        if self.window.isVisible():
            return
        height = kit.NSScreen.screens()[0].frame().size.height
        window = NSMakeRect(game.x, height - game.y - game.height, game.width, game.height)
        center = (NSMidX(window), NSMidY(window))
        screen = next((item for item in kit.NSScreen.screens() if NSPointInRect(center, item.frame())),
                      kit.NSScreen.mainScreen()).visibleFrame()
        origin = panel_origin(window, screen)
        if origin is None:
            origin = NSMaxX(screen) - PANEL_SIZE[0] - PANEL_GAP, NSMaxY(screen) - PANEL_SIZE[1] - PANEL_GAP
        self.window.setFrameOrigin_(origin)
        self.window.orderFrontRegardless()

    def hide(self):
        self.window.orderOut_(None)
