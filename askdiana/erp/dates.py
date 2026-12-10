from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from . import constants as C


def date_token(value: Any, today: date) -> Any:
    """'@today', '@today+7', '@today-30', '@month_start', '@year_start' as YYYY-MM-DD; anything else unchanged."""
    match = C.DATE_TOKEN_RE.match(value) if isinstance(value, str) else None
    if not match:
        return value
    if match["today"]:
        return (today + timedelta(days=int(match["days"] or 0))).isoformat()
    return today.replace(day=1).isoformat() if match["start"] == "month" else today.replace(month=1, day=1).isoformat()
