from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialogButtonBox, QFormLayout, QLabel

from .sheets import GlassDialog

from proxy_manager.provider.proxy_cheap import supplier
from proxy_manager.display_labels import status_label
from proxy_manager.services.geoip import proxy_location_fields
from proxy_manager.storage.models import Proxy


class ProxyDetailsDialog(GlassDialog):
    def __init__(self, row: Proxy, parent=None, *, geo=None):
        super().__init__(parent, f"{supplier(row.profile_id)} 代理详情", "ISP代理", 480)
        country, province, city = proxy_location_fields(row, geo)
        sections = (
            ("连接信息", (
                ("IP 地址", row.address),
                ("HTTP 端口", row.port_http),
                ("SOCKS5 端口", row.port_socks),
                ("用户名", row.username),
                ("密码", "已加密保存" if row.password_encrypted is not None else "未提供"),
            )),
            ("归属地与标签", (
                ("国家", country), ("州/省", province), ("城市", city),
                ("手工地区备注", row.region), ("标签", row.tag),
            )),
            ("订单信息", (
                ("代理 ID", row.provider_id), ("订单 ID", row.order_id),
                ("状态", status_label(row.status)), ("到期日", row.expires_on),
            )),
        )
        for title, rows in sections:
            heading = QLabel(title)
            heading.setProperty("role", "notice")
            self.body.addWidget(heading)
            form = QFormLayout()
            form.setVerticalSpacing(7)
            self.body.addLayout(form)
            for caption, value in rows:
                label = QLabel(caption)
                label.setFixedWidth(108)
                field = QLabel(str(value) if value not in (None, "") else "—")
                field.setTextFormat(Qt.TextFormat.PlainText)
                field.setWordWrap(True)
                field.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                form.addRow(label, field)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close = buttons.button(QDialogButtonBox.StandardButton.Close)
        close.setText("关闭")
        buttons.rejected.connect(self.reject)
        self.footer.addWidget(buttons)
        self.finish_design(close)
