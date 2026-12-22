import base64
import hashlib
import hmac
import json
import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from harvestloop import auth, clock, db, demo, money, orders
from harvestloop.app import app

from .conftest import NOW, awaiting, bank, draft, make_shop, pid

ORIGIN = {"origin": "http://testserver"}


@pytest.fixture
def web(conn):
    with TestClient(app, headers=ORIGIN) as client:
        yield client


@pytest.fixture
def mine(web, shop):
    web.post("/login", data={"email": "a@example.com", "password": "password123"})
    return web


def test_every_seller_page_opens(mine, conn, shop):
    oid = awaiting(conn, shop, last5="12345")
    draft(conn, shop, phone="0922222222")
    orders.take_messages(conn, shop, "匯好了 後五碼12345\n\n巨峰兩盒")
    bank(conn, shop, (500, "99999"), (900, "12345"))
    for path in ("", "/inbox", "/orders", "/orders?q=王", f"/orders/{oid}", "/money", "/ship", "/ship.csv", "/rebuy",
                 "/products", "/settings", "/plan"):
        assert mine.get("/app" + path).status_code == 200, path
    assert mine.get("/admin").status_code == 404


def test_needs_login(web):
    reply = web.get("/app/money", follow_redirects=False)
    assert reply.status_code == 303 and reply.headers["location"] == "/login"


def test_signup_to_first_paid_order_through_the_website(web, conn):
    web.post("/signup", data={"name": "新店", "email": "New@Example.com", "password": "longenough"})
    web.post("/app/products", data={"name": "雪花餅", "price": "200", "aliases": "餅"})
    web.post("/app/settings", data={"name": "新店", "bank_name": "700", "bank_account": "123456", "shipping_fee": "60"})
    web.post("/app/inbox", data={"blob": "雪花餅3包 陳美玲 0922333444 台中市西屯區台灣大道三段99號"})
    order = dict(db.one(conn, "SELECT * FROM orders"))
    product = db.scalar(conn, "SELECT id FROM products")
    page = web.post(f"/app/drafts/{order['id']}", data={
        f"qty_{product}": "3", "name": "陳美玲", "phone": "0922333444", "address": "台中市西屯區台灣大道三段99號",
        "delivery": "home", "then": "confirm"})
    assert "H1001 成立" in page.text and "660" in page.text
    buyer = web.get(f"/o/{order['token']}")
    assert "123456" in buyer.text and "陳美玲" not in buyer.text and "0922-333-444" not in buyer.text
    web.post(f"/o/{order['token']}", data={"last5": "54321"})
    done = web.post("/app/money/import", files={"file": ("b.csv", "日期,存入,帳號\n2026/12/22,660,00054321\n".encode())})
    assert "自動對上 1 筆" in done.text
    web.post(f"/app/orders/{order['id']}/ship", data={"tracking": "T1"})
    assert "已出貨" in web.get(f"/o/{order['token']}").text


def test_money_arriving_before_last5_is_matched_when_buyer_reports(mine, conn, shop):
    oid = awaiting(conn, shop)
    bank(conn, shop, (1000, "12345"))
    token = db.scalar(conn, "SELECT token FROM orders WHERE id=?", oid)
    mine.post(f"/o/{token}", data={"last5": "12345"})
    assert orders.get(conn, shop, oid)["status"] == "paid"


def test_buyer_cannot_brute_force_last5(mine, conn, shop):
    oid = awaiting(conn, shop)
    token = db.scalar(conn, "SELECT token FROM orders WHERE id=?", oid)
    for i in range(9):
        mine.post(f"/o/{token}", data={"last5": f"0000{i}"})
    assert db.scalar(conn, "SELECT last5 FROM orders WHERE id=?", oid) == "00004"


def test_draft_link_is_not_public(web, conn, shop):
    token = db.scalar(conn, "SELECT token FROM orders WHERE id=?", draft(conn, shop))
    assert web.get(f"/o/{token}").status_code == 404 and web.get("/o/nope").status_code == 404


