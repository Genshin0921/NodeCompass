from PySide6.QtCore import Qt, QDate
from PySide6.QtWidgets import QDateEdit, QDialogButtonBox, QFormLayout, QLabel

from .sheets import GlassDialog

from proxy_manager.provider.proxy_cheap import CUSTOM_PROFILE, supplier
from sqlalchemy.exc import SQLAlchemyError
from proxy_manager.display_labels import status_label
from proxy_manager.services.geoip import proxy_location_fields
from proxy_manager.storage.models import Proxy


class ProxyDetailsDialog(GlassDialog):
    def __init__(self, row: Proxy, parent=None, *, geo=None, repository=None):
        custom = row.profile_id == CUSTOM_PROFILE
        title = "自定义代理详情" if custom else f"{supplier(row.profile_id)} 代理详情"
        super().__init__(parent, title, "ISP代理", 480)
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
                if custom and caption == "到期日" and repository is not None:
                    self.expiry = QDateEdit(QDate(value) if value else QDate.currentDate())
                    self.expiry.setCalendarPopup(True)
                    self.expiry.setDisplayFormat("yyyy-MM-dd")
                    form.addRow(label, self.expiry)
                    continue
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
        if custom and repository is not None:
            self.note = QLabel("仅修改本地到期日，不会向供应商续费。")
            self.note.setWordWrap(True)
            self.body.addWidget(self.note)
            self.save = buttons.addButton("保存到期日", QDialogButtonBox.ButtonRole.ActionRole)
            self.save.setEnabled(False)
            self.expiry.dateChanged.connect(lambda d: self.save.setEnabled(d.toPython() != row.expires_on))

            def save():
                try:
                    if repository.change_custom_expiry(row, self.expiry.date().toPython()):
                        self.accept()
                        return
                    self.note.setText("记录已变化或存在相同的有效代理，请刷新后核对。")
                except SQLAlchemyError:
                    self.note.setText("保存失败，请检查本地数据库。")

            self.save.clicked.connect(save)
            self.finish_design(self.save)
        else:
            self.finish_design(close)
