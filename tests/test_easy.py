"""簡單模式：長輩用的。這裡的測試同時是「不准變複雜」的規則。"""

import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from harvestloop import auth, clock, db, money, orders, wording
from harvestloop.app import app

from .conftest import NOW, awaiting, bank, draft, make_shop, pid

# 長輩看不懂的詞，簡單模式一個都不能出現
JARGON = ("草稿", "對帳", "明細", "匯入", "CSV", "ebhook", "登出", "庫存", "入帳", "儲存", "截圖", "連結", "方案", "設定")
MAX_CHOICES = 5


@pytest.fixture
def web(conn):
    with TestClient(app, headers={"origin": "http://testserver"}) as client:
        yield client


@pytest.fixture
def grandpa(web, conn, shop):
    """家人產生連結，長輩點進來。"""
    link = auth.new_invite(conn, shop)
    assert web.get(f"/easy/enter/{link}").status_code == 200
    web.post(f"/easy/enter/{link}")
    return web


def main_of(page):
    return page.text.split("<main", 1)[1].split("</main>", 1)[0]


def assert_simple(page):
    assert page.status_code == 200
    body = main_of(page)
    choices = len(re.findall(r"<(?:button|a)\b", body))
    assert choices <= MAX_CHOICES, f"一個畫面有 {choices} 個選擇，太多了"
    words = re.sub(r"<[^>]+>", " ", body)
    assert not [w for w in JARGON if w in words]


# ---------------------------------------------------------------- 復原

def test_reopen_puts_order_back_and_returns_stock(conn, shop):
    oid = awaiting(conn, shop, items={pid(conn, shop): 4})
    orders.reopen(conn, shop, oid)
    order = orders.get(conn, shop, oid)
    assert order["status"] == "draft" and order["confirmed_at"] is None
    assert db.scalar(conn, "SELECT stock FROM products WHERE id=?", pid(conn, shop)) == 10
    assert orders.confirm(conn, shop, oid)["status"] == "awaiting"


def test_reopen_refused_after_money_arrived(conn, shop):
    oid = awaiting(conn, shop)
    money.record_cash(conn, shop, oid)
    with pytest.raises(orders.OrderError):
        orders.reopen(conn, shop, oid)


def test_unship_only_within_a_day(conn, shop):
    oid = awaiting(conn, shop)
    money.record_cash(conn, shop, oid)
    orders.ship(conn, shop, oid)
    orders.unship(conn, shop, oid)
    assert orders.get(conn, shop, oid)["status"] == "paid"
    orders.ship(conn, shop, oid)
    clock.freeze(NOW + timedelta(days=2))
    with pytest.raises(orders.OrderError):
        orders.unship(conn, shop, oid)


# ---------------------------------------------------------------- 進入方式

def test_invite_works_once_and_expires(web, conn, shop):
    link = auth.new_invite(conn, shop)
    web.get(f"/easy/enter/{link}")  # LINE 會先偷看連結內容，不能因此失效
    assert "新訂單" in web.post(f"/easy/enter/{link}").text
    web.cookies.clear()
    assert "過期" in web.post(f"/easy/enter/{link}").text
    old = auth.new_invite(conn, shop)
    clock.freeze(NOW + timedelta(days=4))
    assert "過期" in web.post(f"/easy/enter/{old}").text


def test_easy_phone_cannot_open_settings_or_bank_account(grandpa, conn, shop):
    for path in ("/app", "/app/settings", "/app/plan", "/app/orders", "/admin"):
        reply = grandpa.get(path, follow_redirects=False)
        assert reply.status_code == 303 and reply.headers["location"] == "/easy", path
    grandpa.post("/app/settings", data={"name": "x", "bank_account": "999"})
    assert db.scalar(conn, "SELECT bank_account FROM shops WHERE id=?", shop) == "0001112223"


def test_family_can_sign_out_lost_phone(grandpa, conn, shop):
    auth.close_easy(conn, shop)
    for path in ("", "/orders", "/money", "/ship", "/add"):  # 每一頁都進不去，也看不到是哪家店
        page = grandpa.get(f"/easy{path}")
        assert "這個過期了" in page.text and "看新訂單" not in page.text and "阿賢葡萄園" not in page.text
    assert grandpa.get("/app/images/1", follow_redirects=False).headers["location"] == "/login"


