"""數字：閉環每一站卡了多少錢、這個月系統幫了多少忙、誰該回購。"""

from __future__ import annotations

import csv
import io
import sqlite3

from . import clock, db, plans
from . import text as T

MINUTES_PER_ORDER = 3  # 手動抄一張單的時間，假設值，畫面上會註明
REMIND_AFTER_DAYS = 2
REBUY_AFTER_DAYS = 21
REINVITE_AFTER_DAYS = 30


def loop(conn: sqlite3.Connection, shop_id: int) -> dict[str, dict]:
    """五站各自的件數與金額，後台導覽列直接用這個。"""
    def pair(sql: str, *args) -> dict:
        count, amount = conn.execute(sql, args).fetchone()
        return {"count": count, "amount": amount or 0}

    out = {
        "inbox": pair("SELECT COUNT(*), SUM(total) FROM orders WHERE shop_id=? AND status='draft'", shop_id),
        "money": pair("SELECT COUNT(*), SUM(total-(SELECT COALESCE(SUM(amount),0) FROM allocations a"
                      " WHERE a.order_id=orders.id)) FROM orders WHERE shop_id=? AND status='awaiting'", shop_id),
        "ship": pair("SELECT COUNT(*), SUM(total) FROM orders WHERE shop_id=? AND status='paid'", shop_id),
    }
    out["inbox"]["count"] += db.scalar(
        conn, "SELECT COUNT(*) FROM messages WHERE shop_id=? AND status='todo'", shop_id)
    people = rebuy_candidates(conn, shop_id)
    out["rebuy"] = {"count": len(people), "amount": sum(p["last_total"] for p in people)}
    return out


def overdue(conn: sqlite3.Connection, shop_id: int) -> list[sqlite3.Row]:
    """成立超過兩天沒付，而且兩天內沒催過。"""
    line = clock.days_ago(REMIND_AFTER_DAYS)
    return db.rows(conn, "SELECT * FROM orders WHERE shop_id=? AND status='awaiting' AND confirmed_at<=?"
                         " AND (reminded_at IS NULL OR reminded_at<=?) ORDER BY confirmed_at", shop_id, line, line)


def rebuy_candidates(conn: sqlite3.Connection, shop_id: int) -> list[sqlite3.Row]:
    """上次出貨滿三週、手上沒有進行中的單、沒說過不要打擾、一個月內沒邀過的客人。"""
    return db.rows(conn, """
        SELECT c.*, COUNT(o.id) AS times, MAX(o.shipped_at) AS last_at, SUM(o.total) AS spent,
               (SELECT total FROM orders x WHERE x.customer_id=c.id AND x.status='shipped'
                ORDER BY shipped_at DESC, id DESC LIMIT 1) AS last_total
        FROM customers c JOIN orders o ON o.customer_id=c.id AND o.status='shipped'
        WHERE c.shop_id=? AND c.opt_out=0 AND (c.invited_at IS NULL OR c.invited_at<=?)
          AND NOT EXISTS (SELECT 1 FROM orders y WHERE y.customer_id=c.id AND y.status IN ('draft','awaiting','paid'))
        GROUP BY c.id HAVING last_at<=? ORDER BY spent DESC""",
                   shop_id, clock.days_ago(REINVITE_AFTER_DAYS), clock.days_ago(REBUY_AFTER_DAYS))


def month(conn: sqlite3.Connection, shop_id: int) -> dict:
    """本月成績單。「催過才付」只代表先後順序，不宣稱是因為催了才付。"""
    since = clock.month_start()
    done = "shop_id=? AND paid_at>=? AND status IN ('paid','shipped')"
    received, count = conn.execute(f"SELECT COALESCE(SUM(total),0), COUNT(*) FROM orders WHERE {done}",
                                   (shop_id, since)).fetchone()
    confirmed = plans.used(conn, shop_id)
    matched = db.scalar(conn, "SELECT COUNT(*) FROM allocations a JOIN orders o ON o.id=a.order_id"
                              " WHERE o.shop_id=? AND o.paid_at>=?", shop_id, since)
    auto = db.scalar(conn, "SELECT COUNT(*) FROM allocations a JOIN orders o ON o.id=a.order_id"
                           " WHERE o.shop_id=? AND o.paid_at>=? AND a.mode='auto'", shop_id, since)
    return {
        "received": received, "paid_orders": count, "confirmed": confirmed,
        "after_reminder": db.scalar(conn, f"SELECT COALESCE(SUM(total),0) FROM orders WHERE {done} AND reminders>0",
                                    shop_id, since),
        "rebuy": db.scalar(conn, f"SELECT COALESCE(SUM(total),0) FROM orders WHERE {done} AND source='rebuy'",
                           shop_id, since),
        "auto_rate": round(auto / matched * 100) if matched else None,
        "hours": round(confirmed * MINUTES_PER_ORDER / 60, 1),
    }


def platform(conn: sqlite3.Connection) -> dict:
    """站長看的數字：多少店註冊、真的用了、付錢了。"""
    paid = db.rows(conn, "SELECT s.id, i.amount, i.days FROM shops s JOIN invoices i ON i.id="
                         "(SELECT id FROM invoices WHERE shop_id=s.id AND status='paid'"
                         " ORDER BY paid_at DESC, id DESC LIMIT 1)"
                         " WHERE s.plan_until>? AND s.is_admin=0", clock.iso())
    ever = "SELECT COUNT(DISTINCT shop_id) FROM"
    return {
        "shops": db.scalar(conn, "SELECT COUNT(*) FROM shops WHERE is_admin=0"),
        "used": db.scalar(conn, f"{ever} orders WHERE confirmed_at IS NOT NULL"),
        "collected": db.scalar(conn, f"{ever} orders WHERE paid_at IS NOT NULL"),
        "paid_ever": db.scalar(conn, f"{ever} invoices WHERE status='paid'"),
        "paying": len(paid),
        "mrr": round(sum(r["amount"] / r["days"] * 30 for r in paid)),
        "revenue": db.scalar(conn, "SELECT COALESCE(SUM(amount),0) FROM invoices WHERE status='paid'"),
        "gmv": db.scalar(conn, "SELECT COALESCE(SUM(total),0) FROM orders WHERE status IN ('paid','shipped')"),
    }


def _safe(cell: object) -> str:
    """試算表會把 = + - @ 開頭的內容當公式執行，客人填的文字要先擋掉。"""
    value = str(cell)
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def shipping_csv(orders: list[dict]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["訂單編號", "收件人", "電話", "地址", "內容物", "總件數", "保存", "指定日期", "備註"])
    for o in orders:
        writer.writerow([_safe(c) for c in (
            o["code"], o["name"], o["phone"], o["address"] if o["delivery"] == "home" else "自取",
            "、".join(f"{line['name']}×{line['qty']}" for line in o["lines"]),
            sum(line["qty"] for line in o["lines"]), o["keep"], T.day_label(o), o["note"])])
    return out.getvalue().encode("utf-8-sig")  # 有 BOM，Excel 打開才不會亂碼
