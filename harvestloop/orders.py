"""訂單生命週期：草稿 → 待付款 → 已付款 → 已出貨。

所有會改訂單狀態的動作都在這個檔案，其他地方只能呼叫，不能自己改。
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
from dataclasses import asdict

from . import clock, db, guard, llm, memory, plans
from . import text as T
from .parser import Extraction, Flag, Product, parse, split_messages


class OrderError(ValueError):
    """訊息會直接顯示給賣家看。"""


# ---------------------------------------------------------------- 讀取

def catalog(conn: sqlite3.Connection, shop_id: int, active_only: bool = True) -> list[Product]:
    sql = "SELECT * FROM products WHERE shop_id=?" + (" AND active=1" if active_only else "") + " ORDER BY id"
    return [Product(r["id"], r["name"], r["price"], tuple(a for a in r["aliases"].split("、") if a),
                    r["unit"], r["stock"], r["max_qty"]) for r in db.rows(conn, sql, shop_id)]


def get(conn: sqlite3.Connection, shop_id: int, order_id: int) -> dict:
    row = db.one(conn, "SELECT * FROM orders WHERE id=? AND shop_id=?", order_id, shop_id)
    if row is None:
        raise OrderError("找不到這張單")
    return expand(conn, row)


def expand(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    order = dict(row)
    order["lines"] = [dict(r) for r in db.rows(
        conn, "SELECT * FROM order_items WHERE order_id=? ORDER BY product_id", row["id"])]
    order["items"] = {line["product_id"]: line["qty"] for line in order["lines"]}
    order["flags"] = json.loads(row["flags"])
    order["received"] = db.scalar(
        conn, "SELECT COALESCE(SUM(amount),0) FROM allocations WHERE order_id=?", row["id"])
    order["due"] = max(order["total"] - order["received"], 0)
    order["blocked"] = any(f["level"] == "block" for f in order["flags"])
    return order


def listing(conn: sqlite3.Connection, shop_id: int, *status: str, limit: int = 200) -> list[dict]:
    marks = ",".join("?" * len(status))
    return [expand(conn, r) for r in db.rows(
        conn, f"SELECT * FROM orders WHERE shop_id=? AND status IN ({marks}) ORDER BY id DESC LIMIT ?",
        shop_id, *status, limit)]


def log(conn: sqlite3.Connection, shop_id: int, order_id: int | None, kind: str, detail: str = "") -> None:
    conn.execute("INSERT INTO events (shop_id, order_id, kind, detail, at) VALUES (?,?,?,?,?)",
                 (shop_id, order_id, kind, detail, clock.iso()))


# ---------------------------------------------------------------- 收訊息

def take_messages(conn: sqlite3.Connection, shop_id: int, blob: str, use_ai: bool = True) -> dict[str, int]:
    """賣家貼上一段對話。重複貼同一段不會產生第二張單。"""
    if len(blob) > 60_000:
        raise OrderError("一次最多貼 6 萬字，請分批貼")
    result = {"drafts": 0, "todo": 0, "skipped": 0}
    shop = db.one(conn, "SELECT name FROM shops WHERE id=?", shop_id)
    for raw in split_messages(blob):
        if raw.sender and raw.sender == shop["name"]:
            continue  # 賣家自己講的話
        stamp = raw.stamp or clock.today().isoformat()
        key = hashlib.sha256(f"{raw.sender}|{stamp}|{raw.text}".encode()).hexdigest()[:32]
        result[take_one(conn, shop_id, key, "paste", raw.sender, raw.text, use_ai)] += 1
    return result


def take_one(conn: sqlite3.Connection, shop_id: int, external_id: str, source: str,
             sender: str, body: str, use_ai: bool, image_id: int | None = None, blurry: bool = False) -> str:
    if db.one(conn, "SELECT 1 FROM messages WHERE shop_id=? AND external_id=?", shop_id, external_id):
        return "skipped"
    body = body[:4000]
    products = catalog(conn, shop_id)
    found = parse(body, products, sender, clock.today())
    if use_ai and found.intent in ("order", "question", "other") and (found.flags or found.intent != "order"):
        found = llm.refine(body, products, found)  # 只有規則沒把握時才花錢問 AI；沒設定金鑰就直接跳過
    memory.recall(conn, shop_id, found, sender)
    if image_id:
        found.flag("from_image", "從圖片讀出來的，請對照原圖" + ("。有些字不清楚" if blurry else ""))
    is_order = found.intent == "order"
    with db.tx(conn):
        cursor = conn.execute(
            "INSERT OR IGNORE INTO messages (shop_id, external_id, source, sender, body, intent, last5, status, created_at,"
            " image_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (shop_id, external_id, source, sender, body, found.intent, found.last5,
             "done" if is_order else "todo", clock.iso(), image_id))
        if cursor.rowcount == 0:  # 兩個請求同時進來
            return "skipped"
        if is_order:
            create_draft(conn, shop_id, found, source, sender, cursor.lastrowid)
    return "drafts" if is_order else "todo"


def message_to_draft(conn: sqlite3.Connection, shop_id: int, message_id: int) -> int:
    """賣家覺得這則其實是訂單。"""
    with db.tx(conn):
        row = db.one(conn, "SELECT * FROM messages WHERE id=? AND shop_id=? AND status='todo'", message_id, shop_id)
        if row is None:
            raise OrderError("這則訊息已經處理過了")
        found = parse(row["body"], catalog(conn, shop_id), row["sender"], clock.today())
        found.intent = "order"  # 賣家說是訂單，就當訂單
        memory.recall(conn, shop_id, found, row["sender"])
        conn.execute("UPDATE messages SET status='done' WHERE id=?", (message_id,))
        return create_draft(conn, shop_id, found, row["source"], row["sender"], message_id)


def create_draft(conn: sqlite3.Connection, shop_id: int, found: Extraction, source: str,
                 sender: str = "", message_id: int | None = None, customer_id: int | None = None) -> int:
    with db.tx(conn):
        cursor = conn.execute(
            "INSERT INTO orders (shop_id, customer_id, message_id, token, source, sender, name, phone, address,"
            " delivery, last5, ship_date, note, parser, created_at, unknown, unclear,"
            " keep, date_is) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (shop_id, customer_id, message_id, secrets.token_urlsafe(16), source, sender, found.name,
             T.format_phone(found.phone),
             found.address, found.delivery, found.last5, found.ship_date, found.note, found.parser, clock.iso(),
             json.dumps(found.unknown, ensure_ascii=False),
             json.dumps(found.unclear if any(f.code == "ambiguous" for f in found.flags) else []),
             found.keep, found.date_is))
        order_id = cursor.lastrowid
        _write_items(conn, shop_id, order_id, found.items)
        _reprice(conn, shop_id, order_id, found.flags)
        log(conn, shop_id, order_id, "draft", {"paste": "貼上訊息", "line": "LINE 訊息", "image": "圖片",
                                               "rebuy": "老客人回購", "manual": "手動新增"}.get(source, source))
        return order_id


def _write_items(conn: sqlite3.Connection, shop_id: int, order_id: int, items: dict[int, int]) -> None:
    known = {p.id: p for p in catalog(conn, shop_id)}
    conn.execute("DELETE FROM order_items WHERE order_id=?", (order_id,))
    for pid, qty in items.items():
        if pid in known and qty > 0:
            conn.execute("INSERT INTO order_items VALUES (?,?,?,?,?)",
                         (order_id, pid, known[pid].name, known[pid].price, qty))


def _reprice(conn: sqlite3.Connection, shop_id: int, order_id: int, text_flags: list[Flag]) -> list[Flag]:
    """重新跑第二層檢查並重算金額。text_flags 是「讀訊息時」的疑問，賣家存檔後就算看過了。"""
    order = get(conn, shop_id, order_id)
    shop = db.one(conn, "SELECT shipping_fee, free_over FROM shops WHERE id=?", shop_id)
    known = {p.id: p for p in catalog(conn, shop_id)}
    flags = text_flags + guard.check(order, known, _duplicates(conn, shop_id, order))
    items = {pid: qty for pid, qty in order["items"].items() if pid in known}
    subtotal, shipping, total = guard.total(items, known, order["delivery"], shop["shipping_fee"], shop["free_over"])
    for pid in items:
        conn.execute("UPDATE order_items SET price=?, name=? WHERE order_id=? AND product_id=?",
                     (known[pid].price, known[pid].name, order_id, pid))
    conn.execute("UPDATE orders SET subtotal=?, shipping=?, total=?, flags=? WHERE id=?",
                 (subtotal, shipping, total, json.dumps([asdict(f) for f in flags], ensure_ascii=False), order_id))
    return flags


def _duplicates(conn: sqlite3.Connection, shop_id: int, order: dict) -> int:
    if not order["phone"]:
        return 0
    same = db.rows(conn, "SELECT id FROM orders WHERE shop_id=? AND phone=? AND id<>? AND created_at>=?"
                         " AND status NOT IN ('cancelled','refunded')",
                   shop_id, order["phone"], order["id"], clock.days_ago(2))
    return sum(get(conn, shop_id, r["id"])["items"] == order["items"] for r in same)


# ---------------------------------------------------------------- 賣家動作

MUST_RESOLVE = ("ambiguous", "same_as_before", "everything", "multi_recipient")  # 沒講清楚，不能直接確認
FIELDS = ("name", "phone", "address", "delivery", "last5", "ship_date", "note", "keep", "date_is")
KEEPS = ("", "冷藏", "冷凍", "常溫")


def update(conn: sqlite3.Connection, shop_id: int, order_id: int, items: dict[int, int], **fields: str) -> dict:
    with db.tx(conn):
        order = get(conn, shop_id, order_id)
        if order["status"] != "draft":
            raise OrderError("已成立的訂單不能改品項，請取消後重開")
        clean = {k: str(fields.get(k, order[k])).strip()[:200] for k in FIELDS}
        clean["phone"] = T.format_phone(clean["phone"])
        clean["last5"] = T.digits(clean["last5"])[-5:]
        if clean["delivery"] not in ("home", "pickup"):
            raise OrderError("取貨方式不正確")
        if clean["ship_date"] and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", clean["ship_date"]):
            raise OrderError("日期格式不正確")
        if clean["keep"] not in KEEPS or clean["date_is"] not in ("", "寄", "到"):
            raise OrderError("保存方式或日期的選項不正確")
        memory.learn(conn, shop_id, order, items)
        conn.execute("UPDATE orders SET unknown='[]', unclear='[]', needs_help=0 WHERE id=?", (order_id,))
        conn.execute(f"UPDATE orders SET {', '.join(f'{k}=?' for k in FIELDS)} WHERE id=?",
                     (*clean.values(), order_id))
        _write_items(conn, shop_id, order_id, items)
        _reprice(conn, shop_id, order_id, [])
        log(conn, shop_id, order_id, "edited")
        return get(conn, shop_id, order_id)


def confirm(conn: sqlite3.Connection, shop_id: int, order_id: int) -> dict:
    """第三層把關：只有賣家按下確認，訂單才成立、才扣庫存、才有編號。"""
    with db.tx(conn):
        order = get(conn, shop_id, order_id)
        if order["status"] != "draft":
            raise OrderError("這張單已經確認過了")
        plans.ensure_quota(conn, shop_id)
        # 讀訊息時留下的 block 要先存檔處理掉；庫存和金額用「現在」的狀態重算
        doubts = [Flag(**f) for f in order["flags"] if f["level"] == "block" and f["code"] in MUST_RESOLVE]
        blocks = [f.text for f in _reprice(conn, shop_id, order_id, doubts) if f.level == "block"]
        if blocks:
            raise OrderError("還不能成立：" + "；".join(blocks))
        for pid, qty in order["items"].items():
            changed = conn.execute(
                "UPDATE products SET stock=stock-? WHERE id=? AND shop_id=? AND stock IS NOT NULL AND stock>=?",
                (qty, pid, shop_id, qty)).rowcount
            if not changed and db.scalar(conn, "SELECT stock FROM products WHERE id=?", pid) is not None:
                raise OrderError("庫存不足")
        number = db.scalar(conn, "UPDATE shops SET next_no=next_no+1 WHERE id=? RETURNING next_no-1", shop_id)
        customer_id = _customer(conn, shop_id, order)
        conn.execute("UPDATE orders SET status='awaiting', code=?, customer_id=?, confirmed_at=?, flags='[]',"
                     " needs_help=0 WHERE id=?",
                     (f"H{number}", customer_id, clock.iso(), order_id))
        log(conn, shop_id, order_id, "confirmed", f"H{number}")
        return get(conn, shop_id, order_id)


def choose(conn: sqlite3.Connection, shop_id: int, order_id: int, product_id: int) -> None:
    """客人只說「巨峰兩盒」時，賣家點選是哪一種。一次解決一個，不影響其他還沒確認的疑問。"""
    with db.tx(conn):
        order = get(conn, shop_id, order_id)
        unclear = json.loads(order["unclear"])
        if order["status"] != "draft" or not unclear or product_id not in unclear[0][0]:
            raise OrderError("這張單已經處理過了")
        items = {**order["items"], product_id: order["items"].get(product_id, 0) + (unclear[0][1] or 1)}
        conn.execute("UPDATE orders SET unclear=? WHERE id=?", (json.dumps(unclear[1:]), order_id))
        _write_items(conn, shop_id, order_id, items)
        # 庫存這類檢查會重跑，這裡只留下「讀訊息時」還沒解決的疑問
        fresh = {f.code for f in guard.check({**order, "items": {}}, {})} | {"stock", "big_qty", "duplicate", "unknown_product"}
        doubts, dropped = [], False
        for f in order["flags"]:
            if f["code"] == "ambiguous" and not dropped:
                dropped = True
            elif f["code"] not in fresh:
                doubts.append(Flag(**f))
        _reprice(conn, shop_id, order_id, doubts)
        log(conn, shop_id, order_id, "edited", "選了規格")


def set_keep(conn: sqlite3.Connection, shop_id: int, order_id: int, keep: str) -> None:
    """客人講得不清楚時，賣家點選冷藏或冷凍。只解決這一個疑問，其他的留著。"""
    with db.tx(conn):
        order = get(conn, shop_id, order_id)
        if order["status"] != "draft" or keep not in KEEPS:
            raise OrderError("這張單已經處理過了")
        rest = json.dumps([f for f in order["flags"] if f["code"] != "keep"], ensure_ascii=False)
        conn.execute("UPDATE orders SET keep=?, flags=? WHERE id=?", (keep, rest, order_id))
        log(conn, shop_id, order_id, "edited", "選了保存方式")


def packing(ready: list[dict]) -> dict[str, int]:
    """這批總共要包什麼。冷藏和冷凍分開算，才不會裝錯箱。"""
    totals: dict[str, int] = {}
    for order in ready:
        for line in order["lines"]:
            name = line["name"] + (f"（{order['keep']}）" if order["keep"] else "")
            totals[name] = totals.get(name, 0) + line["qty"]
    return totals


def reopen(conn: sqlite3.Connection, shop_id: int, order_id: int) -> None:
    """按錯了：把剛接的單退回去。已經收到錢的不行，要先把錢拿掉。"""
    with db.tx(conn):
        order = get(conn, shop_id, order_id)
        if order["status"] != "awaiting" or order["received"]:
            raise OrderError("這張單已經收到錢，不能退回")
        for pid, qty in order["items"].items():
            conn.execute("UPDATE products SET stock=stock+? WHERE id=? AND stock IS NOT NULL", (qty, pid))
        conn.execute("UPDATE orders SET status='draft', code=NULL, confirmed_at=NULL WHERE id=?", (order_id,))
        _reprice(conn, shop_id, order_id, [])
        log(conn, shop_id, order_id, "reopened")


def unship(conn: sqlite3.Connection, shop_id: int, order_id: int) -> None:
    """按錯了：一天內可以把「已寄出」收回。"""
    with db.tx(conn):
        order = get(conn, shop_id, order_id)
        if order["status"] != "shipped" or order["shipped_at"] < clock.days_ago(1):
            raise OrderError("寄出超過一天，不能再改")
        conn.execute("UPDATE orders SET status='paid', shipped_at=NULL, tracking='' WHERE id=?", (order_id,))
        log(conn, shop_id, order_id, "unshipped")


def ask_help(conn: sqlite3.Connection, shop_id: int, order_id: int) -> dict:
    """長輩看不懂，請家人處理。家人存檔或確認後會自動取消這個標記。"""
    with db.tx(conn):
        order = get(conn, shop_id, order_id)
        conn.execute("UPDATE orders SET needs_help=1 WHERE id=?", (order_id,))
        log(conn, shop_id, order_id, "asked_help")
        return order


def _customer(conn: sqlite3.Connection, shop_id: int, order: dict) -> int:
    """同一支電話算同一位客人；沒留電話的自取單各自獨立，不亂合併。"""
    if order["customer_id"]:
        known = db.one(conn, "SELECT phone FROM customers WHERE id=? AND shop_id=?", order["customer_id"], shop_id)
        if known and (known["phone"] or "") == order["phone"]:
            conn.execute("UPDATE customers SET name=?, address=CASE WHEN ?='' THEN address ELSE ? END WHERE id=?",
                         (order["name"], order["address"], order["address"], order["customer_id"]))
            return order["customer_id"]
    return db.scalar(
        conn, "INSERT INTO customers (shop_id, name, phone, address, token, created_at) VALUES (?,?,?,?,?,?)"
              " ON CONFLICT (shop_id, phone) DO UPDATE SET name=excluded.name,"
              " address=CASE WHEN excluded.address='' THEN address ELSE excluded.address END RETURNING id",
        shop_id, order["name"], order["phone"] or None, order["address"], secrets.token_urlsafe(16), clock.iso())


def _close(conn: sqlite3.Connection, shop_id: int, order: dict, status: str, kind: str, restock: bool) -> None:
    if restock:
        for pid, qty in order["items"].items():
            conn.execute("UPDATE products SET stock=stock+? WHERE id=? AND stock IS NOT NULL", (qty, pid))
    conn.execute("UPDATE orders SET status=?, closed_at=? WHERE id=?", (status, clock.iso(), order["id"]))
    log(conn, shop_id, order["id"], kind)


def cancel(conn: sqlite3.Connection, shop_id: int, order_id: int) -> None:
    with db.tx(conn):
        order = get(conn, shop_id, order_id)
        if order["status"] not in ("draft", "awaiting"):
            raise OrderError("已付款的單要用「退款」")
        if order["received"]:
            raise OrderError(f"這張單已收 {order['received']} 元，請先把那筆錢從這張單拿掉")
        _close(conn, shop_id, order, "cancelled", "cancelled", order["status"] == "awaiting")


def refund(conn: sqlite3.Connection, shop_id: int, order_id: int) -> None:
    """只記錄「已經退錢給客人」。系統不會、也不能幫你匯錢出去。"""
    with db.tx(conn):
        order = get(conn, shop_id, order_id)
        if order["status"] != "paid":
            raise OrderError("只有已付款、還沒出貨的單可以退款")
        _close(conn, shop_id, order, "refunded", "refunded", True)


def ship(conn: sqlite3.Connection, shop_id: int, order_id: int, tracking: str = "") -> None:
    with db.tx(conn):
        order = get(conn, shop_id, order_id)
        if order["status"] != "paid":
            raise OrderError("還沒收到錢，不能標記出貨")
        conn.execute("UPDATE orders SET status='shipped', shipped_at=?, tracking=?, needs_help=0 WHERE id=?",
                     (clock.iso(), tracking.strip()[:40], order_id))
        log(conn, shop_id, order_id, "shipped", tracking.strip()[:40])


def remind(conn: sqlite3.Connection, shop_id: int, order_id: int) -> None:
    with db.tx(conn):
        if get(conn, shop_id, order_id)["status"] != "awaiting":
            raise OrderError("這張單不用催款了")
        conn.execute("UPDATE orders SET reminders=reminders+1, reminded_at=? WHERE id=?", (clock.iso(), order_id))
        log(conn, shop_id, order_id, "reminded")


def set_last5(conn: sqlite3.Connection, shop_id: int, order_id: int, last5: str, who: str) -> None:
    number = T.digits(last5)
    if len(number) != 5:
        raise OrderError("請填帳號的最後 5 個數字")
    with db.tx(conn):
        if get(conn, shop_id, order_id)["status"] != "awaiting":
            raise OrderError("這張單不需要回報匯款了")
        conn.execute("UPDATE orders SET last5=? WHERE id=?", (number, order_id))
        log(conn, shop_id, order_id, "last5", who)
