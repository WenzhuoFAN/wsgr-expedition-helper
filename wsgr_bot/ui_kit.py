"""界面基础件：控件回调、自动布局辅助、卡片、进度条、柱状图和日历格（AppKit）。"""
from __future__ import annotations

import logging

import AppKit as kit
import objc
from Foundation import (
    NSAttributedString, NSMakeRect, NSMakeSize, NSNotificationCenter, NSObject, NSRunLoop, NSRunLoopCommonModes,
    NSString, NSTimer,
)

log = logging.getLogger("wsgr_gui")

ON, OFF = kit.NSControlStateValueOn, kit.NSControlStateValueOff
HORIZONTAL = kit.NSLayoutConstraintOrientationHorizontal
REGULAR, MEDIUM, SEMIBOLD = kit.NSFontWeightRegular, kit.NSFontWeightMedium, kit.NSFontWeightSemibold


# ----- 颜色 -----
def _hex(value: str):
    red, green, blue = (int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return kit.NSColor.colorWithSRGBRed_green_blue_alpha_(red, green, blue, 1.0)


def _dynamic(light: str, dark: str):
    pair = (_hex(light), _hex(dark))
    names = [kit.NSAppearanceNameAqua, kit.NSAppearanceNameDarkAqua]

    def provide(appearance):
        return pair[appearance.bestMatchFromAppearancesWithNames_(names) == kit.NSAppearanceNameDarkAqua]

    return kit.NSColor.colorWithName_dynamicProvider_(None, provide)


ACCENT = _dynamic("#257de0", "#338ced")
PRIMARY, SECONDARY = kit.NSColor.labelColor(), kit.NSColor.secondaryLabelColor()
# 警告和出错的文字：比图标用的橙、红更深（浅色模式）或更亮（深色模式），小字也看得清
WARN_TEXT, ERROR_TEXT = _dynamic("#9a4a00", "#ffb454"), _dynamic("#b3261e", "#ff8a80")
TONE_COLORS = {
    "active": ACCENT,
    "ok": kit.NSColor.systemGreenColor(),
    "idle": kit.NSColor.systemGrayColor(),
    "warn": kit.NSColor.systemOrangeColor(),
    "error": kit.NSColor.systemRedColor(),
}


def _fill_rounded(rect, radius, color):
    color.setFill()
    kit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, radius, radius).fill()


def _draw_text(text, rect, *, size, color, weight=REGULAR, align=kit.NSTextAlignmentCenter):
    style = kit.NSMutableParagraphStyle.alloc().init()
    style.setAlignment_(align)
    style.setLineBreakMode_(kit.NSLineBreakByClipping)
    NSAttributedString.alloc().initWithString_attributes_(text, {
        kit.NSFontAttributeName: kit.NSFont.systemFontOfSize_weight_(size, weight),
        kit.NSForegroundColorAttributeName: color,
        kit.NSParagraphStyleAttributeName: style,
    }).drawInRect_(rect)


# ----- 回调 -----
class WSAction(NSObject):
    """让控件、菜单项和计时器直接调用 Python 函数；回调出错只记日志，不影响界面。"""

    @objc.python_method
    def bind(self, callback, enabled=None):
        self.callback, self.enabled, self.entered = callback, enabled, None
        return self

    def invoke_(self, sender):
        try:
            self.callback()
        except Exception:
            log.exception("界面操作出错")

    def controlTextDidChange_(self, notification):
        self.invoke_(None)

    def control_textView_doCommandBySelector_(self, control, editor, command):
        """在输入框里按了回车。拼音还没选好字时按的回车，系统不会送到这里。"""
        if self.entered is None or command != "insertNewline:":
            return False
        try:
            self.entered()
        except Exception:
            log.exception("界面操作出错")
        return True

    def comboBoxSelectionDidChange_(self, notification):
        box = notification.object()
        if box.indexOfSelectedItem() >= 0:
            box.setStringValue_(box.objectValueOfSelectedItem())  # 此时输入框里还是旧内容
            self.invoke_(None)

    def validateMenuItem_(self, item):
        return self.enabled is None or bool(self.enabled())


_ACTION_KEY = "wsgr.action"


