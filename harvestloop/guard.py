"""三層把關。AI（或規則）說的話都只是草稿，不能直接變成訂單。

第一層 sanitize：只收商品清單裡有的東西，格式不對的欄位直接丟掉。
第二層 check   ：由系統檢查庫存、數量、聯絡資料、重複下單。金額永遠由系統算。
第三層 人工確認：在 orders.confirm()，賣家按下去才算數，有 block 就按不下去。
"""

from __future__ import annotations

import re

from . import text as T
from .parser import Extraction, Flag, Product


def sanitize(raw: dict, catalog: list[Product], message: str) -> Extraction:
    """第一層：把 AI 回傳的 JSON 變成可信的格式。多給的欄位（例如價格）完全不看。"""
    out = Extraction(parser="llm")
    known = {p.id for p in catalog}
    intent = raw.get("intent")
    out.intent = intent if intent in ("order", "payment", "change", "cancel", "question", "other") else "other"

    items = raw.get("items")
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        pid, qty = item.get("product_id"), item.get("qty")
        if isinstance(pid, bool) or isinstance(qty, bool) or not isinstance(pid, int) or not isinstance(qty, int):
            out.flag("ai_format", "AI 回傳的品項格式不對，已略過")
        elif pid not in known:
            out.flag("ai_unknown", "AI 提到清單上沒有的商品，已略過")
        elif not 1 <= qty <= 9999:
            out.flag("ai_format", "AI 回傳的數量不合理，已略過")
        else:
            out.items[pid] = out.items.get(pid, 0) + qty

    # 數量要在原文找得到根據，避免 AI 自己編
    body = T.normalize(message)
    seen = {T.cn_to_int(n) for n in re.findall(rf"\d+|[{T.CN_NUM}]{{1,3}}", body)}
    for qty in out.items.values():
        if qty not in seen:
            out.flag("ai_ungrounded", f"AI 說的數量 {qty} 在原文找不到，請確認")
    unclear = raw.get("unclear")
    if isinstance(unclear, str) and unclear.strip():
        out.flag("ai_unclear", "AI 不確定：" + unclear.strip()[:60])
    return out


def check(order: dict, catalog: dict[int, Product], duplicates: int = 0) -> list[Flag]:
    """第二層：不看是誰解析的，一律用同一套規則檢查。order 需有 items/name/phone/address/delivery。"""
    flags: list[Flag] = []
    if not order["items"]:
        flags.append(Flag("no_items", "還沒有品項", "block"))
    for pid, qty in order["items"].items():
        product = catalog.get(pid)
        if product is None:
            flags.append(Flag("unknown_product", "有品項已下架或不存在", "block"))
            continue
        if qty < 1:
            flags.append(Flag("bad_qty", f"「{product.name}」數量要大於 0", "block"))
        if product.stock is not None and qty > product.stock:
            flags.append(Flag("stock", f"「{product.name}」只剩 {product.stock}，訂了 {qty}", "block"))
        elif qty > product.max_qty:
            flags.append(Flag("big_qty", f"「{product.name}」一次訂 {qty}，比平常多，請確認"))
    if not order["name"]:
        flags.append(Flag("no_name", "缺收件人", "block"))
    if order["delivery"] == "home":
        if not order["phone"]:
            flags.append(Flag("no_phone", "缺電話", "block"))
        if not order["address"]:
            flags.append(Flag("no_address", "缺地址", "block"))
        elif re.search(r"澎湖|金門縣|連江縣|馬祖|琉球鄉|小琉球|綠島|蘭嶼", order["address"]):
            flags.append(Flag("island", "這是離島，運費可能不一樣，請先算好"))
        elif not re.search(r"號|門市|店", order["address"]):
            flags.append(Flag("short_address", "地址好像不完整（沒看到門牌或門市）"))
    if order["phone"] and not re.fullmatch(r"0\d{8,9}", T.digits(order["phone"])):
        flags.append(Flag("bad_phone", "電話位數不對", "block"))
    if duplicates:
        flags.append(Flag("duplicate", "這個電話兩天內訂過一樣的東西，可能重複"))
    return flags


def total(items: dict[int, int], catalog: dict[int, Product], delivery: str,
          shipping_fee: int, free_over: int) -> tuple[int, int, int]:
    """金額只從商品定價算。回傳（小計, 運費, 總額）。free_over=0 表示沒有免運門檻。"""
    subtotal = sum(catalog[pid].price * qty for pid, qty in items.items())
    free = delivery == "pickup" or (free_over > 0 and subtotal >= free_over)
    shipping = 0 if free or not items else shipping_fee
    return subtotal, shipping, subtotal + shipping
