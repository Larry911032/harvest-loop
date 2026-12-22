"""記憶：認得老客人，也慢慢學會這家店的客人怎麼說話。

兩種記憶都只用這家店自己的資料，而且都會留下提醒，由賣家確認。
"""

from __future__ import annotations

import json
import sqlite3

from . import clock, db
from .parser import Extraction

LEARN_AFTER = 2  # 同樣的講法改過兩次，才問賣家要不要記住


def _customer(conn: sqlite3.Connection, shop_id: int, phone: str, sender: str) -> sqlite3.Row | None:
    """先用電話認；沒有電話時，LINE 名稱只對應到一位客人才敢認。"""
    if phone:
        return db.one(conn, "SELECT * FROM customers WHERE shop_id=? AND phone=?", shop_id, phone)
    if not sender:
        return None
    found = db.rows(conn, "SELECT DISTINCT c.* FROM customers c JOIN orders o ON o.customer_id=c.id"
                          " WHERE o.shop_id=? AND o.sender=? AND o.status IN ('awaiting','paid','shipped')", shop_id, sender)
    return found[0] if len(found) == 1 else None


def recall(conn: sqlite3.Connection, shop_id: int, found: Extraction, sender: str) -> None:
    """用以前的訂單補上「跟上次一樣」「巨峰兩盒」「寄老地方」這種只有老客人會講的話。"""
    if found.intent != "order":
        return
    person = _customer(conn, shop_id, found.phone, sender)
    if person is None:
        return
    past = db.rows(conn, "SELECT * FROM orders WHERE customer_id=? AND status IN ('awaiting','paid','shipped')"
                         " ORDER BY confirmed_at DESC, id DESC", person["id"])
    if not past:
        return
    active = {r["id"]: r["name"] for r in db.rows(conn, "SELECT id, name FROM products WHERE shop_id=? AND active=1", shop_id)}
    codes = {f.code for f in found.flags}

    if "same_as_before" in codes and not found.items:
        last = db.rows(conn, "SELECT product_id, qty FROM order_items WHERE order_id=?", past[0]["id"])
        found.items = {r["product_id"]: r["qty"] for r in last if r["product_id"] in active}
        if found.items:
            found.keep = found.keep or past[0]["keep"]
            found.flags = [f for f in found.flags if f.code != "same_as_before"]
            day = clock.local(past[0]["confirmed_at"], "%m/%d")
            found.flag("from_history", f"依照 {day} 的 {past[0]['code']} 帶入，請確認")

    bought = {r["product_id"] for r in db.rows(
        conn, "SELECT DISTINCT i.product_id FROM order_items i JOIN orders o ON o.id=i.order_id"
              " WHERE o.customer_id=? AND o.status IN ('awaiting','paid','shipped')", person["id"])}
    usual = [[p for p in products if p in bought and p in active] for products, _ in found.unclear]
    if found.unclear and all(len(u) == 1 for u in usual):
        for (_, qty), (pid,) in zip(found.unclear, usual):
            found.items[pid] = found.items.get(pid, 0) + (qty or 1)
        found.flags = [f for f in found.flags if f.code != "ambiguous"]
        names = "、".join(dict.fromkeys(active[u[0]] for u in usual))
        found.flag("from_history", f"沒講規格，他以前都買{names}，先當成這個")

    if "name_from_sender" in codes or not found.name:
        found.name = person["name"]
        found.flags = [f for f in found.flags if f.code != "name_from_sender"]
        found.flag("known_customer", f"認出是老客人{person['name']}")
    if not found.phone and person["phone"]:
        found.phone = person["phone"]
    if found.delivery == "home" and not found.address and person["address"]:
        found.address = person["address"]
        found.flag("old_address", "沒寫地址，先用上次的")


# ---------------------------------------------------------------- 學新講法

def learn(conn: sqlite3.Connection, shop_id: int, order: dict, items: dict[int, int]) -> None:
    """賣家把看不懂的單改對時，順便記下「客人說的那個詞」對應哪個商品。"""
    for word, qty in json.loads(order["unknown"]):
        added = [pid for pid, n in items.items() if n == qty and pid not in order["items"]]
        if len(added) == 1:
            conn.execute("INSERT INTO lessons (shop_id, word, product_id) VALUES (?,?,?)"
                         " ON CONFLICT DO UPDATE SET times=times+1", (shop_id, word, added[0]))


def suggestions(conn: sqlite3.Connection, shop_id: int) -> list[sqlite3.Row]:
    """同一個詞如果有時指 A、有時指 B，就不建議，免得教壞系統。"""
    return db.rows(conn, "SELECT l.*, p.name FROM lessons l JOIN products p ON p.id=l.product_id AND p.active=1"
                         " WHERE l.shop_id=? AND l.state='new' AND l.times>=? AND NOT EXISTS (SELECT 1 FROM lessons x"
                         " WHERE x.shop_id=l.shop_id AND x.word=l.word AND x.product_id<>l.product_id)"
                         " ORDER BY l.times DESC", shop_id, LEARN_AFTER)


def decide(conn: sqlite3.Connection, shop_id: int, word: str, product_id: int, accept: bool) -> None:
    with db.tx(conn):
        changed = conn.execute("UPDATE lessons SET state=? WHERE shop_id=? AND word=? AND product_id=? AND state='new'",
                               ("accepted" if accept else "rejected", shop_id, word, product_id)).rowcount
        if changed and accept:
            old = db.scalar(conn, "SELECT aliases FROM products WHERE id=? AND shop_id=?", product_id, shop_id)
            words = [w for w in old.split("、") if w]
            if word not in words:
                conn.execute("UPDATE products SET aliases=? WHERE id=?", ("、".join([*words, word]), product_id))
