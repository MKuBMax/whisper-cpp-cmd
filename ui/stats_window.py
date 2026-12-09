"""听写统计窗口：概览指标 + 最近听写列表 + 单次听写详情。

数据全部来自本地 logs/perf.jsonl（经 controller 的 get_perf_* 方法），
不上网、不上传。表格用 cell-based NSTableView，详情区展示选中听写的
分段耗时、音频归档关联和日志片段。
"""

from __future__ import annotations

import objc
import AppKit
from Foundation import NSObject, NSIndexSet

from core.stats import describe_perf_record, format_summary_values


# 概览区行：(标题, format_summary_values 的键)
_SUMMARY_ROWS: tuple[tuple[str, str], ...] = (
    ("听写次数", "total"),
    ("成功率", "success"),
    ("处理耗时 p50 / p95", "processing"),
    ("首字延迟 p50 / p95", "first_char"),
    ("RTF p50 / p95", "rtf"),
    ("失败原因", "failures"),
)

# 表格列：(identifier, 表头, 宽度)
_TABLE_COLUMNS: tuple[tuple[str, str, int], ...] = (
    ("time", "时间", 120),
    ("duration", "时长", 70),
    ("processing", "处理", 70),
    ("rtf", "RTF", 60),
    ("first_char", "首字", 80),
    ("status", "状态", 296),
)

_EMPTY_DETAIL = "暂无听写记录。按住右 Command 说话，松开后这里会显示每次听写的分段耗时和日志片段。"


