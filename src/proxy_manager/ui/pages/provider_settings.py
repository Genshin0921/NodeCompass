from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from ..glass import symbol
from proxy_manager.provider.proxy_cheap import ProxyCheapKeys, check_connection
from proxy_manager.security.credentials import CredentialError
from proxy_manager.security.proxy_cheap import ProxyCheapStore


class ProviderSettings(QWidget):
    """Selectors change the editor only, never the account used by an active job."""
    def __init__(self, providers, *, default=None):
        super().__init__()
        self.selector = QComboBox()
        self.selector.setAccessibleName("选择厂商")
        self.selector.setMinimumWidth(220)
        self.stack = QStackedWidget()
        self.selector.addItem("请选择厂商")
        self.stack.addWidget(QWidget())
        for name, page in providers.items():
            self.selector.addItem(name)
            self.stack.addWidget(page)
        row = QHBoxLayout()
        row.addWidget(QLabel("厂商"))
        row.addSpacing(32)
        row.addWidget(self.selector, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 10)
        layout.setSpacing(14)
        if "Proxy-Cheap" in providers:
            heading = QHBoxLayout()
            heading.addStretch()
            heading.addWidget(symbol("VPS", 26))
            title = QLabel("ISP 代理连接")
            title.setProperty("role", "sectionTitle")
            heading.addWidget(title)
            heading.addStretch()
            layout.addLayout(heading)
        layout.addLayout(row)
        layout.addWidget(self.stack, 1)
        self.selector.currentIndexChanged.connect(self.stack.setCurrentIndex)
        if default:
            self.selector.setCurrentText(default)

    def select_page(self, page):
        index = self.stack.indexOf(page)
        if index > 0:
            self.selector.setCurrentIndex(index)
            return True
        return False


MESSAGES = {
    "ok": "Proxy-Cheap 连接成功。",
    "auth": "认证被拒绝，请核对两项密钥及账户权限。",
    "rate": "请求过于频繁，请稍后重试。",
    "redirect": "已阻止重定向，请核对服务状态。",
    "http": "服务暂时不可用。",
    "response": "无法确认接口返回的余额格式。",
    "timeout": "连接超时，请稍后重试。",
    "network": "连接失败，请检查网络和证书。",
}


class ProxyCheapSettings(QWidget):
    check_finished = Signal(str)
    credentials_changed = Signal()

    def __init__(self, start_job, store=None):
        super().__init__()
        self.store = store if store is not None else ProxyCheapStore()
        self.start_job = start_job
        self.key = QLineEdit(placeholderText="填写 Proxy-Cheap API Key")
        self.secret = QLineEdit(placeholderText="填写 Proxy-Cheap API Secret")
        self.state = QLabel()
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.save_button = QPushButton("保存凭证")
        self.check_button = QPushButton("测试连接")
        self.remove_button = QPushButton("移除凭证")
        form = QFormLayout()
        form.setSpacing(16)
        for title, field in (("API Key", self.key), ("API Secret", self.secret)):
            field.setEchoMode(QLineEdit.EchoMode.Password)
            field.textChanged.connect(self.status.clear)
            form.addRow(title, field)
        buttons = QHBoxLayout()
        form.addRow("凭证状态", self.state)
        buttons.addStretch()
        for button in (self.remove_button, self.check_button, self.save_button):
            buttons.addWidget(button)
        layout = QVBoxLayout(self)
        layout.setSpacing(22)
        layout.addStretch()
        layout.addLayout(form)
        hint = QLabel("测试连接只读取余额。保存后可在 ISP 代理页面同步或购买 Proxy-Cheap 静态住宅代理。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addLayout(buttons)
        layout.addWidget(self.status)
        layout.addStretch()
        self.save_button.clicked.connect(self.save)
        self.check_button.clicked.connect(self.check)
        self.remove_button.clicked.connect(self.remove)

    def showEvent(self, event):
        super().showEvent(event)
        try:
            self.state.setText("已保存" if self.store.load() else "未保存")
        except CredentialError:
            self.state.setText("读取失败")

    def hideEvent(self, event):
        self.key.clear()
        self.secret.clear()
        super().hideEvent(event)

    def _input(self):
        return ProxyCheapKeys(self.key.text().strip(), self.secret.text().strip())

    def save(self):
        try:
            self.store.save(self._input())
        except ValueError:
            self.status.setText("请同时填写有效的 API Key 和 API Secret。")
            return
        except CredentialError:
            self.status.setText("保存失败，请检查 Windows 凭证管理器。")
            return
        self.key.clear()
        self.secret.clear()
        self.credentials_changed.emit()
        self.state.setText("已保存")
        self.status.setText("两项凭证已加密保存，可点击测试连接。")

    def check(self):
        try:
            typed = bool(self.key.text() or self.secret.text())
            keys = self._input() if typed else self.store.load()
        except ValueError:
            self.status.setText("请同时填写两项密钥，或全部留空使用已保存的凭证。")
            return
        except CredentialError:
            self.status.setText("读取凭证失败。")
            return
        if keys is None:
            self.status.setText("请先填写两项密钥。")
            return
        self.status.setText("正在验证连接…")
        self.start_job(lambda: check_connection(keys), lambda result: self._finished(result, typed),
                       "正在测试 Proxy-Cheap 连接…")

    def _finished(self, result, typed):
        message = MESSAGES.get(result, "无法验证账户，请检查凭证与接口权限。") + ("（本次输入未保存）" if typed else "")
        self.status.setText(message)
        self.check_finished.emit(message)

    def remove(self):
        if QMessageBox.question(self, "移除凭证", "移除本机保存的 Proxy-Cheap 凭证？") != QMessageBox.StandardButton.Yes:
            return
        try:
            self.store.delete()
        except CredentialError:
            self.status.setText("移除凭证失败。")
            return
        self.key.clear()
        self.secret.clear()
        self.credentials_changed.emit()
        self.state.setText("未保存")
        self.status.setText("已移除本机的 Proxy-Cheap 凭证。")
