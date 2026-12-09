"""统计窗口冒烟：结构化概览、表格数据源、选中详情与音频按钮。"""

from core.stats import summarize_perf_records
from ui.stats_window import StatsWindowController


_RECORDS = [
    {
        "ts": "2026-12-09T14:33:21",
        "success": True,
        "no_speech": False,
        "duration_s": 3.2,
        "processing_s": 1.05,
        "rtf": 0.33,
        "first_char_ms": 420,
        "recording_id": "rec-1",
        "trace_id": "aaa11111",
        "failure_reason": None,
        "delivery": "sent",
        "text_len": 12,
        "model": "large-v3",
        "language": "zh",
        "mode": "quick",
        "use_vad": False,
        "stages": {"transcribe": 0.9},
        "error": None,
    },
    {
        "ts": "2026-12-08T09:00:00",
        "success": False,
        "no_speech": False,
        "duration_s": 0.0,
        "processing_s": 0.0,
        "rtf": 0.0,
        "first_char_ms": None,
        "recording_id": None,
        "trace_id": "bbb22222",
        "failure_reason": "too_short",
        "delivery": None,
        "text_len": 0,
        "model": "large-v3",
        "language": "zh",
        "mode": "quick",
        "use_vad": False,
        "stages": {},
        "error": "录音太短 (0.10秒)",
    },
]


class DummyApp:
    """records 按 controller 的返回约定传入：新→旧。"""

    def __init__(self, records=None):
        self.records = list(_RECORDS if records is None else records)
        self.opened: list[str] = []

    def get_perf_records(self, limit: int = 100) -> list[dict]:
        return list(self.records)[:limit]

    def get_perf_summary(self):
        return summarize_perf_records(self.records)

    def get_perf_detail(self, record: dict) -> dict:
        return {
            "text": f"detail {record.get('trace_id')}",
            "recording_id": record.get("recording_id"),
            "has_audio": bool(record.get("recording_id")),
        }

    def show_audio_recording(self, recording_id: str) -> None:
        self.opened.append(recording_id)


def _make_controller(app):
    controller = StatsWindowController.alloc().initWithApp_(app)
    assert controller is not None
    controller._build_window()
    return controller


def test_window_builds_with_table_columns():
    controller = _make_controller(DummyApp())

    assert controller.window is not None
    assert controller.table is not None
    assert controller.table.numberOfColumns() == 6
    assert controller.detail_view is not None
    assert controller.audio_button is not None


def test_refresh_populates_records_and_summary():
    app = DummyApp()
    controller = _make_controller(app)

    controller.refresh()

    assert len(controller._records) == 2
    assert controller.numberOfRowsInTableView_(controller.table) == 2
    assert controller._summary_labels["total"].stringValue() == "2"
    assert controller._summary_labels["failures"].stringValue() == "录音太短 ×1"


def test_table_cells_use_described_values():
    controller = _make_controller(DummyApp())
    controller.refresh()
    table = controller.table
    status_column = table.tableColumnWithIdentifier_("status")
    time_column = table.tableColumnWithIdentifier_("time")

    # 新→旧：第 0 行是成功记录，第 1 行是失败记录
    assert controller.tableView_objectValueForTableColumn_row_(table, status_column, 0) == "成功"
    assert controller.tableView_objectValueForTableColumn_row_(table, status_column, 1) == "失败：录音太短"
    assert controller.tableView_objectValueForTableColumn_row_(table, time_column, 0) == "12-09 14:33:21"


def test_selection_updates_detail_and_audio_button():
    app = DummyApp()
    controller = _make_controller(app)
    controller.refresh()
    table = controller.table

    table.selectRowIndexes_byExtendingSelection_(_index_set(0), False)
    assert controller.detail_view.string() == "detail aaa11111"
    assert controller.audio_button.isEnabled() is True

    controller.openAudioButton_(None)
    assert app.opened == ["rec-1"]

    table.selectRowIndexes_byExtendingSelection_(_index_set(1), False)
    assert controller.detail_view.string() == "detail bbb22222"
    assert controller.audio_button.isEnabled() is False

    controller.openAudioButton_(None)
    assert app.opened == ["rec-1"]  # 无音频时不触发打开


def test_empty_records_show_placeholder():
    controller = _make_controller(DummyApp(records=[]))
    controller.refresh()

    assert controller.numberOfRowsInTableView_(controller.table) == 0
    assert "暂无听写记录" in controller.detail_view.string()
    assert controller.audio_button.isEnabled() is False


def _index_set(index):
    from Foundation import NSIndexSet

    return NSIndexSet.indexSetWithIndex_(index)
