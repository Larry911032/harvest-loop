"""客人傳來的圖片：對話截圖變成草稿，轉帳截圖拿去跟銀行明細比對。

最重要的一條規則：**截圖永遠不會讓訂單變成已付款**。截圖可以造假，只有銀行明細才算數。
"""

from __future__ import annotations

import sqlite3

from . import clock, db, money, orders, vision
from . import text as T

KEEP_DAYS = 30  # 圖片保留天數，之後自動刪除
BANK_GRACE_DAYS = 1  # 跨行可能隔天才入帳，匯入的明細要晚於這個時間才能說「沒進帳」


def take_image(conn: sqlite3.Connection, shop_id: int, data: bytes, use_ai: bool = True) -> dict[str, int]:
    result = {"drafts": 0, "todo": 0, "skipped": 0, "slips": 0}
    jpeg, fingerprint = vision.clean(data)
    picture = vision.read(jpeg)  # 最花時間的一步，放在資料庫交易外面
    if picture.kind == "empty":
        raise vision.ImageError("圖片裡找不到文字，請換一張清楚一點的")
    conn.execute("DELETE FROM images WHERE created_at<?", (clock.days_ago(KEEP_DAYS),))
    conn.execute("INSERT OR IGNORE INTO images (shop_id, fingerprint, jpeg, created_at) VALUES (?,?,?,?)",
                 (shop_id, fingerprint, jpeg, clock.iso()))
    image_id = db.scalar(conn, "SELECT id FROM images WHERE shop_id=? AND fingerprint=?", shop_id, fingerprint)

    if picture.slip:
        s = picture.slip
        conn.execute("INSERT INTO claims (shop_id, image_id, fingerprint, amount, last5, to_last5, day, serial, failed,"
                     " created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (shop_id, image_id, fingerprint, s.amount, s.last5, s.to_last5, s.day, s.serial, int(s.failed),
                      clock.iso()))
        result["slips"] = 1
        return result
    if not picture.messages:
        raise vision.ImageError("看得到字，但分不出是誰說的話。請截客人的對話畫面，或直接貼文字")
    for i, message in enumerate(picture.messages):
        kind = orders.take_one(conn, shop_id, f"img:{fingerprint}:{i}", "image", message.sender, message.text, use_ai,
                               image_id=image_id, blurry=picture.unsure)
        result[kind] += 1
    return result


def judge(conn: sqlite3.Connection, shop: sqlite3.Row, claim: sqlite3.Row) -> tuple[str, str]:
    """回傳（等級, 說明）。bad 紅色警告、wait 等銀行、good 錢真的到了。"""
    if claim["failed"]:
        return "bad", "截圖上寫的是失敗、預約或處理中，錢還沒匯出"
    mine = T.digits(shop["bank_account"])[-5:]
    if claim["to_last5"] and len(mine) == 5 and claim["to_last5"] != mine:
        return "bad", f"收款帳號尾數是 {claim['to_last5']}，不是你的 {mine}"
    earlier = db.one(conn, "SELECT created_at FROM claims WHERE shop_id=? AND id<? AND (fingerprint=?"
                           " OR (length(serial)>=6 AND serial=?) OR (last5<>'' AND day<>'' AND serial='' AND last5=?"
                           " AND day=? AND amount=?)) ORDER BY id", shop["id"], claim["id"], claim["fingerprint"],
                     claim["serial"], claim["last5"], claim["day"], claim["amount"])
    if earlier:
        return "bad", f"跟 {clock.local(earlier['created_at'])} 收到的是同一筆，可能重複使用"
    if claim["order_id"]:
        order = orders.get(conn, shop["id"], claim["order_id"])
        if order["status"] in ("paid", "shipped"):
            return "good", f"{order['code']} 的錢已經進帳"
    if claim["last5"] and db.one(conn, "SELECT 1 FROM deposits WHERE ledger=? AND amount=? AND last5=? AND day>=?",
                                 money.ledger_of(shop["id"]), claim["amount"], claim["last5"], claim["day"]):
        return "good", "銀行明細裡有這筆錢"
    if not claim["last5"]:
        return "wait", "截圖看不出轉出帳號，要自己跟銀行明細比對"
    checked = shop["last_import_at"]
    line = clock.iso(clock.parse(claim["created_at"]) + clock.days(BANK_GRACE_DAYS))
    if checked and checked >= line:
        return "bad", "銀行明細裡找不到這筆錢，先不要出貨"
    return "wait", "等銀行明細確認，現在還不算收到錢"


def pending(conn: sqlite3.Connection, shop_id: int) -> list[dict]:
    shop = db.one(conn, "SELECT * FROM shops WHERE id=?", shop_id)
    waiting = orders.listing(conn, shop_id, "awaiting")
    out = []
    for claim in db.rows(conn, "SELECT c.*, i.id AS picture FROM claims c LEFT JOIN images i ON i.id=c.image_id"
                               " WHERE c.shop_id=? AND c.state='open' ORDER BY c.id DESC LIMIT 50", shop_id):
        level, reason = judge(conn, shop, claim)
        options = [] if claim["order_id"] or level != "wait" else (
            [o for o in waiting if claim["last5"] and o["last5"] == claim["last5"]]
            or [o for o in waiting if o["due"] == claim["amount"] and not o["last5"]])
        linked = orders.get(conn, shop_id, claim["order_id"]) if claim["order_id"] else None
        out.append({**dict(claim), "level": level, "reason": reason, "options": options[:4], "order": linked})
    return out


def link(conn: sqlite3.Connection, shop_id: int, claim_id: int, order_id: int) -> None:
    """賣家確認這張截圖是哪張單的：只把後五碼記過去，付款狀態不變。"""
    with db.tx(conn):
        claim = db.one(conn, "SELECT * FROM claims WHERE id=? AND shop_id=? AND state='open'", claim_id, shop_id)
        if claim is None:
            raise orders.OrderError("這張截圖已經處理過了")
        if claim["last5"]:
            orders.set_last5(conn, shop_id, order_id, claim["last5"], "來自轉帳截圖")
        elif orders.get(conn, shop_id, order_id)["status"] != "awaiting":
            raise orders.OrderError("這張單不是待付款")
        conn.execute("UPDATE claims SET order_id=? WHERE id=?", (order_id, claim_id))
    money.run_auto(conn, money.ledger_of(shop_id))


def close(conn: sqlite3.Connection, shop_id: int, claim_id: int) -> None:
    conn.execute("UPDATE claims SET state='closed' WHERE id=? AND shop_id=?", (claim_id, shop_id))
