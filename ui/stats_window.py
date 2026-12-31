"""听写统计窗口：概览指标 + 最近听写列表 + 单次听写详情。

数据全部来自本地 logs/perf.jsonl（经 controller 的 get_perf_* 方法），
不上网、不上传。外观和交互与主窗口共用一套语言（`ui.theme` 取色、
`ui.chrome.ChromeKit` 画控件），所以这里不再自己写颜色和 hover/pressed 逻辑。

表格用 cell-based NSTableView，详情区展示选中听写的分段耗时、音频归档关联
和日志片段。
"""

from __future__ import annotations

import objc
import AppKit
from Foundation import NSObject, NSIndexSet

from core.stats import describe_perf_record, format_summary_values
from ui import theme
from ui.chrome import CardStack, ChromeKit


WINDOW_WIDTH = 760
WINDOW_HEIGHT = 640
CONTENT_X = 32
CONTENT_WIDTH = WINDOW_WIDTH - CONTENT_X * 2
HEADER_RULE = WINDOW_HEIGHT - 96
PAGE_TOP = WINDOW_HEIGHT - 112
PAGE_BOTTOM = 24

# 概览区：指标名 + format_summary_values 的键。三列两行，指标名在上、值在下。
_SUMMARY_ROWS: tuple[tuple[str, str], ...] = (
    ("听写次数", "total"),
    ("成功率", "success"),
    ("处理耗时 p50 / p95", "processing"),
    ("首字延迟 p50 / p95", "first_char"),
    ("RTF p50 / p95", "rtf"),
    ("失败原因", "failures"),
)

# 表格列：(identifier, 表头, 宽度)。表头自绘，不用 NSTableView 默认表头。
_TABLE_COLUMNS: tuple[tuple[str, str, int], ...] = (
    ("time", "时间", 120),
    ("duration", "时长", 70),
    ("processing", "处理", 70),
    ("rtf", "RTF", 60),
    ("first_char", "首字", 80),
    ("status", "状态", 296),
)

_EMPTY_DETAIL = "暂无听写记录。按住右 Command 说话，松开后这里会显示每次听写的分段耗时和日志片段。"


