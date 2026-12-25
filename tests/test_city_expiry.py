from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QSystemTrayIcon
from test_ip2location import db3

from proxy_manager.security.credentials import CredentialStore
from proxy_manager.services.expiry import counts, describe
from proxy_manager.services.geoip import GeoIP
from proxy_manager.services.place_names import CityNames, export_sheet, import_sheet
from proxy_manager.services.sync import SyncService
from proxy_manager.storage.models import Proxy
from proxy_manager.storage.repositories import Repository
from proxy_manager.ui.city_names_dialog import CityNamesDialog
from proxy_manager.ui.main_window import MainWindow
from proxy_manager.ui.proxy_table_model import EXPIRY_COLUMN
from proxy_manager.provider.proxy_cheap import CUSTOM_PROFILE


def test_new_city_saved_translated_restored(qtbot, tmp_path):
    geo = GeoIP(tmp_path)
    file = tmp_path / "sample.bin"
    db3(file, b"Demo City")
    assert geo.import_file(file)
    assert geo.lookup("8.8.8.8").city == "城市暂无中文名"
    geo.flush_names()
    dialog = CityNamesDialog(geo)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.filter.setCurrentIndex(1)
    assert not dialog.table.isRowHidden(0)
    assert dialog.table.item(0, 2).text() == "Demo City"
    dialog.table.item(0, 4).setText("演示市")
    dialog.save()
    assert geo.lookup("8.8.8.8").city == geo.lookup("1.1.1.1").city == "演示市"
    assert geo.lookup("1.1.1.1").custom_city
    geo.close()
    assert "8.8.8.8" not in geo.names.path.read_text(encoding="utf-8")
    reopened = GeoIP(tmp_path)
    assert reopened.lookup("8.8.8.8").city == "演示市"
    reopened.save_names({("US", "California", "Demo City"): ""})
    assert reopened.lookup("8.8.8.8").city == "城市暂无中文名"
    reopened.close()


def test_glossary_not_confused_by_same_city_or_casing(tmp_path):
    names = CityNames(tmp_path)
    names.save({("US", "Florida", "Sunrise"): "示例"})
    assert names.observe("US", " florida ", "SUNRISE") == "示例"
    assert not names.observe("US", "Texas", "Sunrise")
    assert not names.observe("CA", "Florida", "Sunrise")


def test_xlsx_merge_skips_blanks_rejects_duplicate_and_formula(tmp_path):
    from openpyxl import load_workbook
    path = tmp_path / "names.xlsx"
    row = ("US", "California", "Los Angeles", "洛杉矶", "示例")
    export_sheet(path, [row, ("US", "California", "Other", "", "")])
    assert import_sheet(path) == {row[:3]: "示例"}
    export_sheet(path, [row, row])
    with pytest.raises(ValueError):
        import_sheet(path)
    book = load_workbook(path)
    book.active["E3"] = "=1+1"
    book.save(path)
    with pytest.raises(ValueError):
        import_sheet(path)


def test_damaged_file_not_overwritten(tmp_path):
    path = tmp_path / "city-names.json"
    path.write_bytes(b"broken")
    names = CityNames(tmp_path)
    assert names.damaged
    with pytest.raises(ValueError):
        names.save({})
    assert path.read_bytes() == b"broken"


def test_glossary_write_failure_keeps_previous(tmp_path, monkeypatch):
    names = CityNames(tmp_path)
    key = ("US", "California", "Los Angeles")
    names.save({key: "洛杉矶"})
    monkeypatch.setattr("proxy_manager.services.place_names.os.replace", Mock(side_effect=OSError))
    with pytest.raises(OSError):
        names.save({key: "示例"})
    assert names.rows[key] == CityNames(tmp_path).rows[key] == "洛杉矶"