def test_rebuy_page_makes_draft_and_opt_out(web, conn, shop):
    oid = awaiting(conn, shop)
    money.record_cash(conn, shop, oid)
    orders.ship(conn, shop, oid)
    clock.freeze(NOW + timedelta(days=25))
    token = db.scalar(conn, "SELECT token FROM customers")
    page = web.get(f"/again/{token}")
    assert "上次訂 1" in page.text and "中正西路1號" not in page.text
    web.post(f"/again/{token}", data={f"qty_{pid(conn, shop)}": "2"})
    new = db.one(conn, "SELECT * FROM orders WHERE source='rebuy'")
    assert new["status"] == "draft" and new["address"].startswith("彰化縣")
    web.post(f"/again/{token}/stop")
    assert db.scalar(conn, "SELECT opt_out FROM customers") == 1


def test_confirm_with_unresolved_item_is_refused(mine, conn, shop):
    orders.take_messages(conn, shop, "巨峰兩盒 果乾1包 王小明 0912345678 彰化縣大村鄉中正西路1號")
    oid = db.scalar(conn, "SELECT id FROM orders")
    form = {f"qty_{pid(conn, shop, '果乾')}": "1", "name": "王小明", "phone": "0912345678",
            "address": "彰化縣大村鄉中正西路1號", "delivery": "home", "then": "confirm"}
    mine.post(f"/app/drafts/{oid}", data=form)
    assert orders.get(conn, shop, oid)["status"] == "draft"


def test_payment_message_is_attached_with_one_click(mine, conn, shop):
    oid = awaiting(conn, shop)
    orders.take_messages(conn, shop, "2026.12.22 星期二\n10:00 王小明 匯好了 後五碼 24680")
    mid = db.scalar(conn, "SELECT id FROM messages WHERE status='todo'")
    assert "24680 記到 H1001" in mine.get("/app/inbox").text
    mine.post(f"/app/messages/{mid}/last5", data={"order_id": oid})
    assert orders.get(conn, shop, oid)["last5"] == "24680"


# ---------------------------------------------------------------- 安全

def test_cross_site_post_is_refused(mine, conn, shop):
    oid = awaiting(conn, shop)
    for headers in ({"origin": "https://evil.test"}, {"origin": ""}):
        assert mine.post(f"/app/orders/{oid}/cancel", headers=headers).status_code == 403
    assert orders.get(conn, shop, oid)["status"] == "awaiting"


def test_customer_text_is_escaped(mine, conn, shop):
    orders.take_messages(conn, shop, "<script>alert(1)</script> 5斤1盒 0912345678 自取")
    page = mine.get("/app/inbox")
    assert "<script>alert" not in page.text and "&lt;script&gt;" in page.text
    assert "default-src 'self'" in page.headers["content-security-policy"]


def test_other_shop_gets_not_found(mine, conn, shop):
    other = make_shop(conn, "別家", "b@example.com")
    oid = awaiting(conn, other)
    assert mine.get(f"/app/orders/{oid}").status_code == 404
    mine.post(f"/app/orders/{oid}/cash")
    assert orders.get(conn, other, oid)["status"] == "awaiting"


def test_login_locks_after_many_failures(web, conn, shop):
    for _ in range(8):
        web.post("/login", data={"email": "a@example.com", "password": "wrong"})
    page = web.post("/login", data={"email": "a@example.com", "password": "password123"})
    assert "15 分鐘" in page.text


def test_logout_kills_session(mine):
    cookie = mine.cookies.get("harvest_session")
    mine.post("/logout")
    mine.cookies.set("harvest_session", cookie)
    assert mine.get("/app", follow_redirects=False).status_code == 303


def test_password_and_token_not_stored_in_plain(conn, shop):
    token = auth.open_session(conn, shop)
    dump = "\n".join(conn.iterdump())
    assert "password123" not in dump and token not in dump


def test_demo_login_only_in_demo_mode(web, conn, monkeypatch):
    make_shop(conn, "示範", "demo@example.com")
    assert web.post("/demo").status_code == 404
    monkeypatch.setenv("DEMO_MODE", "1")
    assert web.post("/demo").status_code == 200


