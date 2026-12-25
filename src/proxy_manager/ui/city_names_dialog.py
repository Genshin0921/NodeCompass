from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPushButton, QTableWidget, QTableWidgetItem,
)

from proxy_manager.services.geoip import ip2_location_data, parse_location
from proxy_manager.services.place_names import COLUMNS, LIMIT, entry, export_sheet, identity, import_sheet
from .sheets import GlassDialog


class CityNamesDialog(GlassDialog):
    def __init__(self, geo, parent=None):
        super().__init__(parent, "本地中文地名管理", "ISP代理", 900)
        self.geo = geo
        self.search = QLineEdit(placeholderText="搜索国家、州省、城市或译名")
        self.filter = QComboBox()
        self.filter.addItems(["全部城市", "待翻译", "已自定义"])
        load = QPushButton("导入 Excel")
        export = QPushButton("导出 Excel")
        bar = QHBoxLayout()
        for widget in (self.search, self.filter, load, export):
            bar.addWidget(widget)
        self.body.addLayout(bar)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["国家", "州/省", "城市原名", *COLUMNS[3:]])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(200)
        self.body.addWidget(self.table, 1)
        self.total = QLabel()
        self.body.addWidget(self.total)
        self.body.addWidget(QLabel("双击最后一列修改，清空恢复内置译名。同一国家、州省、城市共用译名。"))
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.footer.addWidget(self.message)
        actions = QHBoxLayout()
        cancel = QPushButton("取消")
        save = QPushButton("保存译名")
        actions.addStretch()
        actions.addWidget(cancel)
        actions.addWidget(save)
        self.footer.addLayout(actions)
        for button in (load, export, cancel, save):
            button.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        save.clicked.connect(self.save)
        load.clicked.connect(self.load_excel)
        export.clicked.connect(self.export_excel)
        self.search.textChanged.connect(self.filter_rows)
        self.filter.currentIndexChanged.connect(self.filter_rows)
        self.populate(geo.names.rows)
        self.finish_design(save)
        self.resize(self.width(), min(620, self.screen().availableGeometry().height() - 60))

    def populate(self, rows):
        self.keys = sorted(rows, key=identity)
        self.table.setRowCount(len(rows))
        self.builtins = {}
        for i, key in enumerate(self.keys):
            code, region, city = key
            data = ip2_location_data(code, "", region, city)
            loc = parse_location(data, "", "")
            default = "" if loc.city == "城市暂无中文名" else loc.city
            self.builtins[key] = default
            values = (f"{loc.country} · {code}" if loc.country and "暂无" not in loc.country else code,
                      loc.province if loc.province and "暂无" not in loc.province else region or "—",
                      city, default or "待翻译", rows[key])
            for j, value in enumerate(values):
                item = QTableWidgetItem(value)
                if j < 4:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if j != 4:
                    item.setToolTip(value)
                if j == 1:
                    item.setToolTip(region)
                self.table.setItem(i, j, item)
        self.filter_rows()

    def filter_rows(self):
        term = self.search.text().strip().casefold()
        mode = self.filter.currentIndex()
        count = 0
        for i, key in enumerate(self.keys):
            values = [self.table.item(i, j).text() for j in range(5)]
            custom = values[-1].strip()
            shown = term in " ".join([*key, *values]).casefold() and (
                mode == 0 or (mode == 1 and not custom and not self.builtins[key]) or (mode == 2 and custom))
            self.table.setRowHidden(i, not shown)
            count += bool(shown)
        self.total.setText(f"显示 {count} / {len(self.keys)} 个城市" if self.keys else
                           "暂无城市。读取代理地区后自动收录，也可先导入 Excel 词表。")

    def draft(self):
        return dict(entry(*key, self.table.item(i, 4).text()) for i, key in enumerate(self.keys))

    def load_excel(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入地名", "", "Excel (*.xlsx)")
        if not path:
            return
        try:
            changes = import_sheet(path)
            rows = self.draft()
            existing = {identity(k): k for k in rows}
            for key, value in changes.items():
                rows[existing.get(identity(key), key)] = value
            if len(rows) > LIMIT:
                raise ValueError("too many cities")
        except Exception:
            self.message.setText("导入失败。请使用导出模板，检查重复城市、公式和中文译名。")
            return
        self.search.clear()
        self.filter.setCurrentIndex(0)
        self.populate(rows)
        self.message.setText(f"已载入 {len(changes)} 条译名，空白项已跳过。核对后点击保存。")

    def export_excel(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出全部地名", "中文地名.xlsx", "Excel (*.xlsx)")
        if not path:
            return
        try:
            rows = self.draft()
            if not path.casefold().endswith(".xlsx"):
                raise ValueError("xlsx required")
            export_sheet(path, [(*k, self.builtins[k], v) for k, v in rows.items()])
        except Exception:
            self.message.setText("导出失败，请检查译名、文件权限和文件占用。")
            return
        self.message.setText("已导出全部城市。编辑最后一列后可重新导入。")

    def save(self):
        try:
            self.geo.save_names(self.draft())
        except (ValueError, OSError):
            self.message.setText("未保存。译名应含中文且不超过 80 字，请检查词表和写入权限。")
            return
        self.accept()