def test_expiry_boundaries():
    now = date(2028, 2, 29)
    rows = [SimpleNamespace(expires_on=now + timedelta(days=n)) for n in [-1, 0, 1, 3, 4, 7, 8]]
    rows.append(SimpleNamespace(expires_on=None))
    assert counts(rows, now) == {"": 8, "week": 5, "soon": 3, "expired": 1}
    assert describe(now, now)[1] == "今天到期"
    assert describe(None, now)[0] is None
    assert describe(rows[-2].expires_on, now)[0] is None


def test_dashboard_filter_daily_notification_and_rollover(database, qtbot, monkeypatch):
    today = date.today()
    with database.sessions.begin() as session:
        for i, day in enumerate([-2, 0, 3, 5, 8]):
            session.add(Proxy(profile_id=CUSTOM_PROFILE, provider_id=str(i), address=f"192.0.2.{i+1}",
                              status="active", expires_on=today + timedelta(days=day)))
    credentials = Mock(spec=CredentialStore)
    credentials.load.return_value = None
    window = MainWindow(Repository(database), credentials, Mock(spec=SyncService))
    qtbot.addWidget(window)
    window.show()
    page = window.proxies
    page.search.setText("no-such-record")
    assert window.dashboard.expiry_buttons["week"].text().endswith("3")
    for mode, ids in [("week", "123"), ("expired", "0"), ("soon", "12")]:
        window.dashboard.expiry_buttons[mode].click()
        assert window.tabs.currentWidget() == page
        assert "".join(r.provider_id for r in page.model.rows) == ids
    assert page.model.index(0, EXPIRY_COLUMN).data(Qt.ItemDataRole.ToolTipRole) == "今天到期"
    assert page.model.index(0, EXPIRY_COLUMN).data(Qt.ItemDataRole.ForegroundRole) is not None
    window.tray = Mock()
    monkeypatch.setattr(QSystemTrayIcon, "supportsMessages", lambda: True)
    monkeypatch.setattr(window, "show_tray", lambda: True)
    window.general_settings.expiry_notify.setChecked(False)
    window.check_reminders()
    window.tray.showMessage.assert_not_called()
    window.general_settings.expiry_notify.setChecked(True)
    window.check_reminders()
    window.check_reminders()
    window.tray.showMessage.assert_called_once()
    assert "192.0.2" not in str(window.tray.showMessage.call_args)
    tomorrow = SimpleNamespace(today=lambda: today + timedelta(days=1))
    monkeypatch.setattr("proxy_manager.ui.main_window.date", tomorrow)
    monkeypatch.setattr("proxy_manager.ui.pages.proxies.date", tomorrow)
    window.check_reminders()
    assert window.tray.showMessage.call_count == 2
    assert [row.provider_id for row in page.model.rows] == ["2"]
    window.request_exit()

def test_glossary_editor_applies_to_same_city_and_search(database, qtbot, tmp_path):
    from PySide6.QtWidgets import QLineEdit
    with database.sessions.begin() as session:
        for i in (1, 2):
            session.add(Proxy(profile_id=CUSTOM_PROFILE, provider_id=str(i),
                              address=f"8.8.8.{i}", status="active"))
    credentials = Mock(spec=CredentialStore)
    credentials.load.return_value = None
    window = MainWindow(Repository(database), credentials, Mock(spec=SyncService))
    qtbot.addWidget(window)
    path = tmp_path / "db.bin"
    db3(path, b"Los Angeles")
    assert window.geo.import_file(path)
    window.refresh_geo()
    page = window.proxies
    assert page.model.index(0, 4).data() == "洛杉矶"
    dialog = CityNamesDialog(window.geo, window)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.table.editItem(dialog.table.item(0, 4))
    editor = dialog.table.findChild(QLineEdit)
    assert editor is not None
    editor.setText("洛城")
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: dialog.table.item(0, 4).text() == "洛城")
    dialog.save()
    window.refresh_geo()
    page.search.setText("洛城")
    assert page.model.rowCount() == 2
    assert page.model.index(1, 4).data() == "洛城"
    assert not page.model.index(1, 4).data(Qt.ItemDataRole.EditRole)
    window.request_exit()
