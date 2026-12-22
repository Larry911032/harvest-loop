"""站長在主機上用的指令。

python -m harvestloop.manage make-admin   you@example.com     讓某個帳號變成站長
python -m harvestloop.manage reset-password someone@example.com  幫忘記密碼的店家產生新密碼
python -m harvestloop.manage backup        backup.db           備份（網站不用停）
python -m harvestloop.manage delete-shop   someone@example.com  店家要求時，刪除他的全部資料（無法復原）
"""

from __future__ import annotations

import secrets
import sqlite3
import sys

from . import auth, db

_ORDERS = "(SELECT id FROM orders WHERE shop_id=:shop)"
DELETE = [
    f"DELETE FROM allocations WHERE order_id IN {_ORDERS} OR invoice_id IN (SELECT id FROM invoices WHERE shop_id=:shop)",
    "DELETE FROM deposits WHERE ledger=:ledger",
    f"DELETE FROM order_items WHERE order_id IN {_ORDERS}",
    "DELETE FROM ticket_notes WHERE ticket_id IN (SELECT id FROM tickets WHERE shop_id=:shop)",
    *(f"DELETE FROM {t} WHERE shop_id=:shop" for t in (
        "claims", "events", "orders", "messages", "images", "customers", "lessons", "products", "tickets", "invoices",
        "api_tokens", "invites", "sessions")),
    "UPDATE shops SET referred_by=NULL WHERE referred_by=:shop",
    "DELETE FROM shops WHERE id=:shop",
]


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("make-admin", "reset-password", "backup", "delete-shop"):
        print(__doc__)
        return 2
    command, target = argv
    conn = db.connect()
    db.init(conn)
    if command == "backup":
        with sqlite3.connect(target) as copy:
            conn.backup(copy)
        print(f"已備份到 {target}")
        return 0
    shop_id = db.scalar(conn, "SELECT id FROM shops WHERE email=?", target.lower())
    if shop_id is None:
        print("找不到這個 Email，請先在網站上註冊")
        return 1
    if command == "delete-shop":
        with db.tx(conn):
            for sql in DELETE:
                conn.execute(sql, {"shop": shop_id, "ledger": f"shop:{shop_id}"})
        conn.execute("VACUUM")  # 真的從檔案裡抹掉，不只是標記刪除
        print("已刪除。之前的備份檔也請記得處理。")
        return 0
    if command == "make-admin":
        conn.execute("UPDATE shops SET is_admin=1 WHERE id=?", (shop_id,))
        print("好了，重新整理後右上角會出現「站長」")
    else:
        password = secrets.token_urlsafe(9)
        conn.execute("UPDATE shops SET password_hash=? WHERE id=?", (auth.hash_password(password), shop_id))
        conn.execute("DELETE FROM sessions WHERE shop_id=?", (shop_id,))
        print(f"新密碼：{password}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
