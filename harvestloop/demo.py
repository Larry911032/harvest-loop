"""建立示範資料：python -m harvestloop.demo

所有人名、電話、帳號都是編的。會清掉原本的示範資料庫，不要對正式資料庫執行。
"""

from __future__ import annotations

import os
import secrets
import sys
from datetime import timedelta
from pathlib import Path

from . import auth, claims, clock, db, insights, money, orders, support, vision

SAMPLES = Path(__file__).resolve().parent.parent / "data" / "samples"

PRODUCTS = [("巨峰葡萄5斤禮盒", "5斤、巨峰5斤、巨峰、葡萄", 900, "盒", 46),
            ("巨峰葡萄3斤禮盒", "3斤、巨峰3斤、巨峰、葡萄", 600, "盒", 30),
            ("葡萄果乾", "果乾、葡萄乾", 250, "包", 60), ("葡萄醋", "醋", 350, "瓶", 4)]

OLD = [("許文彥", "0910-111-201", "台中市北屯區崇德路二段100號", {1: 2}),
       ("蔡佩珊", "0910-111-202", "台北市松山區民生東路四段55號3樓", {2: 3, 3: 2}),
       ("鄭凱文", "0910-111-203", "高雄市苓雅區四維三路2號", {1: 1, 4: 1}),
       ("何佳玲", "0910-111-204", "新竹市東區關新路80號", {3: 5})]

CHAT = """2026.12.22 星期二
09:12 王小明 老闆我要訂5斤兩盒
09:12 王小明 王小明 0912345678 彰化縣大村鄉中正西路207巷39號
09:30 美玲 5斤跟3斤各兩盒 禮拜五到
陳美玲 0922333444
台中市西屯區台灣大道三段99號
10:05 阿德 幫我留巨峰三盒 林志德 0933222111 員林市中山路一段10號
10:40 Joyce 果乾還有嗎？
11:20 吳先生 醋三瓶 自取 我是吳先生 0955666777
"""


