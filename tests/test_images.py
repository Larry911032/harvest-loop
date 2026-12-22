import io
from datetime import timedelta
from pathlib import Path

import pytest

from harvestloop import claims, clock, db, insights, money, orders, vision
from harvestloop.vision import Line

from .conftest import NOW, awaiting, bank, make_shop, pid

SAMPLES = Path(__file__).resolve().parent.parent / "data" / "samples"
needs_ocr = pytest.mark.skipif(not vision.available(), reason="沒有安裝圖片辨識")
SLIP = [("轉帳成功", 160, 20), ("轉帳金額", 20, 80), ("NT$ 1,000", 250, 80), ("轉出帳號", 20, 120), ("****-****-12345", 200, 120),
        ("轉入帳號", 20, 160), ("0000001112223", 220, 160), ("交易時間", 20, 200), ("2026/12/22 09:21:44", 180, 200),
        ("交易序號", 20, 240), ("9031170526", 240, 240)]


def lines(rows):
    return [Line(t, x, y, x + 16 * len(t), y + 24) for t, x, y in rows]


def picture(color=(200, 200, 200)):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (300, 300), color).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def fake_read(monkeypatch):
    """不跑真的辨識，直接指定圖片裡有什麼字。"""
    def use(rows):
        seen = lines(rows)
        kind = vision.Picture("slip", seen, slip=vision.read_slip(seen)) if vision.looks_like_slip(seen) else \
            vision.Picture("chat", seen, vision.read_chat(seen, 600))
        monkeypatch.setattr(vision, "read", lambda _: kind)
    return use


def swap(old, new):
    return [(new if t == old else t, x, y) for t, x, y in SLIP]


# ---------------------------------------------------------------- 讀截圖

def test_slip_fields():
    s = vision.read_slip(lines(SLIP))
    assert (s.amount, s.last5, s.to_last5) == (1000, "12345", "12223")
    assert (s.day, s.serial, s.failed) == ("2026-12-22", "9031170526", False)


def test_slip_label_above_value():
    s = vision.read_slip(lines([("轉帳金額", 20, 80), ("2,700 元", 20, 108), ("轉出帳號", 20, 150),
                                ("001234567813579", 20, 178)]))
    assert (s.amount, s.last5) == (2700, "13579")


def test_chat_keeps_customer_and_drops_seller():
    found = vision.read_chat(lines([("王小明", 60, 10), ("5斤兩盒", 85, 45), ("下午2:05", 260, 60), ("好的收到", 420, 100),
                                    ("0912345678", 85, 150)]), 600)
    assert [(m.sender, m.text) for m in found] == [("王小明", "5斤兩盒"), ("王小明", "0912345678")]


@needs_ocr
@pytest.mark.parametrize("name,amount,last5", [("slip_real.png", 2700, "24680"), ("slip_wrong_account.png", 1000, "70707")])
def test_real_ocr_slip(name, amount, last5):
    result = vision.read(vision.clean((SAMPLES / name).read_bytes())[0])
    assert result.kind == "slip" and (result.slip.amount, result.slip.last5) == (amount, last5)


@needs_ocr
def test_real_ocr_chat_becomes_draft(conn, shop):
    result = claims.take_image(conn, shop, (SAMPLES / "chat_order.png").read_bytes())
    assert result["drafts"] == 1
    order = orders.listing(conn, shop, "draft")[0]
    assert order["items"] == {pid(conn, shop, "巨峰3斤"): 2, pid(conn, shop, "果乾"): 1}
    assert order["phone"] == "0977-222-333" and "from_image" in {f["code"] for f in order["flags"]}
    assert claims.take_image(conn, shop, (SAMPLES / "chat_order.png").read_bytes())["skipped"] == 1


@pytest.mark.parametrize("data", [b"", b"not an image", b"\x89PNG\r\n\x1a\n" + b"0" * 50, b"<svg></svg>"])
def test_bad_files_are_explained(data):
    with pytest.raises(vision.ImageError):
        vision.clean(data)


def test_photo_location_is_removed():
    from PIL import Image
    raw, exif = io.BytesIO(), Image.Exif()
    exif[0x010E] = "secret place"
    Image.new("RGB", (100, 100)).save(raw, "JPEG", exif=exif)
    assert b"secret place" in raw.getvalue() and b"secret place" not in vision.clean(raw.getvalue())[0]


# ---------------------------------------------------------------- 假匯款

def test_screenshot_never_marks_order_paid(conn, shop, fake_read):
    oid = awaiting(conn, shop)
    fake_read(SLIP)
    claims.take_image(conn, shop, picture())
    claim = claims.pending(conn, shop)[0]
    assert claim["level"] == "wait" and [o["id"] for o in claim["options"]] == [oid]
    claims.link(conn, shop, claim["id"], oid)
    assert orders.get(conn, shop, oid)["status"] == "awaiting"
    with pytest.raises(orders.OrderError):
        orders.ship(conn, shop, oid)
    bank(conn, shop, (1000, "12345"))
    assert orders.get(conn, shop, oid)["status"] == "paid" and claims.pending(conn, shop)[0]["level"] == "good"