class StatsWindowController(NSObject):
    def initWithApp_(self, app):
        self = objc.super(StatsWindowController, self).init()
        if self is None:
            return None
        self.app = app
        self.window = None
        self.table = None
        self.detail_view = None
        self.audio_button = None
        self._records: list[dict] = []
        self._summary_labels: dict[str, object] = {}
        self._selected_recording_id: str | None = None
        return self

    @objc.python_method
    def show(self):
        if self.window is None:
            self._build_window()
        self.refresh()
        self.window.makeKeyAndOrderFront_(None)
        AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)

    @objc.python_method
    def refresh(self):
        self._records = list(self.app.get_perf_records(limit=100))
        self._update_summary(self.app.get_perf_summary())
        if self.table is None:
            return
        self.table.reloadData()
        rows = len(self._records)
        selected = self.table.selectedRow() if rows else -1
        if rows and (selected < 0 or selected >= rows):
            selected = 0
            self.table.selectRowIndexes_byExtendingSelection_(
                NSIndexSet.indexSetWithIndex_(0), False
            )
        self._update_detail(selected)

    # ------------------------------------------------------------------
    # NSTableView dataSource / delegate（cell-based）
    # ------------------------------------------------------------------

    def numberOfRowsInTableView_(self, table):
        return len(self._records)

    def tableView_objectValueForTableColumn_row_(self, table, column, row):
        if row < 0 or row >= len(self._records):
            return ""
        cells = describe_perf_record(self._records[row])
        return cells.get(str(column.identifier()), "")

    def tableViewSelectionDidChange_(self, notification):
        table = notification.object()
        self._update_detail(table.selectedRow())

    # ------------------------------------------------------------------
    # 按钮动作
    # ------------------------------------------------------------------

    def refreshButton_(self, sender):
        self.refresh()

    def openAudioButton_(self, sender):
        if self._selected_recording_id:
            self.app.show_audio_recording(self._selected_recording_id)

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    @objc.python_method
    def _update_summary(self, summary):
        values = format_summary_values(summary)
        for key, label in self._summary_labels.items():
            label.setStringValue_(values.get(key, "—"))

    @objc.python_method
    def _update_detail(self, row):
        if row is None or row < 0 or row >= len(self._records):
            self._selected_recording_id = None
            if self.detail_view is not None:
                self.detail_view.setString_(_EMPTY_DETAIL)
            if self.audio_button is not None:
                self.audio_button.setEnabled_(False)
            return
        record = self._records[row]
        try:
            detail = self.app.get_perf_detail(record) or {}
        except Exception:
            detail = {}
        if self.detail_view is not None:
            self.detail_view.setString_(detail.get("text") or _EMPTY_DETAIL)
        self._selected_recording_id = (
            detail.get("recording_id") if detail.get("has_audio") else None
        )
        if self.audio_button is not None:
            self.audio_button.setEnabled_(self._selected_recording_id is not None)

    @objc.python_method
    def _build_window(self):
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, 760, 640),
            AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        self.window.setTitle_("听写统计")
        self.window.setReleasedWhenClosed_(False)
        self.window.center()
        content = self.window.contentView()

        # 概览指标：标题（次要色）+ 值 两列
        y = 600
        for title, key in _SUMMARY_ROWS:
            title_label = AppKit.NSTextField.labelWithString_(title)
            title_label.setFont_(AppKit.NSFont.systemFontOfSize_(13))
            title_label.setTextColor_(AppKit.NSColor.secondaryLabelColor())
            title_label.setFrame_(AppKit.NSMakeRect(32, y, 170, 20))
            content.addSubview_(title_label)
            value_label = AppKit.NSTextField.labelWithString_("—")
            value_label.setFont_(AppKit.NSFont.systemFontOfSize_(13))
            value_label.setFrame_(AppKit.NSMakeRect(210, y, 518, 20))
            content.addSubview_(value_label)
            self._summary_labels[key] = value_label
            y -= 26

        self._section_label(content, "最近听写（新→旧）", 444)
        table_scroll = AppKit.NSScrollView.alloc().initWithFrame_(
            AppKit.NSMakeRect(32, 224, 696, 212)
        )
        table_scroll.setHasVerticalScroller_(True)
        self.table = AppKit.NSTableView.alloc().initWithFrame_(
            AppKit.NSMakeRect(0, 0, 696, 212)
        )
        for identifier, title, width in _TABLE_COLUMNS:
            column = AppKit.NSTableColumn.alloc().initWithIdentifier_(identifier)
            column.headerCell().setTitle_(title)
            column.setWidth_(width)
            self.table.addTableColumn_(column)
        self.table.setDataSource_(self)
        self.table.setDelegate_(self)
        table_scroll.setDocumentView_(self.table)
        content.addSubview_(table_scroll)

        self._section_label(content, "单次听写详情", 200)
        detail_scroll = AppKit.NSScrollView.alloc().initWithFrame_(
            AppKit.NSMakeRect(32, 56, 696, 140)
        )
        detail_scroll.setHasVerticalScroller_(True)
        self.detail_view = AppKit.NSTextView.alloc().initWithFrame_(
            AppKit.NSMakeRect(0, 0, 696, 140)
        )
        self.detail_view.setEditable_(False)
        self.detail_view.setSelectable_(True)
        self.detail_view.setFont_(AppKit.NSFont.systemFontOfSize_(12))
        self.detail_view.setString_(_EMPTY_DETAIL)
        detail_scroll.setDocumentView_(self.detail_view)
        content.addSubview_(detail_scroll)

        self.audio_button = AppKit.NSButton.buttonWithTitle_target_action_(
            "打开对应音频", self, "openAudioButton:"
        )
        self.audio_button.setFrame_(AppKit.NSMakeRect(452, 12, 150, 32))
        self.audio_button.setEnabled_(False)
        content.addSubview_(self.audio_button)

        refresh_button = AppKit.NSButton.buttonWithTitle_target_action_(
            "刷新", self, "refreshButton:"
        )
        refresh_button.setFrame_(AppKit.NSMakeRect(610, 12, 118, 32))
        content.addSubview_(refresh_button)

    @objc.python_method
    def _section_label(self, content, text, y):
        label = AppKit.NSTextField.labelWithString_(text)
        label.setFont_(AppKit.NSFont.systemFontOfSize_(12))
        label.setTextColor_(AppKit.NSColor.secondaryLabelColor())
        label.setFrame_(AppKit.NSMakeRect(32, y, 400, 18))
        content.addSubview_(label)
        return label
