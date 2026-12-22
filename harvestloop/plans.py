"""方案與額度。改價格只要改這裡。"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass

from . import clock, db

FREE_ORDERS = 30  # 免費版每月可成立的訂單數
TRIAL_DAYS = 14
REFERRAL_DAYS = 30


@dataclass(frozen=True)
class Plan:
    key: str
    name: str
    amount: int
    days: int
    pitch: str

    @property
    def monthly(self) -> int:
        return round(self.amount / self.days * 30)


PLANS = {p.key: p for p in (
    Plan("month", "月租", 799, 30, "先試一個月"),
    Plan("season", "產季", 1990, 90, "只在賣的時候付錢"),
    Plan("year", "全年", 6990, 365, "每個月都有出貨"),
)}


class QuotaExceeded(ValueError):
    pass


def is_paid(shop: sqlite3.Row) -> bool:
    return bool(shop["plan"] != "free" and shop["plan_until"] and shop["plan_until"] > clock.iso())


def used(conn: sqlite3.Connection, shop_id: int) -> int:
    return db.scalar(conn, "SELECT COUNT(*) FROM orders WHERE shop_id=? AND confirmed_at>=?",
                     shop_id, clock.month_start())


def ensure_quota(conn: sqlite3.Connection, shop_id: int) -> None:
    shop = db.one(conn, "SELECT * FROM shops WHERE id=?", shop_id)
    if not is_paid(shop) and used(conn, shop_id) >= FREE_ORDERS:
        raise QuotaExceeded(f"免費版每月 {FREE_ORDERS} 張單已用完。草稿都還在，升級後就能繼續確認。")


def platform_bank() -> dict[str, str]:
    """站長自己的收款帳號。沒設定時升級頁會顯示「尚未開放付款」，不會收錯錢。"""
    return {"name": os.getenv("PLATFORM_BANK_NAME", ""), "account": os.getenv("PLATFORM_BANK_ACCOUNT", "")}
