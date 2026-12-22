"""收款：匯入銀行明細、對帳、入帳。

賣家的訂單和平台的訂閱帳單走同一套流程，只差在 ledger（帳本）不同。
"""

from __future__ import annotations

import secrets
import sqlite3
from datetime import timedelta

from . import bankcsv, clock, db, insights, orders, plans
from .orders import OrderError
from .reconcile import Deposit, Match, Receivable, match

PLATFORM = "platform"


def ledger_of(shop_id: int) -> str:
    return f"shop:{shop_id}"


def _receivables(conn: sqlite3.Connection, ledger: str) -> list[Receivable]:
    if ledger == PLATFORM:
        return [Receivable(r["id"], r["amount"], r["last5"], r["code"], str(r["shop_id"]), r["name"])
                for r in db.rows(conn, "SELECT i.*, s.name FROM invoices i JOIN shops s ON s.id=i.shop_id"
                                       " WHERE i.status='open'")]
    shop_id = int(ledger.split(":")[1])
    return [Receivable(r["id"], r["total"] - r["got"], r["last5"], r["code"], str(r["customer_id"]), r["name"])
            for r in db.rows(conn, "SELECT o.*, (SELECT COALESCE(SUM(amount),0) FROM allocations a"
                                   " WHERE a.order_id=o.id) AS got FROM orders o"
                                   " WHERE o.shop_id=? AND o.status='awaiting'", shop_id)]


def _matches(conn: sqlite3.Connection, ledger: str) -> list[tuple[sqlite3.Row, Match]]:
    rows = db.rows(conn, "SELECT * FROM deposits WHERE ledger=? AND state='open' ORDER BY day, id", ledger)
    found = match(_receivables(conn, ledger), [Deposit(r["id"], r["amount"], r["last5"], r["memo"]) for r in rows])
    return list(zip(rows, found))


