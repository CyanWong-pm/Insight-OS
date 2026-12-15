from __future__ import annotations

from datetime import datetime, timedelta, timezone


def get_date_range(days: int = 30) -> tuple[str, str]:
    today = datetime.now(timezone.utc).date()
    return (today - timedelta(days=days)).isoformat(), today.isoformat()


def parse_date(date_str: str | None) -> datetime | None:
    if not date_str:
        return None
    try:
        return datetime.fromtimestamp(float(date_str), tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        pass
    for fmt in (
        "%Y-%m-%d",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S.%f%z",
    ):
        try:
            dt = datetime.strptime(date_str, fmt)
            return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(date_str.replace("Z", "+00:00"))
    except ValueError:
        return None


def timestamp_to_date(ts: float | int | str | None) -> str | None:
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).date().isoformat()
    except (TypeError, ValueError, OSError):
        return None


def get_date_confidence(date_str: str | None, from_date: str, to_date: str) -> str:
    if not date_str:
        return "low"
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d").date()
        start = datetime.strptime(from_date, "%Y-%m-%d").date()
        end = datetime.strptime(to_date, "%Y-%m-%d").date()
    except ValueError:
        return "low"
    return "high" if start <= dt <= end else "low"


def days_ago(date_str: str | None) -> int | None:
    if not date_str:
        return None
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return None
    return (datetime.now(timezone.utc).date() - dt).days


def recency_score(date_str: str | None, max_days: int = 30) -> int:
    age = days_ago(date_str)
    if age is None:
        return 0
    if age < 0:
        return 100
    if age >= max_days:
        return 0
    return int(100 * (1 - age / max_days))
