from collections.abc import Callable
from datetime import datetime

from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from proxy_manager.provider.proxy_cheap import supplier
from proxy_manager.storage.models import Operation, SyncRun
from proxy_manager.ui.pages.overview import OUTCOME_LABELS

ACTION_LABELS = {
    "sync": "同步 Proxyseller", "export": "导出 ISP 代理",
    "cheap_sync": "同步 Proxy-Cheap", "cheap_purchase": "购买 Proxy-Cheap ISP 代理",
    "key_save": "保存 API Key", "key_delete": "移除 API Key",
    "custom_expiry": "修改自定义代理到期日",
    "custom_add": "添加自定义代理",
    "annotation_edit": "编辑地区或标签",
    "isp_purchase": "购买 Proxyseller ISP 代理",
}


def _time(value: datetime) -> str:
    return value.isoformat(sep=" ", timespec="seconds")


def _table(headers) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setAlternatingRowColors(True)
    table.horizontalHeader().setStretchLastSection(True)
    table.verticalHeader().hide()
    return table


def _fill(table: QTableWidget, records) -> None:
    table.setRowCount(len(records))
    for row, values in enumerate(records):
        for column, value in enumerate(values):
            item = QTableWidgetItem(str(value))
            if column == 2 and value in ("成功", "失败"):
                item.setForeground(QColor("#007440" if value == "成功" else "#b22b36"))
                item.setBackground(QColor("#dcf8e9" if value == "成功" else "#ffe8e8"))
            table.setItem(row, column, item)
    table.resizeColumnsToContents()
    for column in range(table.columnCount() - 1):
        table.setColumnWidth(column, table.columnWidth(column) + 24)


class HistoryPage(QWidget):
    def __init__(self):
        super().__init__()
        self.sync_table = _table(("开始（UTC）", "结束（UTC）", "结果", "代理数", "失败原因", "供应商"))
        self.operation_table = _table(("时间（UTC）", "操作", "结果"))
        tabs = QTabWidget()
        tabs.addTab(self.sync_table, "同步历史")
        tabs.addTab(self.operation_table, "操作日志")
        layout = QVBoxLayout(self)
        layout.addWidget(tabs)

    def refresh(
        self, runs: list[SyncRun], operations: list[Operation], error_label: Callable,
    ) -> None:
        _fill(self.sync_table, [
            (
                _time(run.started_at), _time(run.finished_at),
                OUTCOME_LABELS.get(run.outcome, "—"), run.count if run.count is not None else "—",
                error_label(run.reason) if run.reason else "—", supplier(run.profile_id),
            ) for run in runs
        ])
        _fill(self.operation_table, [
            (
                _time(row.happened_at), ACTION_LABELS.get(row.action, "本地操作"),
                OUTCOME_LABELS.get(row.outcome, "待核对" if row.outcome == "unknown" else "—"),
            ) for row in operations
        ])
