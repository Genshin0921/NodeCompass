from PySide6.QtCore import QSignalBlocker
from .sheets import GlassDialog
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLineEdit,
    QPushButton, QSpinBox,
)

from proxy_manager.display_labels import country_label, rental_period_label
from proxy_manager.provider.errors import ProviderError
from proxy_manager.services.cheap_checkout import CheapOrder
from .isp_purchase_dialog import MESSAGES, _confirm
from .pages.provider_settings import MESSAGES as CONNECTION
from .vps_views import plain


def populate(box, pairs):
    with QSignalBlocker(box):
        box.clear()
        for label, value in pairs:
            box.addItem(label, value)


class CheapPurchaseDialog(GlassDialog):
    def __init__(self, parent, checkout, start_job, audit):
        super().__init__(parent, "Proxy-Cheap · 购买静态住宅 ISP（IPv4）", "购买", 490)
        self.checkout, self.start_job, self.audit = checkout, start_job, audit
        self.busy = False
        self.options = self.approved = None
        self.plan, self.country, self.region, self.city, self.isp, self.period = (QComboBox() for _ in range(6))
        self.quantity = QSpinBox()
        self.quantity.setRange(1, 999)
        self.coupon = QLineEdit(placeholderText="可选，报价时验证")
        self.coupon.setMaxLength(128)
        self.renew = QCheckBox("到期自动续费（将产生后续费用）")
        self.form = QFormLayout()
        self.form.addRow("代理类型", plain("静态住宅 ISP（IPv4）"))
        for label, widget in (("套餐", self.plan), ("国家", self.country), ("州 / 省", self.region),
                              ("城市", self.city), ("运营商", self.isp), ("租期", self.period),
                              ("数量", self.quantity), ("优惠券", self.coupon), ("", self.renew)):
            self.form.addRow(label, widget)
        self.quote_label = plain()
        self.status = plain()
        self.status.setWordWrap(True)
        self.check = QPushButton("获取报价")
        self.buy = QPushButton("确认购买")
        self.resolve = QPushButton("已在官网核对订单")
        self.close_button = QPushButton("关闭")
        actions = QHBoxLayout()
        for button, callback in ((self.check, self.price), (self.buy, self.purchase),
                                 (self.resolve, self.unlock), (self.close_button, self.reject)):
            if button is self.resolve:
                self.footer.addWidget(button)
            else:
                actions.addWidget(button)
            button.clicked.connect(callback)
            button.setAutoDefault(False)
        layout = self.body
        layout.addLayout(self.form)
        self.quote_label.setProperty("role", "reading")
        layout.addWidget(self.quote_label)
        layout.addWidget(self.status)
        self.footer.addLayout(actions)
        self.plan.currentIndexChanged.connect(self.setup)
        self.country.currentIndexChanged.connect(self.regions)
        self.region.currentIndexChanged.connect(self.cities)
        self.city.currentIndexChanged.connect(self.isps)
        for signal in (self.isp.currentIndexChanged, self.period.currentIndexChanged,
                       self.quantity.valueChanged, self.coupon.textChanged, self.renew.toggled):
            signal.connect(self.invalidate)
        self.update_buttons()
        self.finish_design(self.buy)

    def invalidate(self):
        self.approved = None
        self.quote_label.clear()
        self.status.clear()
        self.update_buttons()

    def update_buttons(self):
        pending = self.checkout.pending.exists()
        ready = not self.busy and not pending

        self.plan.setEnabled(ready)
        for field in (self.country, self.region, self.city, self.isp, self.period,
                      self.quantity, self.renew, self.coupon, self.check):
            field.setEnabled(ready and self.options is not None)
        self.check.setEnabled(ready and self.options is not None and bool(self.country.currentData()))
        self.buy.setEnabled(ready and self.approved is not None and self.approved.balance >= self.approved.total)
        self.resolve.setVisible(pending and not self.busy)
        self.close_button.setEnabled(not self.busy)

    def run(self, job, done, message, paid=False):
        if self.busy:
            return
        self.busy = True
        self.update_buttons()
        self.status.setText(message)

        def work():
            try:
                return job(), None
            except ProviderError as error:
                return None, error.kind
            except Exception:
                return None, "order_unknown" if paid else "response"

        def finish(result):
            self.busy = False
            value, error = result
            if paid:
                self.audit("success" if not error else "unknown" if self.checkout.pending.exists() else "failed")
            if error:
                label = MESSAGES.get(error, CONNECTION.get(error, "响应异常，请核对官网。"))
                if error == "currency":
                    label = "报价币种或金额不一致，已阻止购买。"
                self.status.setText(label.replace("Proxy-Seller", "Proxy-Cheap"))
            else:
                done(value)
            self.update_buttons()

        self.start_job(work, finish, message)

    def load(self):
        if self.checkout.pending.exists():
            self.status.setText("有待核对的 Proxy-Cheap 订单，请先在官网核对是否已扣款。")
        else:
            self.run(self.checkout.client.plans, self.show_plans, "正在读取 Proxy-Cheap 套餐…")

    def show_plans(self, plans):
        names = {"basic": "基础版", "dedicated": "专用版", "premium": "高级版"}
        pairs = [(names.get(p["label"].casefold(), p["label"]), p["id"]) for p in plans]
        index = next((i for i, item in enumerate(plans) if item["label"].casefold() == "dedicated"), None)
        if index is None:
            pairs.insert(0, ("专用版不可用，请选择套餐", ""))
        populate(self.plan, pairs)
        with QSignalBlocker(self.plan):
            self.plan.setCurrentIndex(index or 0)
        self.setup()

    def setup(self):
        self.options = None
        self.invalidate()
        for box in (self.country, self.region, self.city, self.isp, self.period):
            populate(box, [])
        plan = self.plan.currentData()
        if not plan:
            self.status.setText("未提供专用版，请手动选择可用套餐。")
            return
        self.run(lambda: self.checkout.client.options(plan), self.show_options, "正在读取地区与租期…")

    def show_options(self, options):
        self.options = options
        pairs = [(country_label(c), c) for c in options["countries"]]
        if "US" not in options["countries"]:
            pairs.insert(0, ("美国不可用，请选择国家", ""))
        populate(self.country, pairs)
        with QSignalBlocker(self.country):
            self.country.setCurrentIndex(max(0, self.country.findData("US")))
        self.periods = [(unit, value) for unit, values in options["periods"].items() for value in values]
        populate(self.period, [(rental_period_label(f"{v} {u}"), i) for i, (u, v) in enumerate(self.periods)])
        self.regions()

    def items(self, name):
        return self.options[name].get(self.country.currentData()) or []

    def regions(self):
        populate(self.region, [("不限", "")] + [(r["label"], r["id"]) for r in self.items("regions")])
        self.cities()

    def cities(self):
        region = self.region.currentData()
        populate(self.city, [("不限", "")] + [(c["label"], c["id"]) for c in self.items("cities")
                                            if not region or c.get("region") == region])
        self.isps()

    def isps(self):
        allowed = None
        for field, name in ((self.city, "cities"), (self.region, "regions")):
            if field.currentData():
                allowed = next(r.get("isps", []) for r in self.items(name) if r["id"] == field.currentData())
                break
        populate(self.isp, [("不限", "")] + [(i["label"], i["id"]) for i in self.items("isps")
                                           if allowed is None or i["id"] in allowed])
        self.invalidate()
        if not self.country.currentData():
            self.status.setText("当前套餐未提供美国，请手动选择国家。")

    def order(self):
        return CheapOrder(self.plan.currentData(), self.country.currentData(), self.periods[self.period.currentIndex()],
                          self.quantity.value(), self.region.currentData(), self.city.currentData(),
                          self.isp.currentData(), self.coupon.text().strip(), self.renew.isChecked())

    def price(self):
        self.invalidate()
        order = self.order()
        self.run(lambda: self.checkout.quote(order), self.show_quote, "正在核对优惠和余额…")

    def show_quote(self, quote):
        self.approved = quote
        self.quote_label.setText(f"原价 {quote.original:f}    优惠 {quote.discount:f}    应付 {quote.total:f} USD"
                                 f"\n账户余额 {quote.balance:f}")
        self.status.setText("余额不足。" if quote.balance < quote.total else "提交前将再次核价。")

    def purchase(self):
        quote = self.approved
        if not quote or self.busy or not self.buy.isEnabled() or quote.order != self.order():
            return
        caption = " · ".join(box.currentText() for box in
                           (self.plan, self.country, self.region, self.city, self.isp, self.period))
        renewal = "开启，到期将继续扣费" if quote.order.renew else "关闭"
        if not _confirm(self, "确认 Proxy-Cheap 购买",
                        f"{caption} × {quote.order.quantity}\n自动续费：{renewal}\n"
                        f"本次应付 {quote.total:f} USD（优惠 {quote.discount:f} USD）\n"
                        "按接口示例提交 traffic=1，单位未注明。请核对官网套餐。\n"
                        "下单后可能立即扣款，最终以供应商回执为准。", "确认提交"):
            return
        self.invalidate()
        self.run(lambda: self.checkout.checkout(quote.order, quote), self.complete,
                 "正在复核价格和提交订单，请勿重复下单…", paid=True)

    def complete(self, order_id):
        self.order_id = order_id
        self.accept()

    def unlock(self):
        if _confirm(self, "解除购买暂停", "确认已在 Proxy-Cheap 官网核对订单和余额？解除后允许再次下单。", "已核对"):
            try:
                self.checkout.clear_pending()
            except ProviderError:
                self.status.setText("无法解除暂停，请检查数据目录。")
                return
            self.update_buttons()
            self.load()

    def reject(self):
        if not self.busy:
            super().reject()
