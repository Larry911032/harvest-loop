"""簡單模式：給不習慣用電腦的長輩。

原則寫在這裡，改的時候請守住（tests/test_easy.py 會檢查）：
- 一個畫面只問一件事，選擇不超過 5 個。
- 用平常講話的詞，不出現「草稿、對帳、明細」。
- 每個動作都能按「按錯了」退回。
- 需要打字的地方，一定同時提供「打電話問」或「叫家人幫忙」。
- 背後呼叫的是跟完整版同一套規則，沒有任何檢查被省略。
"""

from __future__ import annotations

import json
import re
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Form, HTTPException, Request

from .. import auth, claims, db, insights, money, orders, wording
from .. import text as T
from .deps import COOKIE, HTTPS, AnyShop, Conn, base_url, go, page

router = APIRouter(prefix="/easy")
Text = Annotated[str, Form()]


def screen(request: Request, shop, name: str, **data):
    return page(request, f"easy_{name}.html", shop=shop, **data)


def share(text: str) -> str:
    """LINE 官方的分享網址：打開 LINE 讓使用者自己選要傳給誰，不會自動送出。"""
    return "https://line.me/R/share?text=" + quote(text, safe="")


LOST = "「收成」打不開了，請你再傳一次給我。"


def _skip(value: str) -> set[str]:
    return set(re.findall(r"[omc]\d+", value)[:200])


def _waiting(conn, shop_id: int, status: str) -> list[dict]:
    return [o for o in orders.listing(conn, shop_id, status) if not o["needs_help"]]


# ---------------------------------------------------------------- 進來與首頁

@router.get("/enter/{token}")
def enter(request: Request, conn: Conn, token: str):
    """只顯示歡迎畫面。LINE 會預先讀取連結，所以不能在這裡就用掉。

    用過的連結，在同一支手機再點一次要直接進去：長輩只會回去點 LINE 裡的同一個連結。
    """
    shop = auth.invite_shop(conn, token)
    if shop is None and auth.session_shop(conn, request.cookies.get(COOKIE)):
        return go("/easy")
    return page(request, "easy_enter.html", shop=shop, line=share(LOST))


@router.post("/enter/{token}")
def enter_now(request: Request, conn: Conn, token: str):
    session = auth.use_invite(conn, token)
    if session is None:
        return page(request, "easy_enter.html", shop=None, line=share(LOST))
    return _stay(go("/easy"), session)


def _stay(reply, session: str):
    reply.set_cookie(COOKIE, session, max_age=auth.EASY_DAYS * 86400, httponly=True, samesite="lax", secure=HTTPS)
    return reply


@router.get("")
def home(request: Request, conn: Conn, shop: AnyShop):
    sid = shop["id"]
    todo = db.scalar(conn, "SELECT COUNT(*) FROM messages WHERE shop_id=? AND status='todo'", sid)
    reply = screen(request, shop, "home", new=len(_waiting(conn, sid, "draft")) + todo,
                   owed=len(_waiting(conn, sid, "awaiting")), ship=len(_waiting(conn, sid, "paid")))
    if shop["easy_only"]:  # 有在用就自動延長，下一季打開不用重新來過
        auth.extend_easy(conn, request.cookies[COOKIE])
        _stay(reply, request.cookies[COOKIE])
    return reply


@router.get("/add")
def add(request: Request, shop: AnyShop):
    return screen(request, shop, "add")


@router.post("/add")
def add_text(conn: Conn, shop: AnyShop, blob: Text = ""):
    if not blob.strip():
        return go("/easy/add", "還沒有貼上東西", bad=True)
    if not orders.catalog(conn, shop["id"]):
        return go("/easy", "還沒放上賣的東西，請家人先幫忙弄", bad=True)
    found = orders.take_messages(conn, shop["id"], blob)
    return go("/easy", "好了，放進來了" if found["drafts"] or found["todo"] else "這個之前放過了")


# ---------------------------------------------------------------- 新訂單

def _question(order: dict, products: dict) -> dict:
    """這張單現在該問哪一件事。一次只問一件，問完再問下一件。"""
    codes = {f["code"]: f["text"] for f in order["flags"] if f["level"] == "block"}
    unclear = json.loads(order["unclear"])
    if unclear:
        options = [products[p] for p in unclear[0][0] if p in products]
        if 2 <= len(options) <= 3:
            return {"kind": "which", "options": options, "qty": unclear[0][1] or 1}
    if "stock" in codes:
        return {"kind": "fix", "title": "東西不夠", "detail": codes["stock"]}
    if "multi_recipient" in codes:
        return {"kind": "fix", "title": "要寄兩個地方", "detail": "要分成兩張單，請按「叫家人幫忙」"}
    if codes.keys() & {"no_items", "ambiguous", "same_as_before", "everything", "unknown_product"}:
        return {"kind": "fix", "title": "看不出來他要什麼", "detail": "請你自己選要幾份"}
    if any(f["code"] == "keep" for f in order["flags"]):
        return {"kind": "keep"}
    missing = [word for code, word in (("no_name", "名字"), ("no_phone", "電話"), ("bad_phone", "電話"), ("no_address", "地址"))
               if code in codes]
    if missing:
        return {"kind": "contact", "title": "少了" + "和".join(dict.fromkeys(missing)), "detail": "要問客人才知道"}
    return {"kind": "yes", "notes": [f["text"] for f in order["flags"]][:3]}