def import_bank(conn: sqlite3.Connection, ledger: str, data: bytes) -> dict:
    """匯入 → 唯一解自動入帳 → 其餘留在清單給人看。重複匯入同一個檔案不會重複入帳。"""
    book = bankcsv.load(data)
    result = {"new": 0, "repeated": 0, "auto": 0, "amount": 0, "skipped": book.skipped, "outgoing": book.outgoing}
    with db.tx(conn):
        for row in book.rows:
            added = conn.execute(
                "INSERT OR IGNORE INTO deposits (ledger, fingerprint, day, amount, last5, memo, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (ledger, row.fingerprint, row.date, row.amount, row.last5, row.memo[:200], clock.iso())).rowcount
            result["new" if added else "repeated"] += 1
        if ledger != PLATFORM:
            conn.execute("UPDATE shops SET last_import_at=? WHERE id=?", (clock.iso(), int(ledger.split(":")[1])))
        done = run_auto(conn, ledger)
        result["auto"], result["amount"] = len(done), sum(done)
    return result


def run_auto(conn: sqlite3.Connection, ledger: str) -> list[int]:
    done = []
    with db.tx(conn):
        for row, found in _matches(conn, ledger):
            if found.level == "auto" and not row["hold"]:
                settle(conn, ledger, row["id"], list(found.receivable_ids), "auto")
                done.append(row["amount"])
    return done


def settle(conn: sqlite3.Connection, ledger: str, deposit_id: int, targets: list[int], mode: str = "manual") -> None:
    """把一筆錢記到一張或多張單。錢不會憑空變多：分出去的總和不會超過這筆錢。"""
    with db.tx(conn):
        deposit = db.one(conn, "SELECT * FROM deposits WHERE id=? AND ledger=?", deposit_id, ledger)
        if deposit is None or deposit["state"] != "open":
            raise OrderError("這筆錢已經處理過了")
        due = {r.id: r for r in _receivables(conn, ledger)}
        if not targets or len(set(targets)) != len(targets) or any(t not in due for t in targets):
            raise OrderError("找不到待付款的單，可能剛剛已經處理了")
        if ledger == PLATFORM and deposit["amount"] < sum(due[t].amount for t in targets):
            raise OrderError("金額不足，請先跟店家確認")
        left = deposit["amount"]
        for target in targets:
            part = min(left, due[target].amount)
            if part <= 0:
                raise OrderError("這筆錢不夠付這麼多張單")
            left -= part
            column = "invoice_id" if ledger == PLATFORM else "order_id"
            conn.execute(f"INSERT INTO allocations (deposit_id, {column}, amount, mode) VALUES (?,?,?,?)",
                         (deposit_id, target, part, mode))
            if ledger == PLATFORM:
                _activate(conn, target)
            else:
                shop_id = int(ledger.split(":")[1])
                orders.log(conn, shop_id, target, "received", f"{part} 元" + ("（自動對帳）" if mode == "auto" else ""))
                if part == due[target].amount:
                    conn.execute("UPDATE orders SET status='paid', paid_at=?, needs_help=0 WHERE id=?", (clock.iso(), target))
        if left and ledger != PLATFORM:
            orders.log(conn, int(ledger.split(":")[1]), targets[-1], "overpaid", f"客人多付 {left} 元")
        conn.execute("UPDATE deposits SET state='matched' WHERE id=?", (deposit_id,))


def unsettle(conn: sqlite3.Connection, shop_id: int, order_id: int) -> None:
    """按錯了：把錢從這張單拿掉，回到待付款。已出貨的不能動。"""
    with db.tx(conn):
        order = orders.get(conn, shop_id, order_id)
        if order["status"] not in ("awaiting", "paid") or not order["received"]:
            raise OrderError("這張單沒有可以拿掉的款項")
        deposits = [r["deposit_id"] for r in db.rows(
            conn, "SELECT DISTINCT deposit_id FROM allocations WHERE order_id=?", order_id)]
        for deposit_id in deposits:
            shared = db.rows(conn, "SELECT o.id, o.status FROM allocations a JOIN orders o ON o.id=a.order_id"
                                   " WHERE a.deposit_id=?", deposit_id)
            if any(r["status"] not in ("awaiting", "paid") for r in shared):
                raise OrderError("這筆錢同時付了已出貨或已退款的單，不能拿掉")
            conn.execute("DELETE FROM allocations WHERE deposit_id=?", (deposit_id,))
            # 手動記的現金直接作廢；銀行來的錢放回待處理，並標 hold：人改過的，系統不再自動入帳
            source = db.scalar(conn, "SELECT source FROM deposits WHERE id=?", deposit_id)
            conn.execute("UPDATE deposits SET state=?, hold=1 WHERE id=?",
                         ("ignored" if source == "manual" else "open", deposit_id))
            for r in shared:
                conn.execute("UPDATE orders SET status='awaiting', paid_at=NULL WHERE id=?", (r["id"],))
                orders.log(conn, shop_id, r["id"], "unsettled")


def record_cash(conn: sqlite3.Connection, shop_id: int, order_id: int) -> None:
    """現金或其他方式收的錢，也要留一筆紀錄，帳才對得起來。"""
    with db.tx(conn):
        order = orders.get(conn, shop_id, order_id)
        if order["status"] != "awaiting":
            raise OrderError("這張單不是待付款")
        deposit = conn.execute(
            "INSERT INTO deposits (ledger, fingerprint, day, amount, memo, source, created_at) VALUES (?,?,?,?,?,?,?)",
            (ledger_of(shop_id), "manual:" + secrets.token_hex(12), clock.today().isoformat(), order["due"],
             "手動記錄", "manual", clock.iso())).lastrowid
        settle(conn, ledger_of(shop_id), deposit, [order_id], "manual")


def ignore(conn: sqlite3.Connection, ledger: str, deposit_id: int) -> None:
    conn.execute("UPDATE deposits SET state='ignored' WHERE id=? AND ledger=? AND state='open'", (deposit_id, ledger))


def pending(conn: sqlite3.Connection, ledger: str) -> list[dict]:
    """還沒入帳的錢，附上系統的建議。"""
    out = []
    for row, found in _matches(conn, ledger):
        reason = found.reason
        if found.level == "none" and row["last5"] and ledger != PLATFORM:
            paid = db.one(conn, "SELECT code FROM orders WHERE shop_id=? AND last5=? AND total=?"
                                " AND status IN ('paid','shipped') ORDER BY id DESC",
                          int(ledger.split(":")[1]), row["last5"], row["amount"])
            if paid:
                reason = f"{paid['code']} 已付過同樣金額，可能重複匯款，要退錢"
        out.append({**dict(row), "targets": found.receivable_ids, "level": found.level, "reason": reason})
    return out


def to_remind(conn: sqlite3.Connection, shop_id: int) -> list[sqlite3.Row]:
    """該催款的單。已經有一筆錢「可能是他的」就先不催，免得客人明明匯了還被催。"""
    claimed = {t for d in pending(conn, ledger_of(shop_id)) for t in d["targets"]}
    return [r for r in insights.overdue(conn, shop_id) if r["id"] not in claimed]


# ---------------------------------------------------------------- 平台自己的收入

def open_invoice(conn: sqlite3.Connection, shop_id: int, plan_key: str) -> int:
    plan = plans.PLANS.get(plan_key)
    if plan is None:
        raise OrderError("沒有這個方案")
    with db.tx(conn):
        conn.execute("UPDATE invoices SET status='void' WHERE shop_id=? AND status='open'", (shop_id,))
        return conn.execute(
            "INSERT INTO invoices (shop_id, code, plan, days, amount, created_at) VALUES (?,?,?,?,?,?)",
            (shop_id, "HL" + secrets.token_hex(3).upper(), plan.key, plan.days, plan.amount, clock.iso())).lastrowid


def _activate(conn: sqlite3.Connection, invoice_id: int) -> None:
    invoice = db.one(conn, "SELECT * FROM invoices WHERE id=?", invoice_id)
    first = not db.scalar(conn, "SELECT COUNT(*) FROM invoices WHERE shop_id=? AND status='paid'", invoice["shop_id"])
    conn.execute("UPDATE invoices SET status='paid', paid_at=? WHERE id=?", (clock.iso(), invoice_id))
    extend(conn, invoice["shop_id"], invoice["plan"], invoice["days"])
    friend = db.scalar(conn, "SELECT referred_by FROM shops WHERE id=?", invoice["shop_id"])
    if first and friend:  # 推薦成功：雙方各送 30 天，只在第一次付款時給
        extend(conn, invoice["shop_id"], invoice["plan"], plans.REFERRAL_DAYS)
        extend(conn, friend, None, plans.REFERRAL_DAYS)


def extend(conn: sqlite3.Connection, shop_id: int, plan: str | None, days: int) -> None:
    """從「到期日」或「今天」較晚的那天往後加，提早續約不會吃虧。"""
    shop = db.one(conn, "SELECT * FROM shops WHERE id=?", shop_id)
    base = clock.parse(shop["plan_until"]) if plans.is_paid(shop) else clock.now()
    current = shop["plan"] if plans.is_paid(shop) else "gift"
    conn.execute("UPDATE shops SET plan=?, plan_until=? WHERE id=?",
                 (plan or current, clock.iso(base + timedelta(days=days)), shop_id))