# ---------------------------------------------------------------- 每個畫面都要簡單

def test_every_easy_screen_is_simple(grandpa, conn, shop):
    assert_simple(grandpa.get("/easy"))
    for path in ("orders", "money", "ship", "add"):
        assert_simple(grandpa.get(f"/easy/{path}"))
    orders.take_messages(conn, shop, "巨峰兩盒 王小明 0912345678 彰化縣大村鄉中正西路1號\n\n"
                                     "還有果乾嗎？\n\n5斤1盒 李先生 0966111222")
    paid, waiting, sent = awaiting(conn, shop, phone="0955555551"), awaiting(conn, shop, phone="0955555552"), \
        awaiting(conn, shop, phone="0955555553")
    for oid in (paid, sent):
        money.record_cash(conn, shop, oid)
    skip, seen = "", 0
    for _ in range(3):
        page = grandpa.get(f"/easy/orders?skip={skip}")
        assert_simple(page)
        skip += "," + re.search(r'data-key="(\w+)"', page.text).group(1)
        seen += 1
    assert "看完了" in grandpa.get(f"/easy/orders?skip={skip}").text and seen == 3
    for path in ("", "/money", "/ship", f"/orders/{waiting}/tell"):
        assert_simple(grandpa.get("/easy" + path))


def test_whole_job_without_typing(grandpa, conn, shop):
    """從看訂單到寄出，全部用按的。"""
    orders.take_messages(conn, shop, "巨峰兩盒 王小明 0912345678 彰化縣大村鄉中正西路1號")
    oid = db.scalar(conn, "SELECT id FROM orders")
    page = grandpa.get("/easy/orders")
    assert "哪一種" in page.text and "巨峰3斤" in page.text
    grandpa.post(f"/easy/orders/{oid}/which", data={"product_id": pid(conn, shop, "巨峰3斤")})
    assert orders.get(conn, shop, oid)["items"] == {pid(conn, shop, "巨峰3斤"): 2}
    assert orders.get(conn, shop, oid)["status"] == "draft"  # 選規格不等於接單
    page = grandpa.post(f"/easy/orders/{oid}/yes")
    assert "跟客人說" in page.text and "line.me/R/share" in page.text
    assert orders.get(conn, shop, oid)["status"] == "awaiting"
    grandpa.post(f"/easy/money/{oid}/yes")
    assert orders.get(conn, shop, oid)["status"] == "paid"
    grandpa.post(f"/easy/ship/{oid}/yes")
    assert orders.get(conn, shop, oid)["status"] == "shipped"


def test_every_step_can_be_undone(grandpa, conn, shop):
    oid = draft(conn, shop)
    for step, before in (("orders", "draft"), ("money", "awaiting"), ("ship", "paid")):
        page = grandpa.post(f"/easy/{step}/{oid}/yes")
        assert "按錯了" in page.text, step
        grandpa.post(f"/easy/{step}/{oid}/undo")
        assert orders.get(conn, shop, oid)["status"] == before
        grandpa.post(f"/easy/{step}/{oid}/yes")


def test_missing_address_offers_phone_call(grandpa, conn, shop):
    draft(conn, shop, address="")
    page = grandpa.get("/easy/orders")
    assert "地址" in page.text and 'href="tel:0912345678"' in page.text
    assert_simple(page)


def test_bank_match_is_asked_as_plain_question(grandpa, conn, shop):
    oid = awaiting(conn, shop, last5="12345")
    bank(conn, shop, (900, "12345"))
    page = grandpa.get("/easy/money")
    assert "900" in page.text and "少了 100 元" in page.text and "後五碼" not in page.text
    grandpa.post(f"/easy/money/{oid}/yes")
    assert orders.get(conn, shop, oid)["received"] == 900 and orders.get(conn, shop, oid)["status"] == "awaiting"


def test_reminder_is_a_separate_question(grandpa, conn, shop):
    """「收到了嗎」和「要不要提醒他」是兩件事，不能放在同一頁問。"""
    oid = awaiting(conn, shop)
    assert "提醒" not in grandpa.get("/easy/money").text
    clock.freeze(NOW + timedelta(days=3))
    page = grandpa.get("/easy/money")
    assert "line.me" not in page.text
    page = grandpa.get(f"/easy/money/{oid}/notyet")
    assert "要不要提醒" in page.text and "line.me/R/share" in page.text
    assert_simple(page)


