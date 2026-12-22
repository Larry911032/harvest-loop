from datetime import datetime, timezone

import pytest

from harvestloop import auth, clock, db, money, orders

NOW = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)  # 台北時間 12:00，星期二


@pytest.fixture(autouse=True)
def frozen_time():
    clock.freeze(NOW)
    auth._failures.clear()
    yield
    clock.freeze(None)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("HARVEST_DB", str(tmp_path / "test.db"))
    for name in ("LLM_BASE_URL", "LLM_MODEL", "PUBLIC_URL", "DEMO_MODE"):
        monkeypatch.delenv(name, raising=False)
    connection = db.connect()
    db.init(connection)
    yield connection
    connection.close()


@pytest.fixture
def shop(conn):
    return make_shop(conn, "阿賢葡萄園", "a@example.com")


def make_shop(conn, name, email, **options):
    sid = auth.signup(conn, name, email, "password123", **options)
    conn.execute("UPDATE shops SET shipping_fee=100, free_over=2500, bank_account='0001112223' WHERE id=?", (sid,))
    for pname, aliases, price, stock in (("巨峰5斤", "5斤、巨峰", 900, 10), ("巨峰3斤", "3斤、巨峰", 600, None),
                                         ("果乾", "", 250, 3)):
        conn.execute("INSERT INTO products (shop_id, name, aliases, price, stock) VALUES (?,?,?,?,?)",
                     (sid, pname, aliases, price, stock))
    return sid


def pid(conn, sid, name="巨峰5斤"):
    return db.scalar(conn, "SELECT id FROM products WHERE shop_id=? AND name=?", sid, name)


def draft(conn, sid, items=None, phone="0912345678", name="王小明", **more):
    items = items or {pid(conn, sid): 1}
    found = orders.Extraction("order", items, name, phone, more.pop("address", "彰化縣大村鄉中正西路1號"), **more)
    return orders.create_draft(conn, sid, found, "paste", name)


def awaiting(conn, sid, **options):
    oid = draft(conn, sid, **options)
    orders.confirm(conn, sid, oid)
    return oid


def bank(conn, sid, *rows):
    """rows: (金額, 後五碼) 或 (金額, 後五碼, 備註)"""
    body = "日期,存入金額,對方帳號,備註\n" + "".join(
        f"2026/12/22,{r[0]},{'0000000' + r[1] if r[1] else ''},{r[2] if len(r) > 2 else ''}\n" for r in rows)
    return money.import_bank(conn, money.ledger_of(sid), body.encode())
