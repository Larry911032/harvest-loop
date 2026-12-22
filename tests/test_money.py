import pytest

from harvestloop import bankcsv, db, money, orders
from harvestloop.reconcile import Deposit, Receivable, match

from .conftest import awaiting, bank, make_shop, pid


def one(receivables, deposits):
    return [(m.level, m.receivable_ids) for m in match(receivables, deposits)]


def test_unique_last5_and_amount_is_auto():
    assert one([Receivable(1, 900, "12345"), Receivable(2, 900, "99999")], [Deposit(1, 900, "12345")]) == [("auto", (1,))]


def test_order_code_in_memo_is_auto():
    assert one([Receivable(1, 900, code="H1001"), Receivable(2, 900, code="H1002")], [Deposit(1, 900, memo="h1002 謝謝")]) \
        == [("auto", (2,))]


def test_duplicate_transfer_is_never_auto():
    assert [x[0] for x in one([Receivable(1, 900, "12345")], [Deposit(1, 900, "12345"), Deposit(2, 900, "12345")])] \
        == ["suggest", "suggest"]


def test_shared_account_two_customers_is_never_auto():
    rows = [Receivable(1, 900, "12345", owner="a"), Receivable(2, 900, "12345", owner="b")]
    assert one(rows, [Deposit(1, 900, "12345")])[0][0] == "suggest"


def test_same_customer_two_equal_orders_two_transfers():
    rows = [Receivable(1, 900, "12345", owner="a"), Receivable(2, 900, "12345", owner="a")]
    assert one(rows, [Deposit(1, 900, "12345"), Deposit(2, 900, "12345")]) == [("auto", (1,)), ("auto", (2,))]


def test_combined_payment_and_short_payment_are_suggestions():
    rows = [Receivable(1, 900, "12345", owner="a"), Receivable(2, 600, "12345", owner="a")]
    assert one(rows, [Deposit(1, 1500, "12345")]) == [("suggest", (1, 2))]
    assert one(rows[:1], [Deposit(1, 800, "12345")]) == [("suggest", (1,))]


def test_amount_only_is_suggestion_or_nothing():
    assert one([Receivable(1, 900)], [Deposit(1, 900, "55555")]) == [("suggest", (1,))]
    assert one([Receivable(1, 900), Receivable(2, 900)], [Deposit(1, 900)]) == [("none", ())]
    assert one([Receivable(1, 900, "11111")], [Deposit(1, 900, "22222")]) == [("none", ())]


# ---------------------------------------------------------------- 銀行檔案

def test_big5_roc_date_preamble_and_skipped_rows():
    text = ("戶名：示範\n查詢期間,115/12/01\n交易日期,摘要,支出金額,存入金額,對方帳號,備註\n"
            "115/12/22,轉入,,\"1,800.00\",0001234512345,謝謝\n115/12/22,提款,500,,,\n合計,,500,1800,,\n")
    book = bankcsv.load(text.encode("cp950"))
    assert [(r.date, r.amount, r.last5) for r in book.rows] == [("2026-12-22", 1800, "12345")]
    assert book.outgoing == 1 and len(book.skipped) == 1


def test_identical_real_transfers_both_kept_but_reimport_ignored(conn, shop):
    first = bank(conn, shop, (900, "11111"), (900, "11111"))
    again = bank(conn, shop, (900, "11111"), (900, "11111"))
    assert (first["new"], again["new"], again["repeated"]) == (2, 0, 2)


@pytest.mark.parametrize("data", [b"", b"hello", b"a,b,c\n1,2,3\n", b"\xff\xfe\x00\x81"])
def test_unreadable_file_explains(data):
    with pytest.raises(bankcsv.BankFileError):
        bankcsv.load(data)


@pytest.mark.parametrize("cell,value", [("1,280", 1280), ("NT$ 900", 900), ("900.00", 900), ("", 0), ("-", 0),
                                        ("12.50", None), ("abc", None), ("-300", -300)])