def test_warns_when_bank_shows_no_money(conn, shop, fake_read):
    oid = awaiting(conn, shop)
    fake_read(SLIP)
    claims.take_image(conn, shop, picture())
    claims.link(conn, shop, claims.pending(conn, shop)[0]["id"], oid)
    bank(conn, shop, (77, "00000"))  # 當天匯入：可能還沒入帳，不能急著說是假的
    assert claims.pending(conn, shop)[0]["level"] == "wait"
    clock.freeze(NOW + timedelta(days=2))
    bank(conn, shop, (88, "00000"))
    claim = claims.pending(conn, shop)[0]
    assert claim["level"] == "bad" and "先不要出貨" in claim["reason"]


def test_warns_wrong_receiving_account(conn, shop, fake_read):
    fake_read(swap("0000001112223", "0009998887776"))
    claims.take_image(conn, shop, picture())
    assert "不是你的" in claims.pending(conn, shop)[0]["reason"]


def test_warns_reused_screenshot_even_if_cropped(conn, shop, fake_read):
    fake_read(SLIP)
    claims.take_image(conn, shop, picture((1, 2, 3)))
    claims.take_image(conn, shop, picture((9, 9, 9)))  # 檔案不同，但交易序號一樣
    newest, oldest = claims.pending(conn, shop)
    assert "同一筆" in newest["reason"] and oldest["level"] == "wait"


def test_scheduled_transfer_is_not_payment(conn, shop, fake_read):
    fake_read(swap("轉帳成功", "預約轉帳成功"))
    claims.take_image(conn, shop, picture())
    assert claims.pending(conn, shop)[0]["level"] == "bad"


def test_images_are_private_and_expire(conn, shop, fake_read):
    fake_read(SLIP)
    claims.take_image(conn, shop, picture())
    clock.freeze(NOW + timedelta(days=31))
    claims.take_image(conn, shop, picture((5, 5, 5)))
    assert db.scalar(conn, "SELECT COUNT(*) FROM images") == 1
    assert len(claims.pending(conn, shop)) == 2  # 圖片刪了，比對紀錄還在


# ---------------------------------------------------------------- 老客人與學習

def history(conn, shop, items, sender="小美"):
    found = orders.Extraction("order", items, "陳美玲", "0922-333-444", "台中市西屯區台灣大道三段99號")
    oid = orders.create_draft(conn, shop, found, "paste", sender)
    orders.confirm(conn, shop, oid)
    money.record_cash(conn, shop, oid)
    clock.freeze(NOW + timedelta(days=5))
    return oid


def paste(conn, shop, text, sender="小美"):
    orders.take_messages(conn, shop, f"2026.12.27 星期日\n10:00 {sender} {text}")
    return orders.listing(conn, shop, "draft")[0]


def codes(order):
    return {f["code"] for f in order["flags"]}


def test_same_as_last_time_fills_everything(conn, shop):
    history(conn, shop, {pid(conn, shop): 2})
    order = paste(conn, shop, "跟上次一樣")
    assert order["items"] == {pid(conn, shop): 2} and order["phone"] == "0922-333-444" and "台中市" in order["address"]
    assert {"from_history", "old_address"} <= codes(order) and not order["blocked"]


def test_vague_product_uses_what_he_always_buys(conn, shop):
    history(conn, shop, {pid(conn, shop, "巨峰3斤"): 1})
    assert paste(conn, shop, "我要巨峰兩盒")["items"] == {pid(conn, shop, "巨峰3斤"): 2}


def test_vague_product_still_asks_when_he_bought_both(conn, shop):
    history(conn, shop, {pid(conn, shop): 1, pid(conn, shop, "巨峰3斤"): 1})
    assert "ambiguous" in codes(paste(conn, shop, "我要巨峰兩盒"))


def test_same_nickname_two_people_is_not_guessed(conn, shop):
    history(conn, shop, {pid(conn, shop): 2})
    awaiting(conn, shop, phone="0966000111", name="小美")
    assert paste(conn, shop, "跟上次一樣")["items"] == {}


def test_history_never_crosses_shops(conn, shop):
    history(conn, shop, {pid(conn, shop): 2})
    other = make_shop(conn, "別家", "b@example.com")
    assert paste(conn, other, "跟上次一樣 0922333444")["items"] == {}


def test_learns_word_after_two_corrections(conn, shop):
    from harvestloop import memory
    big = pid(conn, shop)
    for i in range(2):
        order = paste(conn, shop, f"我要大盒的 {i + 2}盒 091234567{i}", f"客人{i}")
        assert "leftover" in codes(order)
        orders.update(conn, shop, order["id"], {big: i + 2}, name="王", phone=f"091234567{i}", address="大村鄉中正路1號")
        orders.confirm(conn, shop, order["id"])
        assert len(memory.suggestions(conn, shop)) == i
    word = memory.suggestions(conn, shop)[0]["word"]
    memory.decide(conn, shop, word, big, True)
    assert "大盒" in word and paste(conn, shop, "大盒的 1盒 我要", "新客人")["items"] == {big: 1}


def test_old_database_is_upgraded(tmp_path):
    conn = db.connect(str(tmp_path / "old.db"))
    db.init(conn)
    for table, column, _ in db.NEW_COLUMNS:
        conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    db.init(conn)
    make_shop(conn, "店", "z@example.com")
    assert insights.loop(conn, 1)["inbox"]["count"] == 0
