import json

import httpx

from harvestloop import guard, llm
from harvestloop.parser import Extraction, Product, parse

CATALOG = [Product(1, "巨峰5斤", 900, ("5斤", "巨峰"), stock=5), Product(2, "巨峰3斤", 600, ("3斤", "巨峰"))]
CHAIN = [llm.Provider("https://one.test/v1", "m1", "k"), llm.Provider("https://two.test/v1", "m2")]


def order(**changes):
    base = {"items": {1: 1}, "name": "王", "phone": "0912-345-678", "address": "大村鄉中正路1號", "delivery": "home"}
    return base | changes


def codes(flags):
    return {f.code for f in flags}


def test_sanitize_drops_unknown_products_prices_and_bad_types():
    raw = {"intent": "order", "total": 0, "items": [
        {"product_id": 1, "qty": 2, "price": 1}, {"product_id": 99, "qty": 1}, {"product_id": "1", "qty": 1},
        {"product_id": 2, "qty": -5}, {"product_id": True, "qty": 1}, "junk"]}
    out = guard.sanitize(raw, CATALOG, "5斤兩盒")
    assert out.items == {1: 2} and {"ai_unknown", "ai_format"} <= codes(out.flags)


def test_sanitize_flags_quantity_not_in_message():
    assert "ai_ungrounded" in codes(guard.sanitize({"items": [{"product_id": 1, "qty": 7}]}, CATALOG, "5斤兩盒").flags)


def test_sanitize_survives_nonsense():
    for raw in ({}, {"items": None}, {"intent": 5, "items": {"a": 1}}, {"unclear": ["x"]}):
        guard.sanitize(raw, CATALOG, "x")


def test_check_blocks_missing_and_oversell():
    known = {p.id: p for p in CATALOG}
    assert guard.check(order(), known) == []
    assert codes(guard.check(order(items={1: 6}), known)) == {"stock"}
    assert codes(guard.check(order(items={}, name="", phone="", address=""), known)) == \
        {"no_items", "no_name", "no_phone", "no_address"}
    assert guard.check(order(delivery="pickup", address=""), known) == []
    assert "bad_phone" in codes(guard.check(order(phone="0912"), known))


def test_total_only_uses_catalog_price():
    known = {p.id: p for p in CATALOG}
    assert guard.total({1: 2}, known, "home", 100, 2000) == (1800, 100, 1900)
    assert guard.total({1: 3}, known, "home", 100, 2000) == (2700, 0, 2700)
    assert guard.total({1: 1}, known, "pickup", 100, 0) == (900, 0, 900)


def reply(content):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def run(text, handler):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return llm.refine(text, CATALOG, parse(text, CATALOG, "小美"), CHAIN, client)


def test_personal_data_never_leaves():
    sent = []

    def handler(request):
        sent.append(request.content.decode())
        return reply('{"intent":"order","items":[]}')

    run("巨峰兩盒 王小明 0912345678 彰化縣大村鄉中正西路207巷39號", handler)
    body = json.loads(sent[0])["messages"][1]["content"]
    assert "0912345678" not in body and "中正西路" not in body and "王小明" not in body


def test_falls_back_to_second_provider_then_to_rules():
    def second_ok(request):
        if request.url.host == "one.test":
            return httpx.Response(503)
        return reply('```json\n{"intent":"order","items":[{"product_id":1,"qty":2}]}\n```')

    result = run("我要巨峰兩盒", second_ok)
    assert result.items == {1: 2} and "ai_filled" in codes(result.flags) and "ambiguous" not in codes(result.flags)

    for bad in (lambda r: httpx.Response(500), lambda r: reply("抱歉我不會"), lambda r: reply("[1]"),
                lambda r: httpx.Response(200, json={})):
        result = run("我要巨峰兩盒", bad)
        assert {"ai_down", "ambiguous"} <= codes(result.flags)


def test_disagreement_goes_to_human():
    result = run("5斤兩盒 0912345678 自取", lambda r: reply('{"intent":"order","items":[{"product_id":2,"qty":2}]}'))
    assert result.items == {1: 2} and "disagree" in codes(result.flags)


def test_no_provider_means_no_change():
    base = Extraction("order", {1: 1})
    assert llm.refine("x", CATALOG, base, []) is base