def test_amounts(cell, value):
    assert bankcsv.parse_amount(cell) == value


# ---------------------------------------------------------------- 入帳

def test_auto_settle_pays_order(conn, shop):
    oid = awaiting(conn, shop, last5="12345")
    assert bank(conn, shop, (1000, "12345"))["auto"] == 1
    order = orders.get(conn, shop, oid)
    assert (order["status"], order["received"], order["due"]) == ("paid", 1000, 0)


def test_short_payment_stays_open_until_rest_arrives(conn, shop):
    oid = awaiting(conn, shop, last5="12345")
    bank(conn, shop, (900, "12345"))
    money.settle(conn, money.ledger_of(shop), money.pending(conn, money.ledger_of(shop))[0]["id"], [oid])
    assert orders.get(conn, shop, oid)["status"] == "awaiting" and orders.get(conn, shop, oid)["due"] == 100
    bank(conn, shop, (100, "12345"))
    assert orders.get(conn, shop, oid)["status"] == "paid"


def test_overpayment_is_logged_not_hidden(conn, shop):
    oid = awaiting(conn, shop, last5="12345")
    bank(conn, shop, (1200, "12345"))
    money.settle(conn, money.ledger_of(shop), money.pending(conn, money.ledger_of(shop))[0]["id"], [oid])
    assert orders.get(conn, shop, oid)["received"] == 1000
    assert "200" in db.scalar(conn, "SELECT detail FROM events WHERE kind='overpaid'")


def test_second_transfer_after_paid_is_reported_as_duplicate(conn, shop):
    awaiting(conn, shop, last5="12345")
    bank(conn, shop, (1000, "12345"))
    bank(conn, shop, (1000, "12345", "again"))
    assert "重複" in money.pending(conn, money.ledger_of(shop))[0]["reason"]


def test_deposit_cannot_be_used_twice(conn, shop):
    a, b = awaiting(conn, shop, last5="12345"), awaiting(conn, shop, phone="0911111111", name="李")
    bank(conn, shop, (1000, "12345"))
    used = db.scalar(conn, "SELECT id FROM deposits")
    with pytest.raises(orders.OrderError):
        money.settle(conn, money.ledger_of(shop), used, [b])
    assert orders.get(conn, shop, a)["status"] == "paid" and orders.get(conn, shop, b)["received"] == 0


def test_unsettle_returns_money_and_does_not_auto_rematch(conn, shop):
    oid = awaiting(conn, shop, last5="12345")
    bank(conn, shop, (1000, "12345"))
    money.unsettle(conn, shop, oid)
    assert orders.get(conn, shop, oid)["status"] == "awaiting"
    assert money.run_auto(conn, money.ledger_of(shop)) == []
    assert money.pending(conn, money.ledger_of(shop))[0]["targets"] == (oid,)


def test_unsettle_refuses_when_shared_with_shipped_order(conn, shop):
    a = awaiting(conn, shop, last5="12345")
    b = awaiting(conn, shop, last5="12345", items={pid(conn, shop, "巨峰3斤"): 1})
    bank(conn, shop, (1700, "12345"))
    row = money.pending(conn, money.ledger_of(shop))[0]
    money.settle(conn, money.ledger_of(shop), row["id"], list(row["targets"]))
    orders.ship(conn, shop, a)
    with pytest.raises(orders.OrderError):
        money.unsettle(conn, shop, b)


def test_cash_keeps_ledger_balanced(conn, shop):
    oid = awaiting(conn, shop)
    money.record_cash(conn, shop, oid)
    assert orders.get(conn, shop, oid)["received"] == 1000


def test_other_shop_cannot_touch_my_deposit(conn, shop):
    other = make_shop(conn, "別家", "b@example.com")
    bank(conn, shop, (1000, "12345"))
    target = awaiting(conn, other)
    with pytest.raises(orders.OrderError):
        money.settle(conn, money.ledger_of(other), db.scalar(conn, "SELECT id FROM deposits"), [target])
