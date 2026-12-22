"""時間集中在這裡拿，測試與模擬才能「快轉」。

資料庫一律存 UTC，畫面與「本月額度」一律用台北時間。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

TAIPEI = timezone(timedelta(hours=8))
_frozen: datetime | None = None


def freeze(moment: datetime | None) -> None:
    """固定現在時間；傳 None 恢復正常。只給測試與模擬用。"""
    global _frozen
    _frozen = moment


def now() -> datetime:
    return _frozen or datetime.now(timezone.utc)


def iso(moment: datetime | None = None) -> str:
    return (moment or now()).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def today() -> date:
    return now().astimezone(TAIPEI).date()


def month_start() -> str:
    """台北時間本月 1 日 00:00，換成 UTC 字串，方便直接跟資料庫比大小。"""
    local = now().astimezone(TAIPEI).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return iso(local)


def days(count: float) -> timedelta:
    return timedelta(days=count)


def days_ago(days: float) -> str:
    return iso(now() - timedelta(days=days))


def local(text: str | None, fmt: str = "%m/%d %H:%M") -> str:
    return parse(text).astimezone(TAIPEI).strftime(fmt) if text else ""