@router.get("/orders")
def new_orders(request: Request, conn: Conn, shop: AnyShop, skip: str = ""):
    sid, skipped = shop["id"], _skip(skip)
    products = {p.id: p for p in orders.catalog(conn, sid)}
    for order in _waiting(conn, sid, "draft"):
        if f"o{order['id']}" in skipped:
            continue
        source = db.one(conn, "SELECT m.body, i.id AS picture FROM messages m LEFT JOIN images i ON i.id=m.image_id"
                              " WHERE m.id=?", order["message_id"])
        return screen(request, shop, "order", order=order, source=source, ask=_question(order, products), skip=skip,
                      units={p.id: p.unit for p in products.values()})
    for message in db.rows(conn, "SELECT * FROM messages WHERE shop_id=? AND status='todo' ORDER BY id DESC", sid):
        if f"m{message['id']}" not in skipped:
            return screen(request, shop, "message", message=message, skip=skip)
    return screen(request, shop, "done", title="新訂單看完了")


@router.post("/orders/{order_id}/which")
def which(conn: Conn, shop: AnyShop, order_id: int, product_id: Annotated[int, Form()]):
    orders.choose(conn, shop["id"], order_id, product_id)
    return go("/easy/orders")


@router.post("/orders/{order_id}/keep")
def keep(conn: Conn, shop: AnyShop, order_id: int, keep: Text = ""):
    orders.set_keep(conn, shop["id"], order_id, keep)
    return go("/easy/orders")


@router.post("/orders/{order_id}/yes")
def accept(conn: Conn, shop: AnyShop, order_id: int):
    orders.confirm(conn, shop["id"], order_id)
    money.run_auto(conn, money.ledger_of(shop["id"]))
    return go(f"/easy/orders/{order_id}/tell")


@router.get("/orders/{order_id}/tell")
def tell(request: Request, conn: Conn, shop: AnyShop, order_id: int):
    order = orders.get(conn, shop["id"], order_id)
    if order["status"] == "draft":
        return go("/easy/orders")
    say = wording.confirmed(shop, order, f"{base_url(request)}/o/{order['token']}")
    return screen(request, shop, "tell", order=order, line=share(say), ready=bool(shop["bank_account"]))


@router.post("/orders/{order_id}/undo")
def undo_accept(conn: Conn, shop: AnyShop, order_id: int):
    orders.reopen(conn, shop["id"], order_id)
    return go("/easy/orders", "退回來了，還沒接這張單")


@router.get("/orders/{order_id}/edit")
def edit(request: Request, conn: Conn, shop: AnyShop, order_id: int):
    order = orders.get(conn, shop["id"], order_id)
    if order["status"] != "draft":
        return go("/easy/orders")
    return screen(request, shop, "edit", order=order, products=orders.catalog(conn, shop["id"]))


@router.post("/orders/{order_id}/edit")
async def edit_save(request: Request, conn: Conn, shop: AnyShop, order_id: int):
    form = await request.form()
    items = {int(k[4:]): int(v) for k, v in form.items()
             if k.startswith("qty_") and k[4:].isdigit() and str(v).isdigit() and 0 < int(v) <= 9999}
    fields = {k: str(form[k]) for k in ("name", "phone", "address", "delivery", "keep", "ship_date", "date_is") if k in form}
    if "address" in fields:
        fields["address"] = T.normalize(fields["address"])
    orders.update(conn, shop["id"], order_id, items, **fields)
    return go("/easy/orders", "改好了，再看一次對不對")


@router.post("/orders/{order_id}/no")
def refuse(conn: Conn, shop: AnyShop, order_id: int):
    orders.cancel(conn, shop["id"], order_id)
    return go("/easy/orders", "這張不接了")


@router.post("/messages/{message_id}/{action}")
def message(conn: Conn, shop: AnyShop, message_id: int, action: str):
    if action == "order":
        orders.message_to_draft(conn, shop["id"], message_id)
    elif action == "seen":
        conn.execute("UPDATE messages SET status='done' WHERE id=? AND shop_id=?", (message_id, shop["id"]))
    else:
        raise HTTPException(404)
    return go("/easy/orders")


# ---------------------------------------------------------------- 錢

def _hint(conn, shop_id: int) -> dict[int, dict]:
    """銀行那邊可能是哪張單的錢。只取「一筆錢對一張單」的，其他情況留給家人。"""
    return {d["targets"][0]: d for d in reversed(money.pending(conn, money.ledger_of(shop_id))) if len(d["targets"]) == 1}