def test_error_redirect_stays_on_site(mine, conn, shop):
    oid = awaiting(conn, shop)
    reply = mine.post(f"/app/orders/{oid}/ship", headers={"referer": "https://evil.test//evil.test/x"},
                      follow_redirects=False)
    assert reply.headers["location"].startswith("/") and not reply.headers["location"].startswith("//")


# ---------------------------------------------------------------- LINE

def sign(secret, body):
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


def test_signature_matches_line_official_example():
    body = b'{"destination":"U8e742f61d673b39c7fff3cecb7536ef0","events":[]}'
    assert auth.line_signature_ok("8c570fa6dd201bb328f1c1eac23a96d8", body, "GhRKmvmHys4Pi8DxkF4+EayaH0OqtJtaZxgTD9fMDLs=")


def test_webhook_verifies_dedupes_and_ignores_stickers(web, conn, shop):
    conn.execute("UPDATE shops SET line_secret='s3cret' WHERE id=?", (shop,))
    slug = db.scalar(conn, "SELECT slug FROM shops WHERE id=?", shop)
    event = {"type": "message", "webhookEventId": "E1", "source": {"userId": "U1234abcd"},
             "message": {"type": "text", "id": "1", "text": "5斤兩盒 0912345678 自取"}}
    sticker = {"type": "message", "webhookEventId": "E2", "message": {"type": "sticker", "id": "2"}}
    body = json.dumps({"events": [event, sticker]}).encode()
    url = f"/line/webhook/{slug}"
    assert web.post(url, content=body, headers={"x-line-signature": "bad"}).status_code == 403
    for _ in range(2):  # LINE 可能重送
        assert web.post(url, content=body, headers={"x-line-signature": sign("s3cret", body)}).status_code == 200
    assert db.scalar(conn, "SELECT COUNT(*) FROM orders") == 1


def test_webhook_closed_when_secret_not_set(web, conn, shop):
    slug = db.scalar(conn, "SELECT slug FROM shops WHERE id=?", shop)
    assert web.post(f"/line/webhook/{slug}", content=b"{}", headers={"x-line-signature": sign("", b"{}")}).status_code == 403


# ---------------------------------------------------------------- 站長與示範資料

def test_admin_bank_import_activates_plan(web, conn, shop, monkeypatch):
    monkeypatch.setenv("PLATFORM_BANK_ACCOUNT", "999")
    make_shop(conn, "站長", "root@example.com", is_admin=True)
    web.post("/login", data={"email": "a@example.com", "password": "password123"})
    web.post("/app/plan", data={"plan": "season"})
    web.post("/app/plan/last5", data={"last5": "13579"})
    web.post("/logout")
    web.post("/login", data={"email": "root@example.com", "password": "password123"})
    page = web.post("/admin/import", files={"file": ("b.csv", "日期,存入,帳號\n2026/12/22,1990,00013579\n".encode())})
    assert "自動開通 1 家" in page.text
    assert db.scalar(conn, "SELECT plan FROM shops WHERE id=?", shop) == "season"


def test_cannot_upgrade_before_owner_sets_bank(mine, conn, monkeypatch):
    monkeypatch.delenv("PLATFORM_BANK_ACCOUNT", raising=False)
    mine.post("/app/plan", data={"plan": "season"})
    assert db.scalar(conn, "SELECT COUNT(*) FROM invoices") == 0


def test_demo_data_fills_every_station(web, conn, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "1")
    demo.build(conn)
    clock.freeze(None)
    home = web.post("/demo").text
    counts = [int(n) for n in re.findall(r"<strong>(\d+)</strong>", home)]
    assert len(counts) == 4 and all(counts)


def test_manage_commands(conn, shop, tmp_path, capsys):
    from harvestloop import manage
    assert manage.main(["make-admin", "nobody@example.com"]) == 1
    assert manage.main(["make-admin", "a@example.com"]) == 0
    assert db.scalar(conn, "SELECT is_admin FROM shops WHERE id=?", shop) == 1
    assert manage.main(["reset-password", "a@example.com"]) == 0
    new = capsys.readouterr().out.strip().split("：")[-1]
    assert auth.login(conn, "a@example.com", new, "") == shop
    assert manage.main(["backup", str(tmp_path / "copy.db")]) == 0 and (tmp_path / "copy.db").stat().st_size > 0
