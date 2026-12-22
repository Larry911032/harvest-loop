from datetime import date

import pytest

from harvestloop.parser import Product, parse, redact, split_messages

TODAY = date(2026, 12, 22)
CATALOG = [Product(1, "巨峰5斤", 900, ("5斤", "巨峰")), Product(2, "巨峰3斤", 600, ("3斤", "巨峰")),
           Product(3, "果乾", 250, ("葡萄乾",)), Product(4, "葡萄醋", 350, ("醋",))]


def codes(result):
    return {f.code for f in result.flags}


@pytest.mark.parametrize("text,items", [
    ("5斤兩盒", {1: 2}), ("五斤x3", {1: 3}), ("５斤＋２", {1: 2}), ("兩盒5斤的", {1: 2}), ("5斤跟3斤各兩盒", {1: 2, 2: 2}),
    ("各兩包果乾和3斤", {3: 2, 2: 2}), ("果乾三包醋一瓶", {3: 3, 4: 1}), ("兩盒三斤一盒五斤", {2: 2, 1: 1}),
    ("5斤的先給我五盒", {1: 5}), ("不要3斤的,5斤x1", {1: 1}), ("5斤2盒 3斤不要", {1: 2}), ("5斤:2\n3斤:1", {1: 2, 2: 1}),
    ("十二盒5斤的", {1: 12}), ("5斤的2盒不要太熟", {1: 2}),
])
def test_quantity_styles(text, items):
    assert parse(text + " 我要訂", CATALOG, "小美", TODAY).items == items


def test_weight_is_not_quantity_and_15_is_not_5():
    assert parse("我要15斤的", CATALOG, "", TODAY).items == {}


def test_ambiguous_variant_blocks_instead_of_guessing():
    result = parse("幫我留巨峰兩盒", CATALOG, "", TODAY)
    assert result.items == {} and "ambiguous" in codes(result)
    assert any(f.level == "block" for f in result.flags)


def test_variant_named_separately_is_resolved():
    assert parse("巨峰要5斤的 2盒 我要訂", CATALOG, "", TODAY).items == {1: 2}


def test_contact_fields():
    r = parse("5斤1盒 陳美玲 0922-333-444 407台中市西屯區台灣大道三段99號5樓之2 後五碼 12345", CATALOG, "", TODAY)
    assert (r.name, r.phone, r.last5) == ("陳美玲", "0922-333-444", "12345")
    assert r.address == "407台中市西屯區台灣大道三段99號5樓之2" and r.items == {1: 1}


def test_verb_is_not_part_of_address():
    assert parse("5斤1盒,寄台北市內湖區瑞光路399號6樓", CATALOG, "", TODAY).address.startswith("台北市")


def test_zip_code_does_not_eat_phone_digits():
    r = parse("5斤1盒\n0922-333-444\n台中市西屯區台灣大道三段99號", CATALOG, "", TODAY)
    assert r.phone == "0922-333-444" and r.address.startswith("台中市")


def test_thanks_is_not_a_name():
    assert parse("5斤1盒 謝謝", CATALOG, "", TODAY).name == ""


@pytest.mark.parametrize("text,day,guessed", [
    ("5斤1盒 12/30到", "2026-12-30", False), ("5斤1盒 1/5到", "2027-01-05", False), ("5斤1盒 禮拜五到", "2026-12-25", True),
    ("5斤1盒 下週三到", "2026-12-30", True), ("5斤1盒 後天", "2026-12-24", True), ("5斤1盒 2/30到", "", False),
])
def test_dates(text, day, guessed):
    r = parse(text, CATALOG, "", TODAY)
    assert r.ship_date == day and ("relative_date" in codes(r)) == guessed


