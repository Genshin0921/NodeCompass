import re

from babel import Locale
from babel.core import get_global

COUNTRIES_ZH = Locale("zh", script="Hans").territories
COUNTRIES_EN = {
    name.casefold(): code for code, name in Locale("en").territories.items() if len(code) == 2
}
STATUS_LABELS = {
    "pending": "分配中",
    "active": "活跃",
    "system_error": "系统错误",
    "ending": "即将到期",
    "expired": "已到期",
}


def natural_key(name: str):
    return tuple(int(part) if index % 2 else part
                 for index, part in enumerate(re.split(r"([0-9]+)", name.casefold())))


def country_label(value: str | None) -> str:
    if not value:
        return ""
    name = value.strip()
    code = COUNTRIES_EN.get(name.casefold(), name.upper())
    if code not in COUNTRIES_ZH:
        aliases = get_global("territory_aliases").get(code, ())
        if len(aliases) == 1:
            code = aliases[0]
    return COUNTRIES_ZH.get(code, name)


def purchase_country_label(code: str, name: str = "") -> str:
    for value in (code, name):
        value = value.strip()
        translated = country_label(value)
        if translated != value or re.search(r"[\u3400-\u9fff]", translated):
            return translated
    return f"供应商国家代码 {code}"


_PERIOD_UNITS = {
    "h": "小时", "hour": "小时", "d": "天", "day": "天", "w": "周", "week": "周",
    "m": "个月", "mo": "个月", "month": "个月", "y": "年", "year": "年",
}


def rental_period_label(code: str, name: str = "") -> str:
    for value in (code, name):
        match = re.fullmatch(r"([1-9][0-9]{0,3})[\s-]*(hour|day|week|month|year|mo|[hdwmy])s?",
                             value.strip(), flags=re.IGNORECASE)
        if match:
            count, unit = match.groups()
            return count + _PERIOD_UNITS[unit.lower()]
    if re.search(r"[\u3400-\u9fff]", name):
        return name
    return f"供应商租期代码 {code}"


def status_label(value: str | None) -> str:
    if not value:
        return ""
    key = "_".join(value.casefold().replace("_", " ").replace("-", " ").split())
    return STATUS_LABELS.get(key, value)
