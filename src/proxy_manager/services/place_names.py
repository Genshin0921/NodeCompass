"""Local city glossary. No addresses, proxy identifiers or credentials."""
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

from .geo_names_zh import has_han

COLUMNS = ("国家代码", "州/省原名", "城市原名", "内置译名", "自定义译名")
LIMIT = 10000


def entry(code, region, city, label):
    if not all(isinstance(v, str) and len(v) <= 256 and v.isprintable() for v in (code, region, city, label)):
        raise ValueError("invalid text")
    code, region, city, label = code.strip().upper(), region.strip(), city.strip(), label.strip()
    if not re.fullmatch("[A-Z]{2}", code) or not city or city == "-":
        raise ValueError("invalid place")
    if label and (not has_han(label) or len(label) > 80 or any(ch in label for ch in "<>")):
        raise ValueError("invalid translation")
    return (code, region, city), label


def identity(key):
    return tuple(v.casefold() for v in key)


def atomic_write(path, writer):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        stage = Path(temp.name)
    try:
        writer(stage)
        os.replace(stage, path)
    finally:
        stage.unlink(missing_ok=True)


class CityNames:
    def __init__(self, directory):
        self.path = Path(directory) / "city-names.json"
        self.rows = {}
        self.keys = {}
        self.dirty = self.damaged = False
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, list) or len(data) > LIMIT:
                raise ValueError()
            for row in data:
                if not isinstance(row, list) or len(row) != 4:
                    raise ValueError()
                key, label = entry(*row)
                if identity(key) in self.keys:
                    raise ValueError()
                self.rows[key] = label
                self.keys[identity(key)] = key
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RecursionError):
            self.rows.clear()
            self.keys.clear()
            self.damaged = True

    def observe(self, code, region, city):
        try:
            key, _ = entry(code, region, city, "")
        except ValueError:
            return ""
        idx = identity(key)
        if idx in self.keys:
            return self.rows[self.keys[idx]]
        if not self.damaged and len(self.rows) < LIMIT:
            self.keys[idx] = key
            self.rows[key] = ""
            self.dirty = True
        return ""

    def save(self, changes):
        if self.damaged:
            raise ValueError("unreadable glossary")
        merged = self.rows.copy()
        keys = self.keys.copy()
        for original, value in changes.items():
            key, label = entry(*original, value)
            merged[keys.setdefault(identity(key), key)] = label
        if len(merged) > LIMIT:
            raise ValueError("too many entries")
        data = [[*key, value] for key, value in merged.items()]
        atomic_write(self.path, lambda file: file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8"))
        self.rows, self.keys, self.dirty = merged, keys, False


def export_sheet(path, rows):
    from openpyxl import Workbook
    book = Workbook()
    sheet = book.active
    sheet.title = "中文地名"
    sheet.freeze_panes = "A2"
    sheet.append(COLUMNS)
    for col, width in zip("ABCDE", (14, 28, 30, 24, 24)):
        sheet.column_dimensions[col].width = width
    for i, row in enumerate(rows, 2):
        for j, text in enumerate(row, 1):
            cell = sheet.cell(i, j, text)
            cell.data_type = "s"
    atomic_write(path, book.save)


def import_sheet(path):
    from openpyxl import load_workbook
    with ZipFile(path) as archive:
        if sum(i.file_size for i in archive.infolist()) > 16 * 1024**2:
            raise ValueError("large file")
    book = load_workbook(path, read_only=True, keep_links=False)
    try:
        sheet = book.worksheets[0]
        sheet.reset_dimensions()
        rows = sheet.iter_rows(max_col=5, max_row=LIMIT + 2)
        if tuple(c.value for c in next(rows)) != COLUMNS:
            raise ValueError("wrong header")
        result = {}
        seen = set()
        for n, cells in enumerate(rows, 1):
            if n > LIMIT or any(c.data_type in ("f", "e") for c in cells):
                raise ValueError("invalid row")
            code, region, city, _, value = ("" if c.value is None else c.value for c in cells)
            if value == "":
                continue
            key, label = entry(code, region, city, value)
            if not label or identity(key) in seen:
                raise ValueError("invalid or duplicate translation")
            seen.add(identity(key))
            result[key] = label
        return result
    finally:
        book.close()