def on(control, callback, enabled=None):
    """设置控件或菜单项的动作。控件不持有 target，因此把它挂在控件上。"""
    action = WSAction.alloc().init().bind(callback, enabled)
    objc.setAssociatedObject(control, _ACTION_KEY, action, objc.OBJC_ASSOCIATION_RETAIN)
    control.setTarget_(action)
    control.setAction_("invoke:")
    return control


def on_edit(field, callback):
    """输入框内容每次变化、下拉框选中某项时回调。"""
    on(field, callback)
    field.setDelegate_(field.target())
    return field


def on_enter(field, callback):
    """在 on_edit 过的输入框里按回车时回调。"""
    field.target().entered = callback
    return field


def release(*controls):
    """控件不再使用时解除回调。不解除的话，控件、回调和它们所在的那一行互相引用，永远不会释放。"""
    for control in controls:
        control.setTarget_(None)
        if isinstance(control, kit.NSTextField):
            control.setDelegate_(None)
        objc.setAssociatedObject(control, _ACTION_KEY, None, objc.OBJC_ASSOCIATION_RETAIN)


def observe(sender, names, callback):
    """sender（None 表示任何对象）发出这些通知时回调。返回值要由调用方保存，释放后就不再回调。"""
    action = WSAction.alloc().init().bind(callback)
    for name in names:
        NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(action, "invoke:", name, sender)
    return action


def editing_field(window):
    """窗口里正在输入的文本框，没有就是 None。"""
    editor = window.firstResponder()
    field = editor.delegate() if isinstance(editor, kit.NSTextView) and editor.isFieldEditor() else None
    return field if isinstance(field, kit.NSTextField) else None


def after(seconds: float, callback, *, repeats: bool = False):
    """计时器；菜单展开或滚动时也照常触发。"""
    action = WSAction.alloc().init().bind(callback)
    timer = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(seconds, action, "invoke:", None, repeats)
    NSRunLoop.mainRunLoop().addTimer_forMode_(timer, NSRunLoopCommonModes)
    return timer


# ----- 布局 -----
def pin(view, parent, *, top=0, leading=0, bottom=0, trailing=0, guide=None):
    """把 view 加进 parent 并按边距贴边；某一边传 None 表示不约束。"""
    view.setTranslatesAutoresizingMaskIntoConstraints_(False)
    parent.addSubview_(view)
    edges = guide or parent
    constraints = []
    if top is not None:
        constraints.append(view.topAnchor().constraintEqualToAnchor_constant_(edges.topAnchor(), top))
    if leading is not None:
        constraints.append(view.leadingAnchor().constraintEqualToAnchor_constant_(edges.leadingAnchor(), leading))
    if bottom is not None:
        constraints.append(edges.bottomAnchor().constraintEqualToAnchor_constant_(view.bottomAnchor(), bottom))
    if trailing is not None:
        constraints.append(edges.trailingAnchor().constraintEqualToAnchor_constant_(view.trailingAnchor(), trailing))
    kit.NSLayoutConstraint.activateConstraints_(constraints)
    return view


def fix(view, *, width=None, height=None, min_width=None):
    view.setTranslatesAutoresizingMaskIntoConstraints_(False)
    if width is not None:
        view.widthAnchor().constraintEqualToConstant_(width).setActive_(True)
    if min_width is not None:
        view.widthAnchor().constraintGreaterThanOrEqualToConstant_(min_width).setActive_(True)
    if height is not None:
        view.heightAnchor().constraintEqualToConstant_(height).setActive_(True)
    return view


def _stack(views, orientation, alignment, spacing, insets):
    stack = kit.NSStackView.stackViewWithViews_(views)
    stack.setOrientation_(orientation)
    stack.setAlignment_(alignment)
    stack.setDistribution_(kit.NSStackViewDistributionFill)
    stack.setSpacing_(spacing)
    stack.setEdgeInsets_(insets)
    return stack


def row(views, *, spacing=8, insets=(0, 0, 0, 0), align=kit.NSLayoutAttributeCenterY, equal=False):
    stack = _stack(views, kit.NSUserInterfaceLayoutOrientationHorizontal, align, spacing, insets)
    if equal:  # 系统自带的「等分」遇到长文字会让步，变得一宽一窄
        for view in views[1:]:
            view.widthAnchor().constraintEqualToAnchor_(views[0].widthAnchor()).setActive_(True)
    return stack