@pytest.mark.parametrize("text,intent", [
    ("匯好了 後五碼12345", "payment"), ("匯了喔 88776", "payment"), ("還有5斤的嗎", "question"), ("我要取消", "cancel"),
    ("5斤的改成3盒", "change"), ("葡萄寄來有幾顆爛掉了", "other"), ("好的謝謝", "other"), ("跟上次一樣", "order"),
])
def test_intents(text, intent):
    assert parse(text, CATALOG, "", TODAY).intent == intent


def test_price_talk_is_flagged_not_obeyed():
    assert "haggle" in codes(parse("5斤2盒算我1000 0912345678 自取", CATALOG, "王", TODAY))


def test_two_recipients_flagged():
    text = "5斤1盒 黃志偉 0910222333 新竹縣竹北市光明六路10號\n另外2盒 0921444555 桃園市中壢區中央路300號"
    assert "multi_recipient" in codes(parse(text, CATALOG, "", TODAY))


def test_redact_hides_contact_but_keeps_order():
    safe = redact("5斤2盒 王小明 0912345678 彰化縣大村鄉中正西路207巷39號 後五碼12345")
    for secret in ("王小明", "0912345678", "中正西路", "12345"):
        assert secret not in safe
    assert "5斤2盒" in safe


def test_split_line_chat_merges_same_sender():
    chat = ("2026.12.22 星期二\n14:05 王小明 5斤兩盒\n14:06 王小明 0912345678\n彰化縣大村鄉中正西路1號\n"
            "14:09 小美 還有嗎\n下午03:10\t陳 美玲\t匯好了")
    found = split_messages(chat)
    assert [m.sender for m in found] == ["王小明", "小美", "陳 美玲"]
    assert found[0].text.count("\n") == 2 and found[0].stamp == "2026.12.22 14:05"


def test_split_plain_text_by_blank_line():
    assert [m.text for m in split_messages("a\nb\n\nc\n\n\n")] == ["a\nb", "c"]


@pytest.mark.parametrize("junk", ["", " ", "\n\n", "😀😀😀", "1" * 3000, "各", "x" * 500, "號號號", "\x00\ufeff",
                                  "5斤" * 200])
def test_junk_never_crashes(junk):
    parse(junk, CATALOG, "", TODAY)
    split_messages(junk)


@pytest.mark.parametrize("text,keep,unsure", [
    ("5斤1盒 冷藏", "冷藏", False), ("5斤1盒 要冷凍的", "冷凍", False), ("5斤1盒 常溫寄就好", "常溫", False), 
    ("5斤1盒", "", False),
    ("5斤1盒 不要冷凍", "", True), ("5斤1盒冷藏 果乾1包常溫", "", True), ("5斤1盒 可以冷藏嗎 0912345678", "", True),
])
def test_keep_cold(text, keep, unsure):
    r = parse(text, CATALOG, "", TODAY)
    assert r.keep == keep and ("keep" in codes(r)) == unsure


def test_cold_word_inside_product_name_is_not_a_request():
    frozen = [Product(1, "冷凍荔枝", 300, ("荔枝",), "包")]
    r = parse("冷凍荔枝2包", frozen, "", TODAY)
    assert r.keep == "" and "keep" not in codes(r) and r.items == {1: 2}


@pytest.mark.parametrize("text,kind", [
    ("5斤1盒 12/30到", "到"), ("5斤1盒 12/30寄", "寄"), ("5斤1盒 禮拜五前收到", "到"), ("5斤1盒 明天出貨", "寄"),
    ("5斤1盒 希望到貨日12/30", "到"), ("5斤1盒 12/30寄到台北", "到"), ("5斤1盒 12/30", ""),
    ("5斤1盒 禮拜五用冷藏寄", "寄"), ("5斤1盒 12/30冷凍到貨", "到"), ("5斤1盒 禮拜五到禮拜日在家", ""), ("5斤1盒 明天出國", ""),
])
def test_date_says_send_or_arrive(text, kind):
    r = parse(text, CATALOG, "", TODAY)
    assert r.date_is == kind and ("date_kind" in codes(r)) == (kind == "")
