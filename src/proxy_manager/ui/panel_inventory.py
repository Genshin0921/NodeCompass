from dataclasses import replace
from html import escape
from threading import Event
from time import monotonic, time

import qrcode
from qrcode.exceptions import DataOverflowError
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QKeySequence, QPainter, QPixmap, QShortcut
from .sheets import GlassDialog
from PySide6.QtWidgets import (
    QAbstractItemView, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from proxy_manager.display_labels import natural_key
from proxy_manager.provider.panel_client import PanelError, fetch_all_clients, fetch_subscription_url
from proxy_manager.provider.panel_rename import check_names, rename_client
from proxy_manager.provider.panel_provision import ProvisionError, ProvisionedClient, fetch_inbounds, provision_client
from proxy_manager.services.geoip import SOURCE
from proxy_manager.services.route_cache import RouteCache
from proxy_manager.services.panel_geo import ROUTE_FAILURES, Result, inspect_panel, record_ids
from proxy_manager.services.panel_proxy_links import LIVE_ROUTE_NOTE, is_relay_client, unique_proxy_links
from .panel_add_client import AddPanelClientDialog
from .vps_views import local_stamp, plain
from .workers import Worker
from .cards import BYTES_PER_DISPLAY_GB


CLIENT_INTERVAL_MS = 5000
GEO_RETRY_INTERVAL = 60
GEO_STATES = {
    "conflict": "面板与运行路由不一致",
    "pending": "正在核对…",
    "route_timeout": "路由接口超时", "route_failed": "路由查询失败", "budget": "本轮核对超时",
    "default_direct": "默认直连", "direct": "直连", "blocked": "阻断",
    "ambiguous": "出口不确定", "domain": "域名待确认", "nonpublic": "非公网地址",
    "ssh_unavailable": "暂不可用 · SSH 未配置或指纹未确认", "changed": "配置变化，等待重新核对",
}
PANEL_HEADERS = ("客户端", "国家", "州/省", "城市", "分组", "在线", "数据", "当前速度")
NAME_COLUMN, COUNTRY_COLUMN, PROVINCE_COLUMN, CITY_COLUMN, GROUP_COLUMN, ONLINE_COLUMN, DATA_COLUMN, SPEED_COLUMN = range(
    len(PANEL_HEADERS))
SORTABLE_COLUMNS = {NAME_COLUMN, GROUP_COLUMN, ONLINE_COLUMN, DATA_COLUMN}
ONLINE_TEXT = QColor("#00632d")
ONLINE_BACKGROUND = QColor("#ddf5e5")
ERRORS = {
    "auth": "面板拒绝认证，请核对 API Token。",
    "path": "面板没有提供此接口，请核对面板版本。",
    "redirect": "面板返回重定向，请核对 HTTPS 面板地址。",
    "rate": "面板请求受限，请稍后刷新。",
    "timeout": "读取超时，请稍后刷新。",
    "network": "无法连接面板，请检查网络和 HTTPS 证书。",
    "subscription": "面板未启用订阅，或未提供有效订阅地址。",
    "pagination": "面板列表在分页读取期间发生变化，请重新刷新。",
}


PROVISION_ERRORS = {
    "client_input": "请核对客户端名称、流控和流量重置日。名称仅支持字母、数字和 ._@+- 。",
    "proxy_input": "请核对代理地址、所选协议的端口和认证信息。用户名和密码需同时填写或同时留空。",
    "proxy_credentials": "无法解密已保存的代理密码，可重新同步或手动输入。",
    "conflict": "客户端名称、出站标签或路由已存在，未提交。",
    "panel_version": "联动创建目前仅适配 3X-UI v3.7.0，未提交。",
    "inbound_changed": "入站或其流控能力已变化，请重新打开窗口并选择入站。",
    "template": "无法安全识别现有 Xray 配置，未提交。",
    "backup": "无法保存加密配置备份，未提交。",
    "config_changed": "面板配置在准备时已变化，未提交。",
    "route_rolled_back": "未能保存或验证新路由，配置已恢复或核实未变化。",
    "client_rolled_back": "面板拒绝创建客户端，新增出站和路由已撤回。",
    "review_required": "写入结果未完全确认。请先到面板核对客户端、出站和路由，再决定是否重试。",
}


PROVISION_STAGES = {
    "status": "检查面板版本", "inbound": "复核入站", "roster": "读取客户端名单", "template": "核对 Xray 配置",
    "backup": "备份 Xray 配置", "save": "保存出站与路由", "route": "验证运行中的路由",
    "create": "提交新增客户端", "receipt": "读取客户端创建结果",
}
PROVISION_DETAILS = {
    "timeout": "面板响应超时。", "network": "无法建立 HTTPS 连接。", "auth": "面板拒绝了请求，请核对令牌权限。",
    "response": "面板返回了无法识别的响应。",
    "response_json": "配置接口返回的内容不是有效 JSON，可能来自反向代理。",
    "response_encoding": "配置接口返回的压缩数据不完整或格式不受支持。",
    "template_rejected": "面板拒绝读取 Xray 配置，请核对面板令牌的配置权限。",
    "template_envelope": "面板响应缺少 Xray 配置对象。",
    "template_json": "面板返回的 Xray 模板缺失或不是有效的 JSON 对象。",
    "template_test_url": "面板返回的出站测试地址格式不受支持。",
    "panel_response": "面板拒绝了这次读取或路由查询。",
    "routing": "Xray 没有选择预期的出站，请检查路由优先级。", "config_save": "面板拒绝了配置保存。",
    "config_changed": "配置读回结果与预期不同。", "client_unverified": "客户端资料或路由关联尚未完整读回。",
    "client_rejected": "面板拒绝了新增请求。", "conflict": "已存在同名客户端。",
    "http": "面板返回了 HTTP 错误。", "path": "未找到对应的面板接口。",
    "rate": "面板限制了请求频率。", "redirect": "面板返回重定向，请核对面板地址。",
}


def provision_message(result):
    if not isinstance(result, ProvisionError):
        return PROVISION_ERRORS.get(result, ERRORS.get(result, "创建结果未确认。请在面板核对后再重试。"))
    reason = str(result)
    detail = PROVISION_DETAILS.get(result.detail, "")
    summary = PROVISION_ERRORS.get(reason)
    if summary is None:
        summary = PROVISION_DETAILS.get(reason, "面板响应无法确认。") + "尚未提交创建。"
    return f"{PROVISION_STAGES[result.stage]}阶段。{detail}{summary}"


def _bytes(value):
    if value is None:
        return "—"
    for unit, size in (("TiB", 2**40), ("GB", BYTES_PER_DISPLAY_GB), ("MB", 2**20), ("KB", 2**10)):
        if value >= size:
            return f"{value / size:,.2f} {unit}"
    return f"{value:,} B"


def _client_speed(totals, previous, elapsed):
    if previous is None or not 1 <= elapsed <= 15:
        return "—"
    up, down = totals
    old_up, old_down = previous
    if None in (up, down, old_up, old_down) or up < old_up or down < old_down:
        return "—"
    multiplier = 8 / (elapsed * 1_000_000)
    return f"↑ {(up - old_up) * multiplier:.2f} / ↓ {(down - old_down) * multiplier:.2f} Mbps"


def attach_confirmed_ids(data, ids):
    """Join only the exact roster by its API email; never infer from the visible label."""
    if (len(ids) != len(data.rows) or ids.keys() != {row.name for row in data.rows}
            or any(row.record_id is not None and row.record_id != ids[row.name] for row in data.rows)):
        return None
    return replace(data, rows=tuple(replace(row, record_id=ids[row.name]) for row in data.rows))


def subscription_qr(url, side=350, density=1.0):
    code = qrcode.QRCode(border=4)
    code.add_data(url)
    code.make(fit=True)
    modules = code.get_matrix()
    pixels = round(side * density)
    edges = [round(i * pixels / len(modules)) for i in range(len(modules) + 1)]
    image = QImage(pixels, pixels, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.white)
    with QPainter(image) as painter:
        for y, row in enumerate(modules):
            for x, black in enumerate(row):
                if black:
                    painter.fillRect(edges[x], edges[y], edges[x+1] - edges[x],
                                     edges[y+1] - edges[y], Qt.GlobalColor.black)
    image.setDevicePixelRatio(density)
    return QPixmap.fromImage(image)


class PanelInventory(QWidget):
    proxy_links_changed = Signal(object)
    region_preview = Signal(object, object)

    def __init__(self, *, geo=None, ssh_context=None, provisioning=None):
        super().__init__()
        self.geo = geo
        self.provisioning = provisioning
        self.create_dialog = None
        self.ssh_context = ssh_context
        self.geo_wait_for_clients = False
        self.geo_worker = None
        self.region_preview.connect(self.show_region_preview)
        self.next_inspection = 0
        self.force_inspection = False
        self.geo_cache = {}
        self.geo_stamp = None
        self.geo_cancel = None
        self.geo_result = None
        self.geo_pending = True
        self.geo_expected = None
        self.geo_retry_at = 0
        self.startup_geo = False
        self.geo_message = "等待读取配置代理地区"
        self.linked_active = False
        self.credentials = None
        self.data = None
        self.page = 1
        self.sort_column = NAME_COLUMN
        self.visible_rows = ()
        self.speeds = {}
        self.stamp = None
        self.online_stale = False
        self.counters = {}
        self.sample_time = None
        self.job = None
        self.dialog = None
        self.pending_qr = None
        self.closing = False
        self.client_paused = False
        self.refresh = QPushButton("刷新客户端")
        self.rename_button = QPushButton("重命名客户端")
        self.add_client = QPushButton("添加客户端")
        self.create_status = plain()
        self.create_status.setWordWrap(True)
        self.previous = QPushButton("上一页")
        self.next = QPushButton("下一页")
        self.subscription = QPushButton("查看订阅二维码")
        self.status = plain("请在系统设置中配置 3X-UI 面板。")
        self.geo_status = plain("等待读取配置代理地区")
        self.table = QTableWidget(0, len(PANEL_HEADERS))
        self.table.setHorizontalHeaderLabels(PANEL_HEADERS)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setSectionsClickable(True)
        header.setSortIndicator(NAME_COLUMN, Qt.SortOrder.AscendingOrder)
        header.setSortIndicatorShown(True)
        header.sectionClicked.connect(self.sort_by)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        for column, width in enumerate((156, 68, 110, 120, 126, 74, 104, 103)):
            self.table.setColumnWidth(column, width)
        self.table.verticalHeader().hide()
        actions = QHBoxLayout()
        self.setProperty("role", "surface")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        title = plain("客户端")
        title.setProperty("role", "sectionTitle")
        actions.addWidget(title)
        actions.addStretch()
        for button in (self.refresh, self.subscription, self.rename_button, self.add_client):
            actions.addWidget(button)
        layout = QVBoxLayout(self)
        layout.addLayout(actions)
        hint = plain("双击客户端名称查看订阅二维码。流量取自 3X-UI 面板，中转VPS 不参与流量排序。")
        hint.setProperty("role", "muted")
        layout.addWidget(hint)
        if self.geo is not None:
            layout.addWidget(plain("地区随客户端列表显示。点击「刷新客户端」可重新核对配置代理地址；"
                                   "地区不代表全部流量的实际出口。"))
            layout.addWidget(self.geo_status)
        layout.addWidget(self.table, 1)
        footer = QHBoxLayout()
        footer.addWidget(self.status, 1)
        footer.addWidget(self.previous)
        footer.addWidget(self.next)
        layout.addLayout(footer)
        layout.addWidget(self.create_status)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.finish)
        self.client_timer = QTimer(self)
        self.client_timer.setSingleShot(True)
        self.client_timer.setInterval(CLIENT_INTERVAL_MS)
        self.client_timer.timeout.connect(self.load)
        self.geo_timer = QTimer(self, interval=500)
        self.geo_timer.timeout.connect(self.geo_tick)
        self.refresh.clicked.connect(lambda: self.refresh_clients(force=True))
        self.rename_button.clicked.connect(self.prepare_rename)
        self.add_client.clicked.connect(self.prepare_create)
        self.previous.clicked.connect(lambda: self.change_page(-1))
        self.next.clicked.connect(lambda: self.change_page(1))
        self.table.cellDoubleClicked.connect(self.open_subscription)
        self.table.selectionModel().selectionChanged.connect(self.update_buttons)
        self.subscription.clicked.connect(self.open_selected_subscription)
        for key in ("Return", "Enter"):
            shortcut = QShortcut(QKeySequence(key), self.table)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(self.open_selected_subscription)
        self.update_buttons()

    def set_credentials(self, credentials):
        if self.credentials == credentials:
            return
        if self.create_dialog is not None:
            self.create_dialog.reject()
        self.create_status.clear()
        self.credentials = credentials
        self.invalidate_geo()
        self.geo_wait_for_clients = False
        self.data = None
        self.page = 1
        self.visible_rows = ()
        self.table.setRowCount(0)
        self.reset_sampling()
        self.client_paused = False
        if self.dialog:
            self.dialog.close()
        if self.create_dialog:
            self.create_dialog.reject()
        self.status.setText("等待读取客户端…" if credentials else "请在系统设置中配置 3X-UI 面板。")
        self.update_buttons()
        self.schedule(immediate=True)

    def update_buttons(self):
        self.refresh.setEnabled(self.job is None and self.credentials is not None)
        self.add_client.setEnabled(
            self.provisioning is not None and self.job is None and self.credentials is not None
            and self.create_dialog is None and not self.closing
        )
        self.rename_button.setEnabled(self.add_client.isEnabled() and self.selected_row() is not None
                                      and self.dialog is None)
        self.previous.setEnabled(self.page > 1)
        self.next.setEnabled(self.data is not None and self.page * self.data.page_size < self.data.total)
        self.subscription.setEnabled(
            self.credentials is not None and self.dialog is None and self.selected_row() is not None
        )

    def selected_row(self):
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows and rows[0].row() < len(self.visible_rows) else None

    def open_selected_subscription(self):
        row = self.selected_row()
        if row is not None:
            self.open_subscription(row, NAME_COLUMN)

    def schedule(self, *, immediate=False):
        if (self.closing or not self.tracking_visible() or self.client_paused or self.job
                or self.create_dialog is not None or self.credentials is None):
            self.client_timer.stop()
        elif not self.client_timer.isActive():
            self.client_timer.start(0 if immediate and self.data is None else CLIENT_INTERVAL_MS)

    @property
    def creating_client(self):
        return self.job is not None and self.job[1] in ("create", "rename")

    def prepare_rename(self):
        index = self.selected_row()
        if index is None or not self.rename_button.isEnabled():
            return
        client = self.visible_rows[index]
        credentials = self.credentials
        directory, _ = self.provisioning
        dialog = self.create_dialog = GlassDialog(self, "重命名客户端", "添加", 460)
        dialog.body.addWidget(plain(f"当前名称  {client.name}"))
        dialog.body.addWidget(plain("新名称"))
        dialog.name = QLineEdit(client.name)
        dialog.name.selectAll()
        dialog.body.addWidget(dialog.name)
        hint = plain("将同步修改专属出站和路由，保留订阅与流量。应用配置可能导致短暂重连。请勿同时编辑面板。")
        hint.setWordWrap(True)
        hint.setProperty("role", "notice")
        dialog.body.addWidget(hint)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        dialog.submit = buttons.button(QDialogButtonBox.StandardButton.Ok)
        dialog.submit.setText("确认重命名")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.rejected.connect(dialog.reject)
        dialog.footer.addWidget(buttons)

        def submit():
            if self.job or self.closing or self.credentials != credentials:
                return
            new = dialog.name.text().strip()
            try:
                check_names(client.name, new)
            except PanelError:
                hint.setText("请使用不同的新名称，限 1–80 位英文字母、数字或 . _ @ + -，以字母或数字开头。")
                return
            self.create_status.setText("正在备份并核对客户端、出站及路由…")
            self.start_job("rename", lambda: rename_client(credentials, client, new, directory))
            dialog.accept()

        buttons.accepted.connect(submit)
        dialog.finished.connect(self.create_dialog_closed)
        dialog.finish_design(dialog.submit)
        self.client_timer.stop()
        dialog.open()
        self.update_buttons()

    def finish_rename(self, worker):
        messages = {
            "rename_conflict": "新名称已被客户端、流量记录、出站或路由占用，请换一个名称。",
            "rename_route": "无法确认唯一专属代理出站和路由，未修改。请检查共享规则或复杂分流。",
            "rename_identity": "请刷新客户端。仅支持绑定单个本机入站且有订阅标识的客户端。",
            "rename_stats": "无法核实原有流量，未执行改名。",
            "panel_version": "当前仅支持 3X-UI 3.7.0 改名。",
            "backup": "加密备份失败，未执行改名。",
            "config_changed": "配置已变化，未执行改名。",
            "rename_reverted": "改名未完成，已核对恢复原出站和路由。",
            "rename_traffic_review": "改名后流量未通过核对，保留新旧名称路由。请在面板核对，勿重复提交。",
        }
        if worker.result is True:
            message = "已重命名并同步出站和路由，订阅标识和流量已核对。"
        else:
            message = messages.get(worker.result, "重命名结果未确认。请核对面板客户端、出站及路由，勿重复提交。")
        self.create_status.setText(message)
        if not self.closing:
            self.refresh_clients()

    def prepare_create(self):
        if not self.add_client.isEnabled():
            return
        credentials = self.credentials
        _, list_proxies = self.provisioning
        self.create_status.setText("正在读取可用入站…")
        self.start_job("prepare_create", lambda: (fetch_inbounds(credentials), list_proxies()))

    def show_create_dialog(self, worker):
        if worker.failed or isinstance(worker.result, str):
            self.create_status.setText(ERRORS.get(worker.result, "无法读取可用入站或本地代理。"))
            return
        inbounds, proxies = worker.result
        if not inbounds:
            self.create_status.setText("没有已启用且受支持的本机入站。")
            return
        self.create_status.clear()
        dialog = self.create_dialog = AddPanelClientDialog(self, inbounds, proxies)
        credentials = self.credentials
        dialog.submit.clicked.connect(lambda: self.submit_create(dialog, credentials))
        dialog.finished.connect(self.create_dialog_closed)
        dialog.open()

    def create_dialog_closed(self, *_):
        dialog, self.create_dialog = self.create_dialog, None
        if dialog is not None:
            if isinstance(dialog, AddPanelClientDialog):
                dialog.clear_secrets()
            dialog.deleteLater()
        self.update_buttons()
        self.schedule()

    def submit_create(self, dialog, credentials):
        if self.job or self.closing or credentials != self.credentials:
            return
        try:
            draft = dialog.draft()
            draft.objects()
        except PanelError as error:
            dialog.error.setText(PROVISION_ERRORS.get(str(error), "请核对输入。"))
            return
        directory, _ = self.provisioning
        self.create_status.setText("正在写入面板并复核出站和路由…")
        self.start_job("create", lambda: provision_client(credentials, draft, directory))
        dialog.accept()

    def finish_create(self, worker):
        if worker.failed or not isinstance(worker.result, ProvisionedClient):
            self.create_status.setText(provision_message(worker.result))
            return
        self.create_status.setText("已添加客户端、出站和路由。选中客户端可查看订阅二维码。")
        if not self.closing:
            self.refresh_clients()

    def showEvent(self, event):
        super().showEvent(event)
        self.schedule(immediate=True)
        if self.geo is not None:
            self.geo_timer.start()

    def hideEvent(self, event):
        if not self.linked_active:
            self.client_timer.stop()
            if not self.startup_geo:
                self.geo_timer.stop()
            if not self.closing:
                self.reset_sampling(stale=True)
        super().hideEvent(event)

    def tracking_visible(self):
        return self.isVisible() or (self.linked_active and self.window().isVisible())

    def set_linked_active(self, active):
        self.linked_active = active
        if self.tracking_visible() and not self.closing:
            self.schedule(immediate=True)
            if self.geo is not None:
                self.geo_timer.start()
        else:
            self.client_timer.stop()
            if not self.startup_geo:
                self.geo_timer.stop()
            if not self.closing:
                self.reset_sampling(stale=True)

    def refresh_on_startup(self):
        if self.credentials is not None and not self.closing:
            self.startup_geo = self.geo is not None
            self.refresh_clients()

    def request_link_refresh(self):
        if self.geo is not None and self.geo_worker is None and not self.startup_geo:
            self.geo_pending = True
            self.geo_retry_at = 0

    def refresh_clients(self, *, force=False):
        if self.closing or self.job is not None or self.credentials is None:
            return
        if self.geo is not None:
            self.force_inspection = force
            if self.geo_cancel is not None:
                self.geo_cancel.set()
            self.geo_expected = None
            self.geo_pending = True
            self.geo_retry_at = 0
            self.geo_wait_for_clients = True
            self.geo_message = "正在刷新客户端与配置代理地区…"
            self.repaint_geo()
        self.load()

    def load(self):
        if self.closing or self.job is not None or self.credentials is None:
            return
        credentials = self.credentials

        def read():
            data = fetch_all_clients(credentials)
            captured = monotonic()
            if self.geo is not None and any(row.record_id is None for row in data.rows):
                try:
                    data = attach_confirmed_ids(data, record_ids(credentials)) or data
                except Exception:
                    # Traffic and QR remain usable without an ID-confirmed GeoIP join.
                    pass
            return data, captured

        self.status.setText("正在读取 3X-UI 客户端…")
        self.start_job("clients", read)

    def start_job(self, kind, action):
        def run():
            try:
                return action()
            except ProvisionError as error:
                return error
            except PanelError as error:
                return str(error)

        worker = Worker(run)
        self.job = (worker, kind, self.credentials)
        self.client_timer.stop()
        self.update_buttons()
        worker.start()
        self.timer.start()

    def display(self, data, sampled):
        elapsed = sampled - self.sample_time if self.sample_time is not None else 0
        self.speeds = {client.name: _client_speed((client.up, client.down), self.counters.get(client.name), elapsed)
                       for client in data.rows}
        previous = self.geo_signature()
        if self.geo is not None and previous and all(ident is not None for ident, _ in previous):
            # The paginated list omits IDs on some panels. A transient failure of
            # the supplemental read is not a roster change when the API emails
            # are identical and all explicitly supplied IDs still agree.
            data = attach_confirmed_ids(data, {user: ident for ident, user in previous}) or data
        self.data = data
        if self.geo is not None and previous != self.geo_signature():
            self.invalidate_geo()
        self.counters = {client.name: (client.up, client.down) for client in data.rows if client.name}
        self.sample_time = sampled
        self.stamp = time()
        self.online_stale = False
        if self.geo_result is not None and not self.geo_pending:
            self.geo_message = ""
        self.render()

    def sort_by(self, column):
        header = self.table.horizontalHeader()
        if column in SORTABLE_COLUMNS:
            self.sort_column = column
            self.page = 1
            if self.data is not None:
                self.render()
        order = Qt.SortOrder.DescendingOrder if self.sort_column in {ONLINE_COLUMN, DATA_COLUMN} else Qt.SortOrder.AscendingOrder
        header.setSortIndicator(self.sort_column, order)

    def change_page(self, offset):
        if self.data is not None:
            self.page += offset
            self.render()

    def total_bytes(self, client):
        up, down = client.up, client.down
        return up + down if up is not None and down is not None else -1

    def usage_display(self, client):
        up, down = client.up, client.down
        total = self.total_bytes(client)
        scope = ("来源：3X-UI 面板当前计数" if total >= 0 else "面板暂无完整流量计数")
        if is_relay_client(client.name):
            scope += " · 不参与流量排序"
        return _bytes(total if total >= 0 else None), f"↑ 上传 {_bytes(up)}    ↓ 下载 {_bytes(down)}\n{scope}"

    def render(self):
        rows = sorted(self.data.rows, key=lambda client: natural_key(client.name))
        if self.sort_column == GROUP_COLUMN:
            rows.sort(key=lambda client: (not client.group, natural_key(client.group or "")))
        elif self.sort_column == ONLINE_COLUMN and not self.online_stale:
            rows.sort(key=lambda client: {True: 0, False: 1}.get(client.online, 2))
        elif self.sort_column == DATA_COLUMN:
            rows.sort(key=lambda client: (is_relay_client(client.name), -self.total_bytes(client)))
        pages = max(1, (len(rows) + self.data.page_size - 1) // self.data.page_size)
        self.page = max(1, min(self.page, pages))
        start = (self.page - 1) * self.data.page_size
        selected = self.selected_row()
        selected_name = self.visible_rows[selected].name if selected is not None else None
        self.visible_rows = rows[start:start + self.data.page_size]
        self.table.setRowCount(len(self.visible_rows))
        self.table.clearSelection()
        for index, client in enumerate(self.visible_rows):
            state = {True: "在线", False: "离线"}.get(client.online, "—") if not self.online_stale else "—"
            locations, tooltip = self.geo_display(client)
            usage, usage_detail = self.usage_display(client)
            values = (client.name or "—", *locations, client.group or "—", state,
                      usage, self.speeds.get(client.name, "—"))
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if client.online and not self.online_stale:
                    item.setForeground(ONLINE_TEXT)
                    item.setBackground(ONLINE_BACKGROUND)
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                if column == NAME_COLUMN:
                    item.setToolTip(client.name)
                if column == DATA_COLUMN:
                    item.setToolTip(usage_detail)
                if column in (COUNTRY_COLUMN, PROVINCE_COLUMN, CITY_COLUMN) and tooltip:
                    item.setToolTip(tooltip)
                self.table.setItem(index, column, item)
            if selected_name == client.name:
                self.table.setCurrentCell(index, NAME_COLUMN)
        if not self.online_stale:
            self.status.setText(f"共 {self.data.total} 条 · 第 {self.page} / {pages} 页 · 更新于 {local_stamp(self.stamp)}")
        self.update_buttons()
        cached = f"{self.geo_message} · 暂显示上次核对结果" if self.geo_result and self.geo_message else ""
        if self.geo_message.startswith("正在复核"):
            cached = self.geo_message
        failed = self.failed_regions()
        if failed and not self.geo_message:
            estimated = sum(self.geo_result.rows[i].source == "config" for i in failed)
            cached = f"{len(failed)} 个节点待复核，其中 {estimated} 个显示配置地址，稍后自动重试"
        stamp = f" · 核对时间 {local_stamp(self.geo_stamp)}" if self.geo_stamp else ""
        self.geo_status.setText((cached or self.geo_message or "配置代理地区已核对") + stamp)
        self.proxy_links_changed.emit(unique_proxy_links(
            self.data, self.geo_result, self.usage_display, self.total_bytes, verification_note=cached))

    def reset_sampling(self, stale=False):
        self.sample_time = None
        self.counters.clear()
        self.speeds.clear()
        if self.data is not None:
            self.online_stale |= stale
            self.render()

    def open_subscription(self, row, column):
        if column != NAME_COLUMN or not 0 <= row < len(self.visible_rows) or self.credentials is None or self.dialog is not None:
            return
        client = self.visible_rows[row]
        side = min(350, max(248, self.screen().availableGeometry().height() - 280))
        self.dialog = GlassDialog(self, "订阅二维码", "3X-UI", side + 40, compact=True)
        self.dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = self.dialog.body
        name = plain(client.name)
        name.setWordWrap(True)
        name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(name)
        self.qr_image = QLabel()
        self.qr_image.setObjectName("qr")
        self.qr_image.setFixedSize(side + 2, side + 2)
        self.qr_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.qr_image, 0, Qt.AlignmentFlag.AlignHCenter)
        self.qr_status = plain("正在读取订阅地址…" if client.sub_id else "此客户端没有订阅 ID。")
        self.qr_status.setWordWrap(True)
        self.qr_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.qr_status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        buttons.rejected.connect(self.dialog.reject)
        self.dialog.footer.addWidget(buttons)
        self.dialog.finish_design(buttons.button(QDialogButtonBox.StandardButton.Close))
        self.dialog.finished.connect(self.dialog_closed)
        self.dialog.open()
        self.update_buttons()
        if client.sub_id:
            self.pending_qr = client.sub_id
            self.load_subscription()

    def dialog_closed(self, *_):
        self.dialog = self.pending_qr = None
        self.update_buttons()

    def load_subscription(self):
        if self.job is None and self.pending_qr is not None and self.credentials is not None:
            credentials, sub_id = self.credentials, self.pending_qr
            self.pending_qr = None
            self.start_job(self.dialog, lambda: fetch_subscription_url(credentials, sub_id))

    def finish(self):
        worker, kind, credentials = self.job
        if worker.is_alive():
            return
        self.timer.stop()
        self.job = None
        if self.credentials == credentials:
            if kind == "clients":
                self.finish_clients(worker)
            elif kind == "prepare_create":
                self.show_create_dialog(worker)
            elif kind == "rename":
                self.finish_rename(worker)
            elif kind == "create":
                self.finish_create(worker)
            elif self.dialog is kind:
                self.finish_subscription(worker)
        self.update_buttons()
        self.load_subscription()
        self.schedule()

    def finish_clients(self, worker):
        self.geo_wait_for_clients = False
        if worker.failed or isinstance(worker.result, str):
            self.startup_geo = False
            if self.geo is not None:
                if worker.result in {"auth", "path", "redirect"}:
                    self.invalidate_geo()
                self.geo_message = ("客户端列表暂未更新" if self.geo_result is not None
                                    else "暂不可用 · 等待客户端列表读取成功")
            self.reset_sampling(stale=True)
            self.client_paused = worker.result in {"auth", "path", "redirect", "rate"}
            message = ERRORS.get(worker.result, "无法读取客户端列表或面板流量。")
            self.status.setText(message + (" 已保留上次成功的流量数据。" if self.data else ""))
        else:
            self.client_paused = False
            self.display(*worker.result)
            if not self.tracking_visible():
                self.reset_sampling()
            if self.startup_geo:
                self.geo_tick()
                if self.startup_geo:
                    self.geo_timer.start()

    def finish_subscription(self, worker):
        if worker.failed or worker.result in ERRORS:
            self.qr_status.setText(ERRORS.get(worker.result, "无法读取订阅地址。"))
            return
        try:
            self.qr_image.setPixmap(subscription_qr(
                worker.result, self.qr_image.width() - 2, self.qr_image.devicePixelRatioF()))
        except DataOverflowError:
            self.qr_status.setText("订阅地址过长，无法生成二维码。")
            return
        self.qr_status.setText("请使用支持订阅导入的客户端扫描。")

    def shutdown(self):
        self.closing = True
        self.client_timer.stop()
        self.timer.stop()
        self.geo_timer.stop()
        if self.geo_cancel is not None:
            self.geo_cancel.set()
        if self.dialog:
            self.dialog.close()
        return ((self.job is None or not self.job[0].is_alive())
                and (self.geo_worker is None or not self.geo_worker.is_alive()))

    def geo_signature(self):
        if self.data is None:
            return frozenset()
        return frozenset((r.record_id, r.name) for r in self.data.rows)

    def invalidate_geo(self):
        if self.geo_cancel is not None:
            self.geo_cancel.set()
        self.geo_cache.clear()
        self.geo_stamp = None
        self.geo_expected = self.geo_result = None
        self.geo_pending = True
        self.geo_retry_at = 0
        self.geo_message = "等待读取配置代理地区"
        self.geo_status.setText(self.geo_message)
        self.proxy_links_changed.emit({})

    def repaint_geo(self):
        if self.data is not None:
            self.render()

    def failed_regions(self):
        if not self.geo_result:
            return set()
        return {i for i, row in self.geo_result.rows.items() if row.status in ROUTE_FAILURES}

    def remember_regions(self, result):
        # Cached locations are display-only. Never promote them into a fresh ISP link.
        self.geo_stamp = max((row.checked for row in result.rows.values() if row.checked), default=None)
        for ident, row in result.rows.items():
            if row.source == "config":
                self.geo_cache.pop(ident, None)
            elif row.ip:
                self.geo_cache[ident] = result.users[ident], row, row.checked or time()
            elif row.status not in ROUTE_FAILURES:
                self.geo_cache.pop(ident, None)

    def show_region_preview(self, cancel, result):
        if (self.closing or self.geo_cancel is not cancel or cancel.is_set() or not self.geo_expected
                or self.geo_expected != (self.credentials, self.geo_signature())):
            return
        confirmed = attach_confirmed_ids(self.data, {user: i for i, user in result.users.items()})
        if confirmed is None:
            return
        self.data = confirmed
        self.geo_expected = (self.credentials, self.geo_signature())
        self.geo_result = result
        self.geo_message = "正在复核路由，配置和缓存仅供参考"
        self.geo_stamp = max((r.checked for r in result.rows.values() if r.checked), default=None)
        self.repaint_geo()

    def geo_tick(self):
        visible = self.tracking_visible()
        if self.geo is None or self.closing or not (visible or self.startup_geo):
            return
        if self.geo_worker is not None:
            if self.geo_worker.is_alive():
                return
            result = self.geo_worker.result
            self.geo_worker = self.geo_cancel = None
            expected = self.geo_expected
            if expected and expected[:2] == (self.credentials, self.geo_signature()):
                confirmed = (
                    attach_confirmed_ids(self.data, {user: ident for ident, user in result.users.items()})
                    if result and result.status == "ok" and set(result.rows) == set(result.users) else None)
                if confirmed is not None:
                    self.data = confirmed
                    self.geo_result = result
                    self.remember_regions(result)
                    self.next_inspection = monotonic() + 300
                    self.geo_pending = bool(self.failed_regions()) or any(
                        finding.status in {"ambiguous", "conflict", "default_direct", "direct"}
                        and not is_relay_client(result.users[ident])
                        for ident, finding in result.rows.items()
                    )
                    delay = 15 if self.failed_regions() else GEO_RETRY_INTERVAL
                    self.geo_retry_at = monotonic() + delay if self.geo_pending else 0
                    self.geo_message = ""
                else:
                    diagnostic = getattr(result, "diagnostic", "")
                    unavailable = {
                        "ssh_host_key_changed": "暂不可用 · SSH 主机指纹不匹配",
                        "template_envelope": "暂不可用 · 无法读取面板配置",
                        "template_json": "暂不可用 · 面板配置格式异常",
                        "panel_config": "暂不可用 · 面板路由格式无法确认",
                        "template_rejected": "暂不可用 · 面板拒绝读取当前配置",
                        "snapshot_unavailable": "暂不可用 · 无法核对 Xray 运行配置",
                        "cancelled": "本轮核对已取消",
                        "deadline": "暂不可用 · 整体核对超时",
                        "route_failed": "暂不可用 · 路由查询失败",
                        "rate": "面板限流，稍后重试",
                        "timeout": "暂不可用 · 3X-UI 路由接口超时",
                        "auth": "暂不可用 · 面板拒绝读取路由",
                        "shape_or_credentials": "暂不可用 · 配置格式或凭证读取失败",
                    }.get(diagnostic, "暂不可用 · SSH 读取失败" if diagnostic.startswith("ssh_")
                          else "暂不可用 · 未能核对配置代理地区")
                    self.geo_message = GEO_STATES.get(getattr(result, "status", None), unavailable)
                    if (getattr(result, "status", None) in {"ok", "changed", "ssh_unavailable"}
                            or diagnostic in {"ssh_host_key_changed", "auth", "path", "redirect"}):
                        # Conflicting evidence makes the previous association unusable.
                        self.geo_result = None
                        self.geo_cache.clear()
                        self.geo_stamp = None
                    if getattr(result, "status", None) in {"ok", "changed"}:
                        self.geo_message = GEO_STATES["changed"]
                    self.geo_retry_at = monotonic() + GEO_RETRY_INTERVAL
                self.repaint_geo()
            self.startup_geo = False
            if not visible:
                self.geo_timer.stop()
                return
        if self.provisioning and self.next_inspection and monotonic() >= self.next_inspection:
            self.geo_pending = True
        if (not self.credentials or self.data is None or not self.data.rows or self.online_stale
                or self.geo_wait_for_clients or not self.geo_pending or monotonic() < self.geo_retry_at):
            if not self.geo_wait_for_clients:
                self.startup_geo = False
                if not visible:
                    self.geo_timer.stop()
            return
        self.geo_message = "正在核对配置代理地区…"
        self.repaint_geo()
        credentials = self.credentials
        self.geo_expected = (credentials, self.geo_signature())
        cancel = self.geo_cancel = Event()
        rows = self.data.rows
        directory = self.provisioning[0] if self.provisioning else None
        cold = self.geo_result is None
        force, self.force_inspection = self.force_inspection, False

        def read():
            profile, pin = self.ssh_context()
            if directory and pin and profile.endpoint:
                def publish(preview):
                    if not cancel.is_set() and self.ssh_context() == (profile, pin):
                        self.region_preview.emit(cancel, preview)

                cache = RouteCache(directory, credentials, pin, publish, force=force)
                if cold:
                    cache.preview(rows)
                result = inspect_panel(credentials, profile, pin, cancel, cache=cache)
                if result.status == "unavailable" and not cancel.is_set():
                    cache.commit(result, {})
            else:
                result = inspect_panel(credentials, profile, pin, cancel)
            # SSH settings can change while a worker is active.
            return result if self.ssh_context() == (profile, pin) else Result("changed")

        self.geo_worker = Worker(read)
        self.geo_worker.start()

    def geo_display(self, client):
        if self.geo is None:
            return ("—", "—", client.comment or "—"), None
        match = self.geo_result.rows.get(client.record_id) if self.geo_result else None
        detail = []
        previous = self.geo_cache.get(client.record_id)
        cached = bool(match and match.status in ROUTE_FAILURES and previous and previous[0] == client.name)
        if cached:
            detail.append(f"{GEO_STATES[match.status]} · 暂显示上次核对结果")
            match = previous[1]
        if match and match.source == "config" and match.status in ROUTE_FAILURES:
            detail.append(GEO_STATES[match.status])
        if match and match.checked:
            detail.append(f"上次核对时间：{local_stamp(match.checked)}")
        elif match and match.ip and previous and previous[0] == client.name and match.source != "config":
            detail.append(f"上次核对时间：{local_stamp(previous[2])}")
        if match is None:
            locations = ("—", "—", self.geo_message)
        elif match.ip:
            loc = self.geo.lookup(match.ip)
            locations = (loc.country or "—", loc.province or "—", loc.city or "—") if loc.label else (
                "—", "—", "未收录归属地" if loc.status == "no_record" else "归属地数据库暂不可用")
            detail.extend((f"国家：{loc.country or '—'}", f"州／省：{loc.province or '—'}",
                           f"城市：{loc.city or '—'}", f"数据来源：{getattr(loc, 'source', SOURCE)}",
                           f"数据库版本：{loc.version or '—'}", f"配置代理 IP：{match.ip}"))
        else:
            locations = ("—", "—", GEO_STATES.get(match.status, "暂不可用"))
        if match and match.source == "config":
            locations = (*locations[:2], locations[2] + "（配置）")
            detail.append("来自配置与运行出站地址，路由尚未核实")
        elif cached or (match and match.source == "cache"):
            locations = (*locations[:2], locations[2] + "（缓存）")
        if match and match.conditional:
            detail.append("存在条件分流")
        if match and match.live_only:
            detail.append(LIVE_ROUTE_NOTE)
        if match and match.status == "default_direct":
            detail.append("未命中专属代理；启动配置默认出站为 freedom")
        if match and self.geo_message:
            detail.append(self.geo_message)
        detail.extend(("常规公网流量的配置代理位置，并非实测最终出口。",
                       f"3X-UI 原始备注：{client.comment or '—'}"))
        return locations, "<qt>" + "<br>".join(escape(x) for x in detail) + "</qt>"
