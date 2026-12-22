import threading
from datetime import timedelta

import pytest

from harvestloop import clock, db, insights, money, orders, plans

from .conftest import NOW, awaiting, bank, draft, make_shop, pid


def test_paste_twice_creates_one_draft(conn, shop):
    chat = "2026.12.22 星期二\n09:12 王小明 5斤兩盒 0912345678 彰化縣大村鄉中正西路1號\n09:20 小美 還有嗎"
    assert orders.take_messages(conn, shop, chat) == {"drafts": 1, "todo": 1, "skipped": 0}
    assert orders.take_messages(conn, shop, chat) == {"drafts": 0, "todo": 0, "skipped": 2}


def test_draft_does_not_touch_stock_confirm_does_cancel_returns(conn, shop):
    oid, product = draft(conn, shop, items={pid(conn, shop): 4}), pid(conn, shop)
    stock = lambda: db.scalar(conn, "SELECT stock FROM products WHERE id=?", product)  # noqa: E731
    assert stock() == 10
    orders.confirm(conn, shop, oid)
    assert stock() == 6
    orders.cancel(conn, shop, oid)
    assert stock() == 10


def test_confirm_uses_current_price_not_draft_price(conn, shop):
    oid = draft(conn, shop)
    conn.execute("UPDATE products SET price=950 WHERE shop_id=? AND name='巨峰5斤'", (shop,))
    assert orders.confirm(conn, shop, oid)["total"] == 1050


def test_ambiguous_draft_cannot_be_confirmed_until_edited(conn, shop):
    orders.take_messages(conn, shop, "巨峰兩盒 王小明 0912345678 彰化縣大村鄉中正西路1號")
    oid = db.scalar(conn, "SELECT id FROM orders")
    with pytest.raises(orders.OrderError):
        orders.confirm(conn, shop, oid)
    orders.update(conn, shop, oid, {pid(conn, shop): 2})
    assert orders.confirm(conn, shop, oid)["status"] == "awaiting"


def test_oversell_race_only_one_wins(conn, shop):
    ids = [draft(conn, shop, items={pid(conn, shop, "果乾"): 2}, phone=f"091234567{i}") for i in range(6)]
    results, barrier = [], threading.Barrier(6)

    def work(oid):
        mine = db.connect()
        barrier.wait()
        try:
            orders.confirm(mine, shop, oid)
            results.append("ok")
        except orders.OrderError:
            results.append("no")
        finally:
            mine.close()

    threads = [threading.Thread(target=work, args=(oid,)) for oid in ids]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["no"] * 5 + ["ok"]
    assert db.scalar(conn, "SELECT stock FROM products WHERE name='果乾'") == 1


def test_status_cannot_jump(conn, shop):
    oid = awaiting(conn, shop)
    for action in (orders.ship, orders.refund, orders.confirm):
        with pytest.raises(orders.OrderError):
            action(conn, shop, oid)
    money.record_cash(conn, shop, oid)
    with pytest.raises(orders.OrderError):
        orders.cancel(conn, shop, oid)
    orders.ship(conn, shop, oid, "123")
    with pytest.raises(orders.OrderError):
        orders.refund(conn, shop, oid)


def test_duplicate_order_is_flagged(conn, shop):
    awaiting(conn, shop)
    assert "duplicate" in {f["code"] for f in orders.get(conn, shop, draft(conn, shop))["flags"]}


def test_other_shop_cannot_see_or_change(conn, shop):
    other = make_shop(conn, "別家", "b@example.com")
    oid = draft(conn, shop)
    for call in (lambda: orders.get(conn, other, oid), lambda: orders.confirm(conn, other, oid),
                 lambda: orders.cancel(conn, other, oid), lambda: orders.update(conn, other, oid, {})):
        with pytest.raises(orders.OrderError):
            call()


def test_other_shops_product_cannot_be_ordered(conn, shop):
    other = make_shop(conn, "別家", "b@example.com")
    assert orders.get(conn, shop, draft(conn, shop, items={pid(conn, other): 1}))["items"] == {}


def test_pickup_without_phone_does_not_merge_customers(conn, shop):
    for name in ("甲先生", "乙先生"):
        awaiting(conn, shop, phone="", name=name, delivery="pickup")
    assert db.scalar(conn, "SELECT COUNT(*) FROM customers") == 2


def test_overdue_list_waits_two_days_and_respects_reminder(conn, shop):
    oid = awaiting(conn, shop)
    assert insights.overdue(conn, shop) == []
    clock.freeze(NOW + timedelta(days=2, minutes=1))
    assert [r["id"] for r in insights.overdue(conn, shop)] == [oid]
    orders.remind(conn, shop, oid)
    assert insights.overdue(conn, shop) == []


def test_do_not_chase_customer_whose_money_may_have_arrived(conn, shop):
    awaiting(conn, shop, last5="12345")
    bank(conn, shop, (900, "12345"))  # 少匯運費，還在等賣家確認
    clock.freeze(NOW + timedelta(days=3))
    assert len(insights.overdue(conn, shop)) == 1 and money.to_remind(conn, shop) == []