def column(views, *, spacing=8, insets=(0, 0, 0, 0), stretch=True):
    """竖向排列；stretch 时每一项都撑满宽度。"""
    stack = _stack(views, kit.NSUserInterfaceLayoutOrientationVertical, kit.NSLayoutAttributeLeading, spacing, insets)
    if stretch:
        for view in views:
            fill_width(view, stack, insets)
    return stack


def fill_width(view, stack, insets=(0, 0, 0, 0)):
    view.widthAnchor().constraintEqualToAnchor_constant_(stack.widthAnchor(), -insets[1] - insets[3]).setActive_(True)


def spacer():
    view = kit.NSView.alloc().init()
    view.setContentHuggingPriority_forOrientation_(1, HORIZONTAL)
    view.setContentCompressionResistancePriority_forOrientation_(1, HORIZONTAL)
    return view


class WSFlippedView(kit.NSView):
    def isFlipped(self):
        return True


def scroll_page(views, *, spacing=22):
    """可滚动的页面：内容不够高时从顶部排起。"""
    content = column(views, spacing=spacing, insets=(6, 24, 24, 24))
    document = WSFlippedView.alloc().init()
    pin(content, document)
    scroll = kit.NSScrollView.alloc().init()
    scroll.setDrawsBackground_(False)
    scroll.setHasVerticalScroller_(True)
    scroll.setAutohidesScrollers_(True)
    scroll.setDocumentView_(document)
    document.setTranslatesAutoresizingMaskIntoConstraints_(False)
    clip = scroll.contentView()
    kit.NSLayoutConstraint.activateConstraints_([
        document.topAnchor().constraintEqualToAnchor_(clip.topAnchor()),
        document.leadingAnchor().constraintEqualToAnchor_(clip.leadingAnchor()),
        document.trailingAnchor().constraintEqualToAnchor_(clip.trailingAnchor()),
    ])
    return scroll


# ----- 文字、图标、按钮 -----
def label(text="", *, size=13, weight=REGULAR, color=PRIMARY, digits=False, lines=1, firm=False):
    """digits：数字等宽，倒计时跳动时不左右晃。lines：最多折几行。firm：空间不够时也不截断。"""
    make = kit.NSTextField.wrappingLabelWithString_ if lines > 1 else kit.NSTextField.labelWithString_
    field = make(text)
    font = (kit.NSFont.monospacedDigitSystemFontOfSize_weight_ if digits else kit.NSFont.systemFontOfSize_weight_)
    field.setFont_(font(size, weight))
    field.setTextColor_(color)
    if lines > 1:
        field.setSelectable_(False)
        field.setMaximumNumberOfLines_(lines)
        field.cell().setTruncatesLastVisibleLine_(True)
    else:
        field.setLineBreakMode_(kit.NSLineBreakByTruncatingTail)
    # 490：先挤掉空白再截断文字，但不会为了放下长文字把窗口撑大（窗口大小的优先级是 500）
    field.setContentCompressionResistancePriority_forOrientation_(
        kit.NSLayoutPriorityRequired if firm else 490, HORIZONTAL)
    return field


def set_text(field, text: str):
    if field.stringValue() != text:
        value = NSString.stringWithString_(text)  # 同一个 Python 字符串交给系统两次，每次都会留下一份不释放
        field.setStringValue_(value)
        field.setToolTip_(value or None)


def symbol(name: str, *, size=13, weight=REGULAR):
    image = kit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, None)
    return image.imageWithSymbolConfiguration_(
        kit.NSImageSymbolConfiguration.configurationWithPointSize_weight_(size, weight))


def icon(name: str, *, size=13, color=SECONDARY, weight=REGULAR):
    view = kit.NSImageView.imageViewWithImage_(symbol(name, size=size, weight=weight))
    view.setContentTintColor_(color)
    return view


def button(title: str, callback, *, image: str | None = None, primary=False, tip=None):
    # 系统给图标和文字留的间隙太小，补一个空格
    control = kit.NSButton.buttonWithTitle_target_action_(f" {title}" if image and title else title, None, None)
    if image is not None:
        control.setImage_(symbol(image, size=12, weight=MEDIUM))
        control.setImagePosition_(kit.NSImageLeading if title else kit.NSImageOnly)
    if primary:
        control.setBezelColor_(ACCENT)
    if tip:
        control.setToolTip_(tip)
        if not title:
            control.setAccessibilityLabel_(tip)
    control.setContentCompressionResistancePriority_forOrientation_(kit.NSLayoutPriorityRequired, HORIZONTAL)
    return on(control, callback)


