from datetime import date

from .sheets import GlassDialog
from PySide6.QtWidgets import (
    QComboBox, QDialogButtonBox, QFormLayout, QLineEdit, QSpinBox,
)

from proxy_manager.provider.proxy_cheap import supplier
from proxy_manager.display_labels import natural_key
from proxy_manager.provider.panel_client import PanelError
from proxy_manager.provider.panel_provision import XTLS_VISION, ClientDraft, ProxyEndpoint
from .vps_views import plain


class AddPanelClientDialog(GlassDialog):
    def __init__(self, parent, inbounds, proxies):
        super().__init__(parent, "添加客户端、出站和路由", "添加")
        layout = self.body
        hint = plain("确认后将在当前面板保存 Xray 配置并创建客户端。应用配置时，Xray 可能短暂重载或重启。")
        hint.setWordWrap(True)
        hint.setProperty("role", "notice")
        layout.addWidget(hint)
        form = QFormLayout()
        layout.addLayout(form)
        self.inbound = QComboBox()
        for inbound in inbounds:
            self.inbound.addItem(f"{inbound.remark} · {inbound.protocol} · #{inbound.id}", inbound)
        self.name = QLineEdit()
        self.name.setMaxLength(80)
        self.reset_day = QSpinBox()
        self.reset_day.setRange(1, 31)
        self.reset_day.setPrefix("每月 ")
        self.reset_day.setSuffix(" 日")
        self.flow = QComboBox()
        self.flow.addItem("普通 VLESS", "")
        self.flow.addItem("XTLS Vision", XTLS_VISION)
        self.source = QComboBox()
        self.source.addItem("手动输入", "manual")
        self.source.addItem("Proxy-Seller", "proxyseller")
        self.source.addItem("Proxy-Cheap", "cheap")
        self.source.addItem("自定义代理", "custom")
        self.proxies = sorted(proxies, key=lambda item: natural_key(item.tag or item.address))
        self.saved_proxy = QComboBox()
        self.proxy_help = plain()
        self.proxy_help.setWordWrap(True)
        self.flow_help = plain()
        self.flow_help.setWordWrap(True)
        self.protocol = QComboBox()
        self.protocol.addItem("SOCKS5", "socks")
        self.protocol.addItem("HTTP", "http")
        self.host = QLineEdit()
        self.host.setMaxLength(253)
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(1080)
        self.username = QLineEdit()
        self.password = QLineEdit()
        self.username.setMaxLength(512)
        self.password.setMaxLength(512)
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.manual = True
        self.manual_values = ("", 1080, "", "")
        self.saved_endpoint = None
        for title, field in (
            ("入站", self.inbound), ("客户端名称", self.name),
            ("流量重置日", self.reset_day), ("流控", self.flow), ("", self.flow_help),
            ("代理来源", self.source), ("代理节点", self.saved_proxy),
            ("代理协议", self.protocol), ("代理地址", self.host), ("代理端口", self.port),
            ("代理用户名", self.username), ("代理密码", self.password), ("", self.proxy_help),
        ):
            form.addRow(title, field)
        self.error = plain()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.submit = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.submit.setText("确认写入面板")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.rejected.connect(self.reject)
        self.footer.addWidget(buttons)
        self.form = form
        self.source.currentIndexChanged.connect(self.change_source)
        self.saved_proxy.currentIndexChanged.connect(self.select_proxy)
        self.protocol.currentIndexChanged.connect(self.update_proxy)
        self.inbound.currentIndexChanged.connect(self.update_flow)
        self.update_flow()
        self.update_proxy()
        self.finish_design(self.submit)

    def update_flow(self):
        inbound = self.inbound.currentData()
        supports_vision = inbound.supports_vision
        self.flow.setCurrentIndex(self.flow.findData(XTLS_VISION if supports_vision else ""))
        self.flow.setEnabled(supports_vision)
        self.form.setRowVisible(self.flow, inbound.protocol == "vless")
        self.flow_help.setText(
            "此入站未报告支持 XTLS Vision，使用普通 VLESS。" if not supports_vision else ""
        )
        self.form.setRowVisible(self.flow_help, inbound.protocol == "vless" and not supports_vision)

    def change_source(self):
        self.saved_proxy.blockSignals(True)
        self.saved_proxy.clear()
        custom = self.source.currentData() == "custom"
        self.protocol.setEnabled(not custom)
        self.saved_proxy.addItem("请选择自定义代理" if custom else "请选择已同步的节点", None)
        for row in self.proxies:
            if supplier(getattr(row, "profile_id", None)) == self.source.currentText():
                if custom:
                    protocol = "SOCKS5" if row.port_socks else "HTTP"
                    host = f"[{row.address}]" if ":" in row.address else row.address
                    label = f"{host}:{row.port_socks or row.port_http} · {protocol} · {row.username} · {row.expires_on} 到期"
                    self.saved_proxy.addItem(label, row)
                else:
                    self.saved_proxy.addItem(f"{row.tag or '未设标签'} · {row.address}", row)
        self.saved_proxy.blockSignals(False)
        self.update_proxy()

    def select_proxy(self):
        row = self.saved_proxy.currentData()
        if self.source.currentData() in ("cheap", "custom") and row is not None:
            if bool(row.port_socks) != bool(row.port_http):
                self.protocol.setCurrentIndex(self.protocol.findData("socks" if row.port_socks else "http"))
        self.update_proxy()

    def update_proxy(self):
        manual = self.source.currentData() == "manual"
        source_changed = manual != self.manual
        if source_changed:
            if self.manual:
                self.manual_values = (self.host.text(), self.port.value(), self.username.text(), self.password.text())
            self.manual = manual
        self.form.setRowVisible(self.saved_proxy, not manual)
        for field in (self.host, self.port, self.username, self.password):
            field.setReadOnly(not manual)
        self.port.setMinimum(1 if manual else 0)
        self.port.setSpecialValueText("" if manual else "—")
        self.saved_endpoint = None
        self.error.clear()
        self.proxy_help.clear()
        self.submit.setEnabled(manual)
        if manual:
            if source_changed:
                self.fill_proxy(*self.manual_values)
            return

        row = self.saved_proxy.currentData()
        self.fill_proxy("", 0, "", "")
        if row is None:
            if self.source.currentData() == "custom":
                self.proxy_help.setText("请选择自定义代理。" if self.saved_proxy.count() > 1
                                        else "请先在 ISP 代理页面添加自定义代理。")
                return
            self.proxy_help.setText("请选择已同步的节点。" if self.saved_proxy.count() > 1
                                    else "请先在 ISP 代理页面同步对应厂商。")
            return

        if self.source.currentData() == "custom" and row.expires_on < date.today():
            self.proxy_help.setText("此代理已到期，请选择其他代理。")
            return
        if self.source.currentData() == "cheap" and row.status != "active":
            self.proxy_help.setText("此节点尚未激活，请分配完成后重新同步。")
            return
        protocol = self.protocol.currentData()
        try:
            endpoint = ProxyEndpoint.from_saved(row, protocol)
        except PanelError:
            if self.source.currentData() == "custom":
                self.proxy_help.setText("无法解密自定义代理密码，请检查本机账户。")
                return
            self.proxy_help.setText("无法解密此节点的密码。请重新同步，或改用手动输入。")
            return
        valid_port = type(endpoint.port) is int and 1 <= endpoint.port <= 65535
        self.fill_proxy(endpoint.address, endpoint.port if valid_port else 0, endpoint.username, endpoint.password)
        if not valid_port:
            self.proxy_help.setText("此节点没有所选协议的端口，请切换代理协议或选择其他节点。")
            return
        self.saved_endpoint = endpoint
        self.submit.setEnabled(True)

    def fill_proxy(self, address, port, username, password):
        self.host.setText(address)
        self.port.setValue(port)
        self.username.setText(username)
        self.password.setText(password)

    def clear_secrets(self):
        self.password.clear()
        self.manual_values = ("", 1080, "", "")
        self.saved_endpoint = None

    def draft(self):
        if self.manual:
            endpoint = ProxyEndpoint(self.protocol.currentData(), self.host.text().strip(), self.port.value(),
                                     self.username.text(), self.password.text())
        else:
            if self.source.currentData() == "custom":
                self.update_proxy()
            endpoint = self.saved_endpoint
            if endpoint is None:
                raise PanelError("proxy_input")
        return ClientDraft(self.name.text().strip(), self.inbound.currentData(), endpoint,
                           reset_day=self.reset_day.value(), flow=self.flow.currentData())