def test_fake_receipt_warning_uses_plain_words(grandpa, conn, shop):
    conn.execute("INSERT INTO claims (shop_id, fingerprint, amount, last5, to_last5, day, serial, created_at)"
                 " VALUES (?,?,?,?,?,?,?,?)", (shop, "f", 900, "11111", "99999", "2026-12-22", "", clock.iso()))
    page = grandpa.get("/easy/money")
    assert "先不要寄" in page.text and "別人的帳號" in page.text and "尾數" not in page.text
    assert_simple(page)


def test_money_screen_warns_not_to_trust_photo(grandpa, conn, shop):
    awaiting(conn, shop)
    assert "不要只看客人傳的照片" in grandpa.get("/easy/money").text


def test_ask_family_moves_it_to_family(grandpa, conn, shop):
    oid = draft(conn, shop)
    page = grandpa.post(f"/easy/help/{oid}")
    assert "家人" in page.text and "看完了" in grandpa.get("/easy/orders").text
    grandpa.cookies.clear()
    grandpa.post("/login", data={"email": "a@example.com", "password": "password123"})
    assert "請你幫忙" in grandpa.get("/app").text and "請你幫忙" in grandpa.get("/app/inbox").text
    orders.update(conn, shop, oid, {pid(conn, shop): 1})
    assert orders.get(conn, shop, oid)["needs_help"] == 0  # 家人處理完就回到長輩那邊
    assert "王小明" in grandpa.get("/easy/orders").text


def test_edit_with_plus_minus(grandpa, conn, shop):
    oid = draft(conn, shop)
    assert grandpa.get(f"/easy/orders/{oid}/edit").status_code == 200
    grandpa.post(f"/easy/orders/{oid}/edit", data={f"qty_{pid(conn, shop)}": "3", "name": "王大明", "phone": "0912345678",
                                                   "address": "彰化縣大村鄉中正西路9號"})
    order = orders.get(conn, shop, oid)
    assert order["items"] == {pid(conn, shop): 3} and order["name"] == "王大明"


def test_cannot_touch_other_shop(grandpa, conn, shop):
    other = make_shop(conn, "別家", "b@example.com")
    oid = draft(conn, other)
    for path in (f"orders/{oid}/yes", f"help/{oid}", f"orders/{oid}/undo", f"money/{oid}/yes"):
        grandpa.post(f"/easy/{path}")
    order = orders.get(conn, other, oid)
    assert order["status"] == "draft" and not order["needs_help"]


def test_photo_and_share_return_to_easy_mode(grandpa, conn, shop):
    reply = grandpa.post("/app/inbox/images", files=[("files", ("a.png", b"junk"))], follow_redirects=False)
    assert reply.headers["location"].startswith("/easy")
    grandpa.post("/easy/add", data={"blob": "5斤1盒 0912345678 自取"})
    assert db.scalar(conn, "SELECT COUNT(*) FROM orders") == 1


# ---------------------------------------------------------------- 冷藏冷凍、日期、再點一次連結

COLD = "林太太 0912345678 彰化縣大村鄉中山路1號 巨峰5斤兩盒 冷藏 12/25寄"


def test_cold_and_date_are_shown_from_order_to_packing(grandpa, conn, shop):
    grandpa.post("/easy/add", data={"blob": COLD})
    page = grandpa.get("/easy/orders")
    assert_simple(page)
    assert "冷藏" in main_of(page).split('class="said"')[0] and "12/25（五）寄出" in page.text
    oid = db.scalar(conn, "SELECT id FROM orders WHERE shop_id=?", shop)
    orders.confirm(conn, shop, oid)
    money.record_cash(conn, shop, oid)
    page = grandpa.get("/easy/ship")
    assert_simple(page)
    assert "冷藏" in main_of(page) and "12/25（五）寄出" in page.text