def switch(callback, name: str):
    control = kit.NSSwitch.alloc().init()
    control.setControlSize_(kit.NSControlSizeSmall)
    control.setAccessibilityLabel_(name)
    return on(control, callback)


def is_on(control) -> bool:
    return control.state() == ON


def set_on(control, value: bool):
    control.setState_(ON if value else OFF)


class Segmented:
    """分段选择；options 为 (键, 标题) 列表。"""

    def __init__(self, options, callback, name: str):
        self._keys = [key for key, _ in options]
        self.view = kit.NSSegmentedControl.segmentedControlWithLabels_trackingMode_target_action_(
            [title for _, title in options], kit.NSSegmentSwitchTrackingSelectOne, None, None)
        self.view.setSelectedSegment_(0)
        self.view.setAccessibilityLabel_(name)
        on(self.view, callback)

    @property
    def key(self) -> str:
        return self._keys[self.view.selectedSegment()]

    def select(self, key: str):
        self.view.setSelectedSegment_(self._keys.index(key))


def popup(options, callback, name: str, *, width):
    control = kit.NSPopUpButton.alloc().initWithFrame_pullsDown_(NSMakeRect(0, 0, width, 24), False)
    control.addItemsWithTitles_(options)
    control.setAccessibilityLabel_(name)
    return on(fix(control, width=width), callback)


def pull_down(title: str, items, *, image: str):
    """点开后列出若干操作的按钮；items 为 (标题, 回调) 列表。"""
    control = kit.NSPopUpButton.alloc().initWithFrame_pullsDown_(NSMakeRect(0, 0, 80, 24), True)
    control.addItemWithTitle_(f" {title}")
    control.itemAtIndex_(0).setImage_(symbol(image, size=12, weight=MEDIUM))
    for text, callback in items:
        control.menu().addItem_(menu_item(text, callback))
    return control


def text_field(callback, name: str, *, placeholder="", width=None):
    field = kit.NSTextField.textFieldWithString_("")
    field.setPlaceholderString_(placeholder)
    field.setAccessibilityLabel_(name)
    field.cell().setScrollable_(True)
    if width is not None:
        fix(field, width=width)
    return on_edit(field, callback)


def combo_box(options, callback, name: str, *, width, placeholder=""):
    """可以下拉选择，也可以手动输入。"""
    box = kit.NSComboBox.alloc().init()
    box.setCompletes_(False)
    box.setNumberOfVisibleItems_(10)
    box.addItemsWithObjectValues_(options)
    box.setPlaceholderString_(placeholder)
    box.setAccessibilityLabel_(name)
    fix(box, width=width)
    return on_edit(box, callback)


def menu_item(title: str, callback=None, key: str = "", *, enabled=None):
    item = kit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, None, key)
    return item if callback is None else on(item, callback, enabled)


# ----- 卡片与分组 -----
class WSCard(kit.NSView):
    """圆角浅底卡片；设置 tone 后用对应状态色做浅底。"""

    def initWithFrame_(self, frame):
        self = objc.super(WSCard, self).initWithFrame_(frame)
        if self is not None:
            self.tone = None
        return self

    def drawRect_(self, rect):
        base = PRIMARY if self.tone is None else TONE_COLORS[self.tone]
        _fill_rounded(self.bounds(), 12, base.colorWithAlphaComponent_(0.045 if self.tone is None else 0.13))


def card(content, *, insets=(14, 16, 14, 16), tone=None):
    view = WSCard.alloc().init()
    view.tone = tone
    pin(content, view, top=insets[0], leading=insets[1], bottom=insets[2], trailing=insets[3])
    return view


def section(title: str, content, *trailing):
    """带小标题的一组内容；trailing 放在标题右侧。"""
    head = row([label(title, weight=SEMIBOLD), spacer(), *trailing], insets=(0, 2, 0, 2))
    return column([head, content], spacing=8)


def hairline():
    line = kit.NSBox.alloc().init()
    line.setBoxType_(kit.NSBoxSeparator)
    return line


def note_label(text: str = ""):
    """设置项标题下面的小字。"""
    return label(text, size=11, color=SECONDARY)