def build(conn) -> dict[str, str]:
    """在現在時間往前鋪一個月的資料，讓每一站都有東西看。"""
    now = clock.now()
    password = os.getenv("DEMO_PASSWORD") or secrets.token_urlsafe(9)
    clock.freeze(now - timedelta(days=40))
    admin = auth.signup(conn, "收成站長", "admin@example.com", password, is_admin=True)
    shop = auth.signup(conn, "大村阿賢葡萄園", "demo@example.com", password)
    conn.execute("UPDATE shops SET bank_name='999 示範銀行', bank_account='00012345678900', shipping_fee=150, free_over=2500"
                 " WHERE id=?", (shop,))
    for name, aliases, price, unit, stock in PRODUCTS:
        conn.execute("INSERT INTO products (shop_id, name, aliases, price, unit, stock) VALUES (?,?,?,?,?,?)",
                     (shop, name, aliases, price, unit, stock))
    ledger = money.ledger_of(shop)

    def new(name, phone, address, items, source="paste", last5="", customer=None) -> int:
        found = orders.Extraction("order", dict(items), name, phone, address, last5=last5)
        oid = orders.create_draft(conn, shop, found, source, name, customer_id=customer)
        orders.confirm(conn, shop, oid)
        return oid

    def pay(rows: list[tuple[int, str]]) -> dict:
        day = clock.today().strftime("%Y/%m/%d")
        body = "交易日期,摘要,支出金額,存入金額,對方帳號,備註\n"
        body += "".join(f"{day},轉帳,,{amount},00000000{last5},\n" for amount, last5 in rows)
        return money.import_bank(conn, ledger, body.encode("utf-8-sig"))

    past = [new(*row, last5=f"3010{i}") for i, row in enumerate(OLD)]  # 上一批：已出貨滿三週
    pay([(orders.get(conn, shop, oid)["total"], f"3010{i}") for i, oid in enumerate(past)])
    clock.freeze(now - timedelta(days=36))
    for oid in past:
        orders.ship(conn, shop, oid, f"9000{oid:04d}")

    clock.freeze(now - timedelta(days=4))  # 這一批
    back = db.one(conn, "SELECT * FROM customers WHERE shop_id=? AND name='許文彥'", shop)
    a = new("許文彥", back["phone"], back["address"], {1: 3}, "rebuy", "30100", back["id"])
    b = new("周雅琪", "0920-555-301", "桃園市中壢區中央路300號", {1: 1, 3: 2}, last5="41122")
    c = new("李宗翰", "0920-555-302", "台南市東區大學路1號", {2: 2})
    d = new("黃淑芬", "0920-555-303", "嘉義市西區民族路500號", {1: 2}, last5="55667")
    e = new("郭子豪", "0920-555-304", "屏東縣潮州鎮光復路88號", {2: 1, 3: 1})
    clock.freeze(now - timedelta(days=2, hours=2))
    orders.remind(conn, shop, b)
    clock.freeze(now - timedelta(days=1))
    total = {o: orders.get(conn, shop, o)["total"] for o in (a, b, c, d, e)}
    pay([(total[a], "30100"), (total[b], "41122"), (total[c], "77881"), (total[d] - 150, "55667")])
    clock.freeze(now)
    orders.take_messages(conn, shop, CHAT, use_ai=False)

    if vision.available():  # 一張真的、一張匯到別人帳號的
        for name in ("slip_real.png", "slip_wrong_account.png"):
            if (SAMPLES / name).exists():
                claims.take_image(conn, shop, (SAMPLES / name).read_bytes())
    asked = support.ask(conn, shop, "可以串蝦皮嗎")
    support.reply(conn, asked, "目前還不能串蝦皮。可以把蝦皮的聊天內容貼進「收單」，一樣會整理成訂單。", "可以串蝦皮嗎")
    support.ask(conn, shop, "H1007 為什麼沒有對到帳")
    support.ask(conn, shop, "可以開發票嗎")

    # 站長那邊：幾家不同階段的店
    for i, (name, plan, orders_made) in enumerate([("手作雪花餅", "month", 1), ("梨山高麗菜", "season", 1),
                                                   ("阿嬤辣蘿蔔", None, 1), ("小島蜂蜜", None, 0)]):
        other = auth.signup(conn, name, f"shop{i}@example.com", password)
        conn.execute("INSERT INTO products (shop_id, name, price) VALUES (?,?,?)", (other, "招牌商品", 300))
        pid = db.scalar(conn, "SELECT id FROM products WHERE shop_id=?", other)
        if orders_made:
            found = orders.Extraction("order", {pid: 2}, "示範客人", "0911-000-222", "台北市信義區市府路1號")
            orders.confirm(conn, other, orders.create_draft(conn, other, found, "paste"))
        if plan:
            invoice = money.open_invoice(conn, other, plan)
            conn.execute("UPDATE invoices SET last5=? WHERE id=?", (f"6000{i}", invoice))
            if plan == "month":
                row = f"日期,存入,帳號\n{clock.today():%Y/%m/%d},799,9996000{i}\n"
                money.import_bank(conn, money.PLATFORM, row.encode())
    clock.freeze(None)
    return {"shop": "demo@example.com", "admin": "admin@example.com", "password": password, "admin_id": str(admin)}


def main() -> None:
    path = Path(db.default_path())
    if path.exists() and "demo" not in path.name and "--force" not in sys.argv:
        sys.exit(f"{path} 已經存在。示範資料會覆蓋它，確定的話請加 --force，或把 HARVEST_DB 設成 demo.db")
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)
    conn = db.connect(str(path))
    db.init(conn)
    info = build(conn)
    stations = insights.loop(conn, db.scalar(conn, "SELECT id FROM shops WHERE email='demo@example.com'"))
    print(f"示範資料建好了：{path}")
    print("  " + "　".join(f"{k} {v['count']}" for k, v in stations.items()))
    print(f"  賣家 {info['shop']}\n  站長 {info['admin']}\n  密碼 {info['password']}")


if __name__ == "__main__":
    main()