def _plain(reason: str) -> str:
    """把系統的說法換成平常講的話。"""
    for sign, words in (("不是你的", "錢是匯到別人的帳號，不是匯給你"), ("同一筆", "這張照片之前用過了"),
                        ("還沒匯出", "錢還沒有匯出來"), ("找不到這筆錢", "銀行裡沒有這筆錢")):
        if sign in reason:
            return words
    return "這張照片怪怪的，請叫家人看"


def _compare(order: dict, deposit: dict) -> str:
    gap = order["due"] - deposit["amount"]
    ending = f"，少了 {gap:,} 元" if gap > 0 else f"，多了 {-gap:,} 元" if gap < 0 else "，金額一樣"
    return f"{order['name']}要付 {order['due']:,} 元{ending}。"


@router.get("/money")
def owed(request: Request, conn: Conn, shop: AnyShop, skip: str = ""):
    sid, skipped = shop["id"], _skip(skip)
    for claim in claims.pending(conn, sid):
        if claim["level"] == "bad" and f"c{claim['id']}" not in skipped:
            return screen(request, shop, "warning", claim=claim, why=_plain(claim["reason"]), skip=skip)
    hints, late = _hint(conn, sid), {r["id"] for r in insights.overdue(conn, sid)}
    waiting = sorted(_waiting(conn, sid, "awaiting"), key=lambda o: (o["id"] not in hints, o["confirmed_at"]))
    for order in waiting:
        if f"o{order['id']}" not in skipped:
            hint = hints.get(order["id"])
            return screen(request, shop, "money", order=order, hint=hint, skip=skip, late=order["id"] in late and not hint,
                          compare=_compare(order, hint) if hint else "")
    return screen(request, shop, "done", title="錢都看完了")


@router.get("/money/{order_id}/notyet")
def not_yet(request: Request, conn: Conn, shop: AnyShop, order_id: int, skip: str = ""):
    order = orders.get(conn, shop["id"], order_id)
    if order["status"] != "awaiting":
        return go("/easy/money")
    say = wording.reminder(order, f"{base_url(request)}/o/{order['token']}")
    return screen(request, shop, "remind", order=order, line=share(say), skip=skip)


@router.post("/money/{order_id}/yes")
def received(request: Request, conn: Conn, shop: AnyShop, order_id: int):
    sid = shop["id"]
    hint = _hint(conn, sid).get(order_id)
    if hint:
        money.settle(conn, money.ledger_of(sid), hint["id"], [order_id])
    else:
        money.record_cash(conn, sid, order_id)
    order = orders.get(conn, sid, order_id)
    note = f"{order['name']}的錢收到了" if not order["due"] else f"記下來了，{order['name']}還差 {order['due']:,} 元"
    return screen(request, shop, "ok", title=note, undo=f"/easy/money/{order_id}/undo", again="/easy/money")


@router.post("/money/{order_id}/undo")
def undo_received(conn: Conn, shop: AnyShop, order_id: int):
    money.unsettle(conn, shop["id"], order_id)
    return go("/easy/money", "退回來了，還沒收到這筆錢")


@router.post("/money/{order_id}/reminded")
def reminded(conn: Conn, shop: AnyShop, order_id: int):
    orders.remind(conn, shop["id"], order_id)
    return go("/easy/money", "記下來了，過兩天再看")


# ---------------------------------------------------------------- 寄貨

@router.get("/ship")
def ship(request: Request, conn: Conn, shop: AnyShop, skip: str = ""):
    skipped = _skip(skip)
    ready = sorted(_waiting(conn, shop["id"], "paid"), key=lambda o: (o["ship_date"] or "9999", o["id"]))
    for order in ready:
        if f"o{order['id']}" not in skipped:
            return screen(request, shop, "ship", order=order, skip=skip, totals=orders.packing(ready), left=len(ready))
    return screen(request, shop, "done", title="沒有要寄的了")


@router.post("/ship/{order_id}/yes")
def shipped(request: Request, conn: Conn, shop: AnyShop, order_id: int):
    orders.ship(conn, shop["id"], order_id)
    order = orders.get(conn, shop["id"], order_id)
    return screen(request, shop, "ok", title=f"{order['name']}的寄出去了", undo=f"/easy/ship/{order_id}/undo",
                  again="/easy/ship", line=share(wording.shipped(order)))


@router.post("/ship/{order_id}/undo")
def undo_shipped(conn: Conn, shop: AnyShop, order_id: int):
    orders.unship(conn, shop["id"], order_id)
    return go("/easy/ship", "退回來了，還沒寄")


# ---------------------------------------------------------------- 叫家人幫忙

@router.post("/help/{order_id}")
def family(request: Request, conn: Conn, shop: AnyShop, order_id: int):
    order = orders.ask_help(conn, shop["id"], order_id)
    # 只寫姓氏，免得不小心傳錯人時洩漏客人資料
    say = f"幫我看一下「收成」裡面{T.mask_name(order['name']) or '那張'}的單，我看不懂。"
    return screen(request, shop, "ok", title="好，這張交給家人", undo="", again="/easy", line=share(say), family=True)
