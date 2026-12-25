"""Calendar-day reminders using the dates shown in the ISP inventory."""
from datetime import date

FILTERS = (("", "全部到期日"), ("week", "7 天内到期"), ("soon", "3 天内到期"), ("expired", "已过期"))
COLORS = {"week": "#a35303", "soon": "#c52438", "expired": "#717584"}


def days_left(expires, today):
    return (expires - today).days if expires is not None else None


def matches(days, mode):
    if not mode:
        return True
    if days is None:
        return False
    if mode == "expired":
        return days < 0
    return 0 <= days <= {"week": 7, "soon": 3}[mode]


def describe(expires, today=None):
    days = days_left(expires, today or date.today())
    if days is None:
        return None, "未提供到期日"
    if days < 0:
        return COLORS["expired"], f"已过期 {-days} 天"
    if days == 0:
        return COLORS["soon"], "今天到期"
    color = COLORS["soon"] if days <= 3 else COLORS["week"] if days <= 7 else None
    return color, f"还有 {days} 天到期"


def counts(rows, today):
    days = [days_left(row.expires_on, today) for row in rows]
    return {mode: sum(matches(d, mode) for d in days) for mode, _ in FILTERS}
