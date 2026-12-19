from datetime import date
from typing import Iterable


def _month_index(value: str) -> int:
    year, month = value.split("-")
    return int(year) * 12 + int(month) - 1


def total_experience_months(roles: Iterable[object], *, as_of: date | None = None) -> int:
    """Count the union of known role date ranges so overlaps are not double-counted."""
    today = as_of or date.today()
    current_month = f"{today.year:04d}-{today.month:02d}"
    intervals: list[tuple[int, int]] = []

    for role in roles:
        start = getattr(role, "start_date", None)
        end = getattr(role, "end_date", None)
        is_current = getattr(role, "is_current", False)
        if not start or (not end and not is_current):
            continue
        start_index = _month_index(start)
        end_index = _month_index(end or current_month)
        if end_index >= start_index:
            intervals.append((start_index, end_index))

    if not intervals:
        return 0

    intervals.sort()
    total = 0
    active_start, active_end = intervals[0]
    for start, end in intervals[1:]:
        if start <= active_end + 1:
            active_end = max(active_end, end)
        else:
            total += active_end - active_start + 1
            active_start, active_end = start, end
    return total + active_end - active_start + 1
