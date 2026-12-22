"""閉環批次模擬：python scripts/simulate.py [--seasons 100]

模擬很多個「產季」，每季都完整跑一圈：收單 → 對帳 → 催款 → 出貨 → 回購，
並故意放進真實世界會出的狀況：填錯後五碼、少匯運費、重複匯款、不相干的入帳、明細重複匯入。

它回答的問題是「錢有沒有記錯」，不是「會賺多少錢」。
客人的行為比例是假設值，所以這裡的營收數字沒有預測意義，報告也不會寫。
"""

from __future__ import annotations

import argparse
import random
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harvestloop import auth, clock, db, insights, money, orders  # noqa: E402

START = datetime(2027, 6, 1, 2, tzinfo=timezone.utc)
PRODUCTS = [("巨峰5斤", 900), ("巨峰3斤", 600), ("果乾", 250), ("醋", 350)]
# 假設的付款行為：(名稱, 比例)
BEHAVIOR = [("正常，有回報後五碼", 54), ("沒回報後五碼", 12), ("後五碼填錯", 6), ("少匯運費", 6), ("重複匯款", 4),
            ("家人共用帳號，金額又相同", 4), ("要催才付", 9), ("始終沒付", 5)]


def season(seed: int, size: int) -> Counter:
    rng = random.Random(seed)
    clock.freeze(START)
    conn = db.connect(":memory:")
    db.init(conn)
    shop = auth_free_signup(conn)
    ledger = money.ledger_of(shop)
    stat: Counter = Counter(seasons=1)
    pids = []
    for name, price in PRODUCTS:
        pids.append(conn.execute("INSERT INTO products (shop_id, name, price, stock) VALUES (?,?,?,5000)",
                                 (shop, name, price)).lastrowid)

    def new_order(i: int, customer=None, source="paste", items=None) -> int:
        items = items or {p: rng.randint(1, 3) for p in rng.sample(pids, rng.choice([1, 1, 2]))}
        who = customer or {"name": f"客人{i}", "phone": f"0912{i:06d}",
                           "address": f"彰化縣大村鄉測試路{i + 1}號", "id": None}
        found = orders.Extraction("order", items, who["name"], who["phone"], who["address"])
        oid = orders.create_draft(conn, shop, found, source, customer_id=who["id"])
        orders.confirm(conn, shop, oid)
        return oid

    truth: list[tuple[str, int, str, int | None]] = []  # (日期, 金額, 帳號, 真正是哪張單)

    def transfer(oid: int, amount: int, account: str) -> None:
        truth.append((f"{clock.today():%Y/%m/%d}", amount, account, oid))

    late = []
    for i in range(size):
        oid = new_order(i)
        total = orders.get(conn, shop, oid)["total"]
        account = f"{rng.randrange(10**11, 10**12)}"
        kind = rng.choices([b[0] for b in BEHAVIOR], [b[1] for b in BEHAVIOR])[0]
        stat[kind] += 1
        if kind in ("正常，有回報後五碼", "少匯運費", "重複匯款"):
            orders.set_last5(conn, shop, oid, account[-5:], "模擬")
        if kind == "後五碼填錯":
            orders.set_last5(conn, shop, oid, f"{rng.randrange(10**5):05d}", "模擬")
        if kind in ("要催才付", "始終沒付"):
            late.append((oid, kind, account))
            continue
        if kind == "家人共用帳號，金額又相同":  # 兩張單、同帳號、同金額，但有一半機率只有第二張付了
            twin = new_order(size + i, items=orders.get(conn, shop, oid)["items"])
            for each in (oid, twin):
                orders.set_last5(conn, shop, each, account[-5:], "模擬")
            transfer(twin, total, account)
            if rng.random() < 0.5:
                continue
        transfer(oid, total - 100 if kind == "少匯運費" else total, account)
        if kind == "重複匯款":
            transfer(oid, total, account)
    for _ in range(size // 8):  # 跟訂單無關的入帳，金額還故意跟訂單一樣
        truth.append((f"{clock.today():%Y/%m/%d}", rng.choice([900, 1800, 600, 1200, 250, 5000]),
                      f"{rng.randrange(10**11, 10**12)}", None))

    def reconcile() -> None:
        """匯入、檢查自動入帳有沒有記錯人，剩下的由「看得懂的人」處理。"""
        rng.shuffle(truth)
        body = "交易日期,摘要,支出金額,存入金額,對方帳號\n" + "".join(f"{d},轉帳,,{a},{acc}\n" for d, a, acc, _ in truth)
        money.import_bank(conn, ledger, body.encode())
        again = money.import_bank(conn, ledger, body.encode())  # 同一份明細再匯入一次
        stat["重複匯入多算"] += again["new"]
        real: dict[tuple, set] = {}
        for d, a, acc, oid in truth:
            real.setdefault((d.replace("/", "-"), a, acc[-5:]), set()).add(oid)
        for row in db.rows(conn, "SELECT d.*, a.order_id FROM allocations a JOIN deposits d ON d.id=a.deposit_id"
                                 " WHERE a.mode='auto' AND d.id>?", stat["_seen"]):
            stat["自動入帳"] += 1
            stat["自動入帳記錯"] += row["order_id"] not in real[row["day"], row["amount"], row["last5"]]
        baseline(conn, ledger, real, stat)
        for d in money.pending(conn, ledger):
            owners = [o for o in real[d["day"], d["amount"], d["last5"]]
                      if o is not None and orders.get(conn, shop, o)["status"] == "awaiting"]
            stat["需要人看"] += 1
            if d["targets"]:
                stat["有給建議"] += 1
                stat["建議正確"] += len(d["targets"]) == 1 and d["targets"][0] in owners
            if owners:
                money.settle(conn, ledger, d["id"], owners[:1])
            else:
                money.ignore(conn, ledger, d["id"])
        stat["_seen"] = db.scalar(conn, "SELECT COALESCE(MAX(id),0) FROM deposits")
        truth.clear()

    reconcile()
    clock.freeze(START + timedelta(days=3))
    due = {r["id"] for r in insights.overdue(conn, shop)}
    for oid, kind, account in late:
        if orders.get(conn, shop, oid)["status"] != "awaiting":
            continue  # 還沒付卻變成已付，代表錢記錯人（上面已計入「自動入帳記錯」）
        stat["該催的有列出"] += oid in due
        stat["該催的"] += 1
        orders.remind(conn, shop, oid)
        if kind == "要催才付":
            orders.set_last5(conn, shop, oid, account[-5:], "模擬")
            transfer(oid, orders.get(conn, shop, oid)["total"], account)
    for row in db.rows(conn, "SELECT id FROM orders WHERE status='awaiting' AND reminders=0"):  # 少匯的人補差額
        o = orders.get(conn, shop, row["id"])
        if o["received"]:
            transfer(o["id"], o["due"], f"0000000{o['last5']}")
    reconcile()

    for order in orders.listing(conn, shop, "paid", limit=5000):
        orders.ship(conn, shop, order["id"])
    clock.freeze(START + timedelta(days=30))
    for person in insights.rebuy_candidates(conn, shop):
        if rng.random() < 0.25:  # 假設四分之一的人會回購
            oid = new_order(0, dict(person), "rebuy")
            account = f"{rng.randrange(10**11, 10**12)}"
            orders.set_last5(conn, shop, oid, account[-5:], "模擬")
            transfer(oid, orders.get(conn, shop, oid)["total"], account)
            stat["回購單"] += 1
    reconcile()
    audit(conn, stat)
    conn.close()
    return stat


def auth_free_signup(conn) -> int:
    """跳過昂貴的密碼雜湊，其餘跟正式註冊一樣。"""
    original, auth.hash_password = auth.hash_password, lambda *_: "x$x"
    try:
        shop = auth.signup(conn, "模擬農場", "sim@example.com", "simulation")
    finally:
        auth.hash_password = original
    conn.execute("UPDATE shops SET shipping_fee=100, plan='year', plan_until='2099-01-01T00:00:00Z' WHERE id=?", (shop,))
    return shop


def baseline(conn, ledger: str, real: dict, stat: Counter) -> None:
    """對照組：只看金額，把每筆錢記到「第一張同金額、還沒付的單」，也就是忙的時候人會做的事。"""
    if stat["_seen"]:
        return  # 只比第一次對帳，兩種方法面對同一批資料
    shop_id = int(ledger.split(":")[1])
    waiting = [(r["id"], r["total"]) for r in db.rows(
        conn, "SELECT id, total FROM orders WHERE shop_id=? ORDER BY id", shop_id)]
    for row in db.rows(conn, "SELECT * FROM deposits WHERE ledger=? ORDER BY id", ledger):
        pick = next((o for o in waiting if o[1] == row["amount"]), None)
        if pick:
            waiting.remove(pick)
            stat["對照組入帳"] += 1
            stat["對照組記錯"] += pick[0] not in real[row["day"], row["amount"], row["last5"]]


def audit(conn, stat: Counter) -> None:
    """跑完一季後查帳。任何一條不成立，就是系統有錯。"""
    stat["帳目錯誤"] += db.scalar(conn, "SELECT COUNT(*) FROM orders o WHERE status IN ('paid','shipped') AND total<>"
                                        "(SELECT COALESCE(SUM(amount),0) FROM allocations a WHERE a.order_id=o.id)")
    stat["帳目錯誤"] += db.scalar(conn, "SELECT COUNT(*) FROM deposits d WHERE amount<"
                                        "(SELECT COALESCE(SUM(amount),0) FROM allocations a WHERE a.deposit_id=d.id)")
    sold = {r[0]: r[1] for r in conn.execute(
        "SELECT product_id, SUM(qty) FROM order_items i JOIN orders o ON o.id=i.order_id"
        " WHERE o.status IN ('awaiting','paid','shipped') GROUP BY product_id")}
    for pid, stock in conn.execute("SELECT id, stock FROM products"):
        stat["庫存錯誤"] += stock != 5000 - sold.get(pid, 0)
    stat["訂單"] += db.scalar(conn, "SELECT COUNT(*) FROM orders")
    stat["匯款"] += db.scalar(conn, "SELECT COUNT(*) FROM deposits")


def report(s: Counter, size: int) -> str:
    auto, wrong = s["自動入帳"], s["自動入帳記錯"]
    base, base_wrong = s["對照組入帳"], s["對照組記錯"]
    bound = f"（在這些假設狀況下，錯誤率的 95% 信心上限是 {3 / auto:.2%}）" if auto and not wrong else ""
    return f"""# 閉環批次模擬結果

`python scripts/simulate.py --seasons {s['seasons']} --size {size}` 自動產生，請勿手改。

模擬 {s['seasons']} 個產季，共 {s['訂單']:,} 張單、{s['匯款']:,} 筆匯款。

| 檢查項目 | 結果 |
|---|---|
| 自動入帳記錯單 | **{wrong} / {auto:,}** {bound} |
| 對照組：只看金額就入帳，記錯單 | {base_wrong:,} / {base:,}（{base_wrong / base:.0%}） |
| 自動處理的匯款比例 | {auto / s['匯款']:.0%}，其餘 {s['需要人看']:,} 筆交給人看 |
| 交給人看的，有附建議 | {s['有給建議']:,} 筆，其中 {s['建議正確'] / s['有給建議']:.0%} 建議正確 |
| 同一份明細重複匯入，多算的錢 | {s['重複匯入多算']} 筆 |
| 帳目不平（收到的錢和訂單金額不符） | {s['帳目錯誤']} 筆 |
| 庫存對不上 | {s['庫存錯誤']} 次 |
| 逾期未付，系統有列出來 | {s['該催的有列出']:,} / {s['該催的']:,} |
| 走完一圈又回來的回購單 | {s['回購單']:,} 張 |

## 放進去的狀況

{chr(10).join(f'- {name}：{s[name]:,} 張' for name, _ in BEHAVIOR)}
- 每季另外加入 {size // 8} 筆跟訂單無關、但金額故意相近的入帳

## 這份結果不能證明什麼

- 付款行為的比例是假設的，不是真實店家的統計，所以不能拿來估計營收。
- 對照組是「完全只看金額」的簡化情況，實際的人會多看一眼，錯誤會比較少。
- 模擬直接給正確的訂單內容，不測訊息判讀。判讀準確度看 `scripts/evaluate.py`。
"""


def main() -> None:
    args = argparse.ArgumentParser()
    args.add_argument("--seasons", type=int, default=100)
    args.add_argument("--size", type=int, default=60)
    args.add_argument("--write", action="store_true", help="寫入 docs/SIMULATION.md")
    options = args.parse_args()
    total: Counter = Counter()
    for seed in range(options.seasons):
        result = season(seed, options.size)
        del result["_seen"]
        total.update(result)
    clock.freeze(None)
    text = report(total, options.size)
    print(text)
    if options.write:
        (ROOT / "docs/SIMULATION.md").write_text(text, "utf-8")
    if total["自動入帳記錯"] or total["帳目錯誤"] or total["庫存錯誤"] or total["重複匯入多算"]:
        sys.exit("有錯，請檢查")


if __name__ == "__main__":
    main()