def setting(title: str, note, *controls):
    """设置项：左边标题和说明，右边控件。说明会变的，给出 note_label()。"""
    texts = [label(title)] + ([note_label(note) if isinstance(note, str) else note] if note else [])
    return row([column(texts, spacing=2), spacer(), *controls], insets=(9, 14, 9, 14))


def setting_card(rows):
    """一组设置项，中间用细线分隔。"""
    views = []
    for index, item in enumerate(rows):
        views.extend([hairline(), item] if index else [item])
    return card(column(views, spacing=0), insets=(2, 0, 2, 0))


def show_alert(title: str, message: str, *, confirm: str | None = None, info=False) -> bool:
    """弹窗提示；给出 confirm 时带「取消」，返回用户是否点了确认。"""
    alert = kit.NSAlert.alloc().init()
    alert.setAlertStyle_(kit.NSAlertStyleInformational if info else kit.NSAlertStyleWarning)
    alert.setMessageText_(title)
    alert.setInformativeText_(message)
    alert.addButtonWithTitle_(confirm or "好").setKeyEquivalent_("\r")
    if confirm is not None:
        alert.addButtonWithTitle_("取消").setKeyEquivalent_("\x1b")
    return alert.runModal() == kit.NSAlertFirstButtonReturn


class WSPill(kit.NSView):
    """带浅底色的状态标签。"""

    def initWithFrame_(self, frame):
        self = objc.super(WSPill, self).initWithFrame_(frame)
        if self is not None:
            self.tone = "idle"
            self.text = label(size=11, weight=MEDIUM, firm=True)
            pin(self.text, self, top=2, leading=8, bottom=2, trailing=8)
            self.setContentHuggingPriority_forOrientation_(kit.NSLayoutPriorityRequired, HORIZONTAL)
        return self

    @objc.python_method
    def show(self, text: str, tone: str):
        set_text(self.text, text)
        if tone != self.tone:
            self.tone = tone
            self.setNeedsDisplay_(True)

    def drawRect_(self, rect):
        bounds = self.bounds()
        _fill_rounded(bounds, bounds.size.height / 2, TONE_COLORS[self.tone].colorWithAlphaComponent_(0.2))


class WSDot(kit.NSView):
    """状态圆点。"""

    def initWithFrame_(self, frame):
        self = objc.super(WSDot, self).initWithFrame_(frame)
        if self is not None:
            self.tone = "idle"
            self.setContentHuggingPriority_forOrientation_(kit.NSLayoutPriorityRequired, HORIZONTAL)
        return self

    def intrinsicContentSize(self):
        return NSMakeSize(8, 8)

    @objc.python_method
    def show(self, tone: str):
        if tone != self.tone:
            self.tone = tone
            self.setNeedsDisplay_(True)

    def drawRect_(self, rect):
        _fill_rounded(self.bounds(), 4, TONE_COLORS[self.tone])


class WSProgressBar(kit.NSView):
    """细进度条；value 为 None 时只画底槽。"""

    def initWithFrame_(self, frame):
        self = objc.super(WSProgressBar, self).initWithFrame_(frame)
        if self is not None:
            self.value, self.tone = None, "active"
            self.setAccessibilityElement_(True)
            self.setAccessibilityRole_(kit.NSAccessibilityProgressIndicatorRole)
        return self

    def intrinsicContentSize(self):
        return NSMakeSize(kit.NSViewNoIntrinsicMetric, 6)

    @objc.python_method
    def show(self, value: float | None, tone: str):
        # 一像素以内的变化看不出来，不必每秒重画
        if tone == self.tone and (value is None) == (self.value is None) and abs((value or 0) - (self.value or 0)) < 1e-3:
            return
        self.value, self.tone = value, tone
        self.setAccessibilityValue_(value)
        self.setNeedsDisplay_(True)

    def drawRect_(self, rect):
        bounds = self.bounds()
        color = TONE_COLORS[self.tone]
        _fill_rounded(bounds, 3, color.colorWithAlphaComponent_(0.18))
        if self.value:
            width = max(bounds.size.height, bounds.size.width * self.value)
            _fill_rounded(NSMakeRect(0, 0, width, bounds.size.height), 3, color)