def test_elder_can_fix_cold_and_date(grandpa, conn, shop):
    oid = draft(conn, shop)
    assert "冷凍" in grandpa.get(f"/easy/orders/{oid}/edit").text
    grandpa.post(f"/easy/orders/{oid}/edit", data={f"qty_{pid(conn, shop)}": "1", "keep": "冷凍", "ship_date": "2026-12-26",
                                                  "date_is": "到"})
    order = orders.get(conn, shop, oid)
    assert (order["keep"], order["ship_date"], order["date_is"]) == ("冷凍", "2026-12-26", "到")


def test_same_link_works_again_on_the_same_phone(web, conn, shop):
    """長輩只會回去點 LINE 裡同一個連結，已經登入過的手機要直接進去。"""
    link = auth.new_invite(conn, shop)
    web.post(f"/easy/enter/{link}")
    again = web.get(f"/easy/enter/{link}")
    assert again.url.path == "/easy" and again.status_code == 200
    with TestClient(app, headers={"origin": "http://testserver"}) as other:
        page = other.get(f"/easy/enter/{link}")
        assert "請家人" in page.text and "看新訂單" not in page.text  # 別支手機不行


def test_next_season_still_logged_in_and_never_asks_password(grandpa, conn, shop):
    clock.freeze(NOW + timedelta(days=330))
    assert grandpa.get("/easy").url.path == "/easy"
    clock.freeze(NOW + timedelta(days=660))  # 有在用就會自動延長
    assert "看新訂單" in grandpa.get("/easy").text
    auth.close_easy(conn, shop)
    page = grandpa.get("/easy")
    assert "請家人" in page.text and "密碼" not in main_of(page)
    assert_simple(page)


def test_unsure_cold_is_asked_as_its_own_question(grandpa, conn, shop):
    grandpa.post("/easy/add", data={"blob": COLD.replace("冷藏", "冷藏還是冷凍")})
    page = grandpa.get("/easy/orders")
    assert_simple(page)
    assert "要冷藏還是冷凍" in page.text and "接這張單" not in page.text
    oid = db.scalar(conn, "SELECT id FROM orders WHERE shop_id=?", shop)
    grandpa.post(f"/easy/orders/{oid}/keep", data={"keep": "冷凍"})
    page = grandpa.get("/easy/orders")
    assert orders.get(conn, shop, oid)["keep"] == "冷凍" and "接這張單" in page.text


def test_packing_total_keeps_cold_and_frozen_apart(conn, shop):
    ids = [awaiting(conn, shop, items={pid(conn, shop): 2}, phone=f"09120000{n}0") for n in range(1, 3)]
    for oid, keep in zip(ids, ("冷藏", "冷凍")):
        conn.execute("UPDATE orders SET keep=? WHERE id=?", (keep, oid))
    assert orders.packing([orders.get(conn, shop, o) for o in ids]) == {"巨峰5斤（冷藏）": 2, "巨峰5斤（冷凍）": 2}


def test_customer_message_repeats_cold_and_date(conn, shop):
    """客人看得到，寫錯了他自己會講。"""
    oid = draft(conn, shop)
    conn.execute("UPDATE orders SET keep='冷藏', ship_date='2026-12-25', date_is='寄' WHERE id=?", (oid,))
    say = wording.confirmed(dict(conn.execute("SELECT * FROM shops WHERE id=?", (shop,)).fetchone()),
                            orders.confirm(conn, shop, oid), "x")
    assert "冷藏，12/25（五）寄出" in say


def test_customer_wishes_follow_the_order_to_packing(grandpa, conn, shop):
    grandpa.post("/easy/add", data={"blob": "林太太 0912345678 彰化縣大村鄉中山路1號 巨峰5斤兩盒 貨到付款 禮拜六不在"})
    page = grandpa.get("/easy/orders")
    assert_simple(page)
    assert "貨到付款" in main_of(page).split('class="said"')[0]
    oid = db.scalar(conn, "SELECT id FROM orders WHERE shop_id=?", shop)
    orders.confirm(conn, shop, oid)
    money.record_cash(conn, shop, oid)
    assert "禮拜六不在" in grandpa.get("/easy/ship").text


def test_two_places_tells_elder_to_get_help(grandpa, conn, shop):
    grandpa.post("/easy/add", data={"blob": "王先生 5斤兩盒 台中市北區三民路1號 0911000111 還有台北市信義區松仁路1號"})
    page = grandpa.get("/easy/orders")
    assert_simple(page)
    assert "兩個地方" in page.text and "接這張單" not in page.text
