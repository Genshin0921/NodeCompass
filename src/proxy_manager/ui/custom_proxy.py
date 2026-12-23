from datetime import date
from ipaddress import ip_address
from uuid import uuid4

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QComboBox, QDateEdit, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QSpinBox
from sqlalchemy.exc import SQLAlchemyError

from proxy_manager.provider.proxy_cheap import CUSTOM_PROFILE
from proxy_manager.security.dpapi import PasswordProtectionError, protect_password
from proxy_manager.storage.models import Proxy
from .sheets import GlassDialog


class CustomProxyDialog(GlassDialog):
    def __init__(self, parent, repository):
        super().__init__(parent, "添加自定义代理", "ISP代理", 450)
        self.repository = repository
        self.host = QLineEdit(placeholderText="IPv4 或 IPv6 地址")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(1080)
        self.protocol = QComboBox()
        self.protocol.addItem("SOCKS5", "socks")
        self.protocol.addItem("HTTP", "http")
        self.username = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.expires = QDateEdit(QDate.currentDate().addMonths(1))
        self.expires.setDisplayFormat("yyyy-MM-dd")
        self.expires.setCalendarPopup(True)
        form = QFormLayout()
        for label, widget in (("IP 地址", self.host), ("端口", self.port), ("协议类型", self.protocol),
                              ("用户名", self.username), ("密码", self.password), ("到期时间", self.expires)):
            form.addRow(label, widget)
        self.body.addLayout(form)
        self.message = QLabel("仅保存在本机，密码加密存储。到期当天仍可使用。")
        self.message.setWordWrap(True)
        self.message.setProperty("role", "notice")
        self.body.addWidget(self.message)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.submit = buttons.button(QDialogButtonBox.StandardButton.Save)
        self.submit.setText("保存代理")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        self.footer.addWidget(buttons)
        self.finished.connect(lambda _: self.password.clear())
        self.finish_design(self.submit)

    def save(self):
        try:
            address = str(ip_address(self.host.text().strip()))
            if "%" in address:
                raise ValueError
        except ValueError:
            self.message.setText("请输入有效的 IPv4 或 IPv6 地址。")
            return
        user, password = self.username.text(), self.password.text()
        if not all(v.strip() and v.isprintable() and len(v) <= 512 for v in (user, password)):
            self.message.setText("请填写用户名和密码，每项最多 512 个可打印字符。")
            return
        expiry = self.expires.date().toPython()
        if expiry < date.today():
            self.message.setText("到期时间不能早于今天。")
            return
        socks = self.protocol.currentData() == "socks"
        try:
            row = Proxy(profile_id=CUSTOM_PROFILE, provider_id=uuid4().hex, address=address,
                        port_socks=self.port.value() if socks else None,
                        port_http=None if socks else self.port.value(), username=user,
                        password_encrypted=protect_password(password), expires_on=expiry, status="active")
            if not self.repository.add_custom_proxy(row):
                self.message.setText("相同地址、端口、协议和用户名的代理已存在。")
                return
        except (PasswordProtectionError, SQLAlchemyError):
            self.message.setText("加密或保存失败，请检查本机账户和数据库后重试。")
            return
        self.accept()