# ----- 数字与图表 -----
class StatGrid:
    """若干行等宽的「名称 + 大数字」。"""

    def __init__(self, rows):
        self.values = {}
        lines = []
        for titles in rows:
            tiles = []
            for title in titles:
                self.values[title] = label("—", size=19, weight=SEMIBOLD)
                tiles.append(column([label(title, size=11, color=SECONDARY), self.values[title]], spacing=1))
            lines.append(row(tiles, spacing=12, equal=True))
        self.view = column(lines, spacing=12)

    def show(self, values: dict[str, str], tips: dict[str, str]):
        """tips 为鼠标停留时显示的完整数字。"""
        for title, text in values.items():
            set_text(self.values[title], text)
            self.values[title].setToolTip_(tips[title])


class WSBarChart(kit.NSView):
    """单系列柱状图：每天一根，鼠标停留显示明细，只在最高和最后一根上标数字。"""

    BAR_WIDTH, LABEL_HEIGHT, VALUE_HEIGHT = 20, 18, 16

    def initWithFrame_(self, frame):
        self = objc.super(WSBarChart, self).initWithFrame_(frame)
        if self is not None:
            self.bars = []
        return self

    @objc.python_method
    def show(self, bars):
        if bars == self.bars:
            return
        self.bars = bars
        self.setAccessibilityElement_(True)
        self.setAccessibilityRole_(kit.NSAccessibilityImageRole)
        self.setAccessibilityLabel_("；".join(bar.tooltip.replace("\n", "，") for bar in bars))
        self._reset_tooltips()
        self.setNeedsDisplay_(True)

    def setFrameSize_(self, size):
        objc.super(WSBarChart, self).setFrameSize_(size)
        self._reset_tooltips()

    @objc.python_method
    def _reset_tooltips(self):
        self.removeAllToolTips()
        if self.bars:
            self.addToolTipRect_owner_userData_(self.bounds(), self, None)

    @objc.python_method
    def _slot(self) -> float:
        return self.bounds().size.width / len(self.bars)

    def view_stringForToolTip_point_userData_(self, view, tag, point, data):
        return self.bars[min(len(self.bars) - 1, max(0, int(point.x / self._slot())))].tooltip

    def drawRect_(self, rect):
        if not self.bars:
            return
        size = self.bounds().size
        slot, base = self._slot(), self.LABEL_HEIGHT
        top = max(bar.value for bar in self.bars)
        room = size.height - base - self.VALUE_HEIGHT
        kit.NSColor.separatorColor().setFill()
        kit.NSBezierPath.fillRect_(NSMakeRect(0, base - 1, size.width, 1))
        labelled = {len(self.bars) - 1, max(range(len(self.bars)), key=lambda i: self.bars[i].value)}
        for index, bar in enumerate(self.bars):
            x = slot * index
            _draw_text(bar.label, NSMakeRect(x, 0, slot, 14), size=10,
                       color=PRIMARY if index == len(self.bars) - 1 else SECONDARY)
            if not bar.value:
                continue
            width, height = min(self.BAR_WIDTH, slot - 2), max(2.0, room * bar.value / top)
            left = x + (slot - width) / 2
            kit.NSGraphicsContext.saveGraphicsState()
            kit.NSBezierPath.clipRect_(NSMakeRect(left, base, width, height))  # 只有顶端是圆角，底端贴着基线
            _fill_rounded(NSMakeRect(left, base - 4, width, height + 4), 4, ACCENT)
            kit.NSGraphicsContext.restoreGraphicsState()
            if index in labelled:
                _draw_text(f"{bar.value:,}", NSMakeRect(x - 12, base + height + 1, slot + 24, 14), size=10,
                           color=PRIMARY, weight=MEDIUM)


class WSDayCell(kit.NSButton):
    """日历里的一天：底色深浅表示数值大小。"""

    def initWithFrame_(self, frame):
        self = objc.super(WSDayCell, self).initWithFrame_(frame)
        if self is not None:
            self.day, self.caption, self.ratio = "", "", 0.0
            self.in_month, self.today, self.selected = True, False, False
            self.setTitle_("")
            self.setBordered_(False)
        return self

    @objc.python_method
    def show(self, *, day: str, caption: str, ratio: float, in_month: bool, today: bool, selected: bool, tip: str):
        self.day, self.caption, self.ratio = day, caption, ratio
        self.in_month, self.today, self.selected = in_month, today, selected
        tip = NSString.stringWithString_(tip)  # 要用两次，原因同 set_text
        self.setToolTip_(tip)
        self.setAccessibilityLabel_(tip)
        self.setNeedsDisplay_(True)

    def drawRect_(self, rect):
        bounds = self.bounds()
        size, fade = bounds.size, 1.0 if self.in_month else 0.4
        if self.ratio > 0:
            _fill_rounded(bounds, 7, ACCENT.colorWithAlphaComponent_((0.12 + 0.43 * self.ratio) * fade))
        else:
            _fill_rounded(bounds, 7, PRIMARY.colorWithAlphaComponent_(0.035 * fade))
        if self.selected:
            ring = kit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                NSMakeRect(1, 1, size.width - 2, size.height - 2), 6, 6)
            ring.setLineWidth_(2)
            ACCENT.setStroke()
            ring.stroke()
        ink = PRIMARY if self.in_month else kit.NSColor.tertiaryLabelColor()
        _draw_text(self.day, NSMakeRect(7, 5, size.width - 14, 14), size=11, align=kit.NSTextAlignmentLeft,
                   color=ink, weight=SEMIBOLD if self.today else REGULAR)
        if self.today:
            _fill_rounded(NSMakeRect(size.width - 13, 8, 6, 6), 3, ACCENT)
        if self.caption:
            _draw_text(self.caption, NSMakeRect(2, 22, size.width - 4, 17), size=12, color=ink, weight=MEDIUM)

    def drawFocusRingMask(self):
        kit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(self.bounds(), 7, 7).fill()

    def focusRingMaskBounds(self):
        return self.bounds()


# ----- 侧边栏 -----
class WSSidebar(NSObject):
    """页面列表，底部显示当前状态。"""

    @objc.python_method
    def setup(self, pages, on_select):
        """pages 为 (键, 标题, 图标) 列表。"""
        self.pages, self.on_select = pages, on_select
        self.table = kit.NSTableView.alloc().init()
        self.table.addTableColumn_(kit.NSTableColumn.alloc().initWithIdentifier_("page"))
        self.table.setHeaderView_(None)
        self.table.setStyle_(kit.NSTableViewStyleSourceList)
        self.table.setRowHeight_(32)
        self.table.setAllowsEmptySelection_(False)
        self.table.setBackgroundColor_(kit.NSColor.clearColor())
        self.table.setAccessibilityLabel_("页面")
        self.table.setDataSource_(self)
        self.table.setDelegate_(self)
        scroll = kit.NSScrollView.alloc().init()
        scroll.setDrawsBackground_(False)
        scroll.setDocumentView_(self.table)
        self.dot = WSDot.alloc().init()
        self.status = label(size=11, color=SECONDARY)
        footer = row([self.dot, self.status], spacing=7, insets=(8, 18, 14, 12))
        self.view = kit.NSView.alloc().init()
        pin(footer, self.view, top=None)
        pin(scroll, self.view, top=6, bottom=None, guide=self.view.safeAreaLayoutGuide())
        scroll.bottomAnchor().constraintEqualToAnchor_(footer.topAnchor()).setActive_(True)
        return self

    def numberOfRowsInTableView_(self, table):
        return len(self.pages)

    def tableView_viewForTableColumn_row_(self, table, table_column, index):
        _, title, image = self.pages[index]
        cell = kit.NSTableCellView.alloc().init()
        picture = kit.NSImageView.imageViewWithImage_(symbol(image, size=14))
        text = kit.NSTextField.labelWithString_(title)
        fix(picture, width=20)
        pin(row([picture, text], spacing=7), cell, leading=2, trailing=2)
        cell.setImageView_(picture)
        cell.setTextField_(text)
        return cell

    def tableViewSelectionDidChange_(self, notification):
        index = self.table.selectedRow()
        if index >= 0:
            self.on_select(self.pages[index][0])

    @objc.python_method
    def select(self, key: str):
        index = next(i for i, page in enumerate(self.pages) if page[0] == key)
        self.table.selectRowIndexes_byExtendingSelection_(kit.NSIndexSet.indexSetWithIndex_(index), False)

    @objc.python_method
    def show_status(self, text: str, tone: str):
        set_text(self.status, text)
        self.dot.show(tone)
