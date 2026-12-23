"""收益页：月历热力图、月度合计、单日明细和 CSV 导出。"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import AppKit as kit
from Foundation import NSURL

from .calendar_model import WEEKDAY_HEADERS, build_month_grid, format_day_detail, shift_month
from .dashboard_model import METRICS, compact_number, earning_details, earning_texts, metric_value, stats_csv
from .stats import StatsStore
from .ui_kit import (
    SECONDARY, SEMIBOLD, Segmented, StatGrid, WSDayCell, button, card, column, fix, label, on, row, scroll_page,
    set_text, show_alert, spacer,
)


class EarningsPage:
    def __init__(self, store: StatsStore, open_summary_log):
        self.store = store
        self.today = self.selected = date.today()
        self.year, self.month = self.selected.year, self.selected.month

        self.title = label(size=17, weight=SEMIBOLD, firm=True)
        self.next = button("", lambda: self._shift(1), image="chevron.right", tip="下个月")
        self.metric = Segmented(METRICS, self.refresh, "日历显示哪一项")
        head = row([
            button("", lambda: self._shift(-1), image="chevron.left", tip="上个月"), self.title, self.next,
            button("今天", self._show_today), spacer(), self.metric.view,
        ])
        self.totals = StatGrid([("收取次数", "大成功率", "油", "弹", "钢", "铝")])

        weekdays = row([label(f"周{name}", size=11, color=SECONDARY) for name in WEEKDAY_HEADERS], spacing=5, equal=True)
        for item in weekdays.arrangedSubviews():
            item.setAlignment_(kit.NSTextAlignmentCenter)
        self.weeks = []
        for _ in range(6):
            cells = [WSDayCell.alloc().init() for _ in range(7)]
            for cell in cells:
                fix(cell, height=44)
                on(cell, lambda cell=cell: self._select(cell.key))
            self.weeks.append((row(cells, spacing=5, equal=True), cells))
        calendar = column([weekdays, *(week for week, _ in self.weeks)], spacing=5)

        self.day_title = label(weight=SEMIBOLD)
        self.day_counts = label(size=12)
        self.day_resources = label(size=12)
        detail = card(column([self.day_title, self.day_counts, self.day_resources], spacing=4))
        footer = row([
            label("每日统计保留 365 天，不受日志清理影响", size=11, color=SECONDARY), spacer(),
            button("打开汇总日志", open_summary_log), button("导出 CSV…", self._export, image="square.and.arrow.up"),
        ])
        self.view = scroll_page([head, card(self.totals.view), calendar, detail, footer], spacing=14)
        self.refresh()

    def refresh(self):
        today, days, metric = date.today(), self.store.all_days(), self.metric.key
        if today != self.today:  # 过了零点：停在「今天」的跟到新的一天，自己选的日子不动
            if self.selected == self.today and (self.year, self.month) == (self.today.year, self.today.month):
                self.selected, self.year, self.month = today, today.year, today.month
            self.today = today
        set_text(self.title, f"{self.year} 年 {self.month} 月")
        self.next.setEnabled_((self.year, self.month) < (today.year, today.month))
        month = self.store.month_totals(self.year, self.month)
        self.totals.show(earning_texts(month), tips=earning_details(month))

        grid = build_month_grid(self.year, self.month, today=today, selected=self.selected)
        values = {key: metric_value(day, metric) for key, day in days.items()}
        peak = max((values.get(cell.day_key, 0) for week in grid for cell in week), default=0)
        for (view, cells), week in zip(self.weeks, grid):
            view.setHidden_(not any(cell.in_month for cell in week))
            for cell, data in zip(cells, week):
                value = values.get(data.day_key, 0)
                cell.key = data.day_key
                cell.setEnabled_(data.day_key <= today.isoformat())  # 以后的日子没有内容可看
                cell.show(day=str(data.day), caption=compact_number(value) if value else "",
                          ratio=value / peak if value else 0.0, in_month=data.in_month, today=data.is_today,
                          selected=data.is_selected, tip=format_day_detail(data.day_key, days.get(data.day_key, {})))

        lines = format_day_detail(self.selected.isoformat(), self.store.get_day(self.selected)).splitlines()
        for field, text in zip((self.day_title, self.day_counts, self.day_resources), [*lines, ""]):
            set_text(field, text)

    def _shift(self, months: int):
        self.year, self.month = shift_month(self.year, self.month, months)
        self.refresh()

    def _show_today(self):
        self._select(date.today().isoformat())

    def _select(self, day_key: str):
        self.selected = date.fromisoformat(day_key)
        self.year, self.month = self.selected.year, self.selected.month
        self.refresh()

    def _export(self):
        panel = kit.NSSavePanel.savePanel()
        panel.setNameFieldStringValue_(f"远征收益-{date.today():%Y%m%d}.csv")
        if panel.runModal() != kit.NSModalResponseOK:
            return
        target = Path(panel.URL().path())
        try:
            target.write_text(stats_csv(self.store.all_days()), encoding="utf-8-sig", newline="")
        except OSError as exc:
            show_alert("导出失败", str(exc))
            return
        kit.NSWorkspace.sharedWorkspace().activateFileViewerSelectingURLs_([NSURL.fileURLWithPath_(str(target))])