def test_full_loop_comes_back_as_new_draft(conn, shop):
    oid = awaiting(conn, shop, last5="12345")
    bank(conn, shop, (1000, "12345"))
    orders.ship(conn, shop, oid)
    assert insights.rebuy_candidates(conn, shop) == []
    clock.freeze(NOW + timedelta(days=22))
    person = insights.rebuy_candidates(conn, shop)[0]
    found = orders.Extraction("order", {pid(conn, shop): 1}, person["name"], person["phone"], person["address"])
    again = orders.create_draft(conn, shop, found, "rebuy", customer_id=person["id"])
    assert insights.rebuy_candidates(conn, shop) == []  # 有進行中的單就不再邀
    orders.confirm(conn, shop, again)
    assert orders.get(conn, shop, again)["customer_id"] == person["id"]


def test_opt_out_is_respected(conn, shop):
    oid = awaiting(conn, shop)
    money.record_cash(conn, shop, oid)
    orders.ship(conn, shop, oid)
    clock.freeze(NOW + timedelta(days=22))
    conn.execute("UPDATE customers SET opt_out=1")
    assert insights.rebuy_candidates(conn, shop) == []


# ---------------------------------------------------------------- 平台自己的收費閉環

def test_quota_stops_free_shop_and_payment_reopens(conn, shop, monkeypatch):
    monkeypatch.setattr(plans, "FREE_ORDERS", 2)
    conn.execute("UPDATE shops SET plan='free'")
    for i in range(2):
        awaiting(conn, shop, phone=f"091111111{i}")
    oid = draft(conn, shop, phone="0922222222")
    with pytest.raises(plans.QuotaExceeded):
        orders.confirm(conn, shop, oid)
    invoice = money.open_invoice(conn, shop, "month")
    conn.execute("UPDATE invoices SET last5='77777' WHERE id=?", (invoice,))
    result = money.import_bank(conn, money.PLATFORM, "日期,存入,帳號\n2026/12/22,799,00077777\n".encode())
    assert result["auto"] == 1 and insights.platform(conn)["mrr"] == 799
    assert orders.confirm(conn, shop, oid)["status"] == "awaiting"


def test_trial_expires(conn, shop):
    row = lambda: db.one(conn, "SELECT * FROM shops WHERE id=?", shop)  # noqa: E731
    assert plans.is_paid(row())
    clock.freeze(NOW + timedelta(days=15))
    assert not plans.is_paid(row())


def test_referral_rewards_once(conn, shop):
    code = db.scalar(conn, "SELECT referral_code FROM shops WHERE id=?", shop)
    friend = make_shop(conn, "朋友", "c@example.com", referral=code)
    before = db.scalar(conn, "SELECT plan_until FROM shops WHERE id=?", shop)
    for i in range(2):
        invoice = money.open_invoice(conn, friend, "month")
        conn.execute("UPDATE invoices SET last5=? WHERE id=?", (f"8888{i}", invoice))
        money.import_bank(conn, money.PLATFORM, f"日期,存入,帳號\n2026/12/22,799,0008888{i}\n".encode())
    after = db.scalar(conn, "SELECT plan_until FROM shops WHERE id=?", shop)
    assert (clock.parse(after) - clock.parse(before)).days == plans.REFERRAL_DAYS
    friend_until = clock.parse(db.scalar(conn, "SELECT plan_until FROM shops WHERE id=?", friend))
    assert (friend_until - NOW).days == plans.TRIAL_DAYS + 30 + 30 + plans.REFERRAL_DAYS


def test_underpaid_invoice_never_activates(conn, shop):
    invoice = money.open_invoice(conn, shop, "year")
    conn.execute("UPDATE invoices SET last5='77777' WHERE id=?", (invoice,))
    money.import_bank(conn, money.PLATFORM, "日期,存入,帳號\n2026/12/22,1,00077777\n".encode())
    row = money.pending(conn, money.PLATFORM)[0]
    with pytest.raises(orders.OrderError):
        money.settle(conn, money.PLATFORM, row["id"], [invoice])
    assert db.scalar(conn, "SELECT status FROM invoices") == "open"


def test_shipping_csv_blocks_spreadsheet_formula(conn, shop):
    oid = awaiting(conn, shop, name="=HYPERLINK(1)", note="+cmd")
    money.record_cash(conn, shop, oid)
    text = insights.shipping_csv(orders.listing(conn, shop, "paid")).decode("utf-8-sig")
    assert "'=HYPERLINK" in text and "'+cmd" in text and "0912-345-678" in text


def test_two_places_cannot_be_confirmed_by_mistake(conn, shop):
    orders.take_messages(conn, shop, "王先生 5斤兩盒 台中市北區三民路1號 0911000111 還有台北市信義區松仁路1號")
    oid = db.scalar(conn, "SELECT MAX(id) FROM orders WHERE shop_id=?", shop)
    with pytest.raises(orders.OrderError):
        orders.confirm(conn, shop, oid)


def test_island_address_reminds_about_shipping_fee(conn, shop):
    oid = draft(conn, shop, address="澎湖縣馬公市中正路1號")
    assert "island" in {f["code"] for f in orders.get(conn, shop, oid)["flags"]}
    oid = draft(conn, shop, address="台北市中正區金門街1號", phone="0912000000")
    assert "island" not in {f["code"] for f in orders.get(conn, shop, oid)["flags"]}