class StatsWindowController(NSObject, ChromeKit):
    def initWithApp_(self, app):
        self = objc.super(StatsWindowController, self).init()
        if self is None:
            return None
        ChromeKit.__init__(self)
        self.app = app
        self.window = None
        self.table = None
        self.detail_view = None
        self.audio_button = None
        self.refresh_button = None
        self._records: list[dict] = []
        self._summary_labels: dict[str, object] = {}
        self._selected_recording_id: str | None = None
        return self

    # -- ObjC 回调转发（PyObjC 只为 ObjC 子类自己定义的方法生成 selector）--
    def mouseEntered_(self, sender):
        self._chrome_entered(sender)

    def mouseExited_(self, sender):
        self._chrome_exited(sender)

    @objc.python_method
    def show(self):
        if self.window is None:
            self._build_window()
        self.refresh()
        self._install_mouse_feedback()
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
            self._set_text(label, values.get(key, "—"))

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
            AppKit.NSMakeRect(0, 0, WINDOW_WIDTH, WINDOW_HEIGHT),
            AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable,
            AppKit.NSBackingStoreBuffered,
            False,
        )
        theme.style_window(self.window, "听写统计")
        self.window.center()
        content = self.window.contentView()

        self._label("听写统计", CONTENT_X, WINDOW_HEIGHT - 58, 420, 30, 21,
                    weight=AppKit.NSFontWeightSemibold, parent=content,
                    tracking=theme.TRACKING_DISPLAY)
        self._label("数据来自本机 logs/perf.jsonl，不上网、不上传。",
                    CONTENT_X, WINDOW_HEIGHT - 82, 480, 18, 12, True, parent=content)
        self._add_separator(content, HEADER_RULE, x=CONTENT_X, width=CONTENT_WIDTH)
        self.refresh_button = self._chip(
            content, "刷新", "refreshButton:", WINDOW_WIDTH - CONTENT_X - 92,
            WINDOW_HEIGHT - 66, 92, 32, "arrow.clockwise", style="primary")

        stack = CardStack(CONTENT_WIDTH, PAGE_TOP - 16)
        self._build_summary_card(content, stack)
        self._build_table_card(content, stack)
        self._build_detail_card(content, stack)

    @objc.python_method
    def _build_summary_card(self, content, stack):
        x, y, width, height = stack.card(146)
        self._card(content, (x + CONTENT_X, y, width, height), "概览")
        columns = 3
        cell_width = (width - 36 - (columns - 1) * 12) / columns
        for index, (title, key) in enumerate(_SUMMARY_ROWS):
            column, row = index % columns, index // columns
            cell_x = x + CONTENT_X + 18 + column * (cell_width + 12)
            cell_y = y + height - 74 - row * 46
            self._label(title, cell_x, cell_y + 22, cell_width, 14, 10, True,
                        parent=content, tracking=theme.TRACKING_KICKER)
            value = self._label("—", cell_x, cell_y, cell_width, 20, 15, False,
                                parent=content, weight=AppKit.NSFontWeightSemibold)
            value.setUsesSingleLineMode_(True)
            value.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
            self._summary_labels[key] = value

    @objc.python_method
    def _build_table_card(self, content, stack):
        x, y, width, height = stack.card(232)
        origin_x = x + CONTENT_X
        self._card(content, (origin_x, y, width, height), "最近听写（新→旧）")
        # 表头自绘：默认 NSTableHeaderCell 在玻璃卡片上压不住，字号也对不上。
        cursor = origin_x + 18
        for identifier, title, column_width in _TABLE_COLUMNS:
            self._label(title, cursor, y + height - 50, column_width - 8, 14, 10, True,
                        parent=content, tracking=theme.TRACKING_KICKER)
            cursor += column_width
        self._add_separator(content, y + height - 56, x=origin_x + 18,
                            width=width - 36)

        scroll = AppKit.NSScrollView.alloc().initWithFrame_(
            AppKit.NSMakeRect(origin_x + 18, y + 16, width - 36, height - 84))
        scroll.setHasVerticalScroller_(True)
        scroll.setDrawsBackground_(False)
        scroll.setBorderType_(AppKit.NSNoBorder)
        self.table = AppKit.NSTableView.alloc().initWithFrame_(
            AppKit.NSMakeRect(0, 0, width - 36, height - 84))
        for identifier, title, column_width in _TABLE_COLUMNS:
            column = AppKit.NSTableColumn.alloc().initWithIdentifier_(identifier)
            column.headerCell().setTitle_(title)
            column.setWidth_(column_width)
            self.table.addTableColumn_(column)
        self.table.setDataSource_(self)
        self.table.setDelegate_(self)
        self.table.setHeaderView_(None)
        self.table.setRowHeight_(24)
        self.table.setGridStyleMask_(AppKit.NSTableViewSolidHorizontalGridLineMask)
        self.table.setBackgroundColor_(AppKit.NSColor.clearColor())
        scroll.setDocumentView_(self.table)
        content.addSubview_(scroll)

    @objc.python_method
    def _build_detail_card(self, content, stack):
        x, y, width, height = stack.card(150)
        origin_x = x + CONTENT_X
        self._card(content, (origin_x, y, width, height), "单次听写详情")
        scroll = AppKit.NSScrollView.alloc().initWithFrame_(
            AppKit.NSMakeRect(origin_x + 18, y + 52, width - 36, height - 84))
        scroll.setHasVerticalScroller_(True)
        scroll.setDrawsBackground_(False)
        scroll.setBorderType_(AppKit.NSNoBorder)
        self.detail_view = AppKit.NSTextView.alloc().initWithFrame_(
            AppKit.NSMakeRect(0, 0, width - 36, height - 84))
        self.detail_view.setEditable_(False)
        self.detail_view.setSelectable_(True)
        self.detail_view.setDrawsBackground_(False)
        self.detail_view.setBackgroundColor_(AppKit.NSColor.clearColor())
        self.detail_view.setFont_(AppKit.NSFont.systemFontOfSize_(12))
        self.detail_view.setString_(_EMPTY_DETAIL)
        scroll.setDocumentView_(self.detail_view)
        content.addSubview_(scroll)

        self.audio_button = self._chip(
            content, "打开对应音频", "openAudioButton:", origin_x + width - 18 - 148,
            y + 14, 148, 32, "waveform")
        self.audio_button.setEnabled_(False)