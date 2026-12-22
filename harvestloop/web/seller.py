"""賣家後台。頁面順序就是閉環的順序：收單 → 收款 → 出貨 → 回購。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response

from .. import auth, claims, clock, db, insights, memory, money, orders, plans, support, vision, wording
from .. import text as T
from ..parser import Extraction
from .deps import AnyShop, Conn, Shop, base_url, go, seller_page

router = APIRouter(prefix="/app")
Text = Annotated[str, Form()]
MAX_FILE = 2_000_000
MAX_IMAGES = 10


def _links(request: Request, shop, order: dict) -> dict:
    link = f"{base_url(request)}/o/{order['token']}"
    return {**order, "link": link, "say_confirmed": wording.confirmed(shop, order, link),
            "say_reminder": wording.reminder(order, link), "say_shipped": wording.shipped(order)}


@router.get("")
def today(request: Request, conn: Conn, shop: Shop):
    sid = shop["id"]
    todo = {
        "drafts": db.scalar(conn, "SELECT COUNT(*) FROM orders WHERE shop_id=? AND status='draft'", sid),
        "messages": db.scalar(conn, "SELECT COUNT(*) FROM messages WHERE shop_id=? AND status='todo'", sid),
        "help": db.rows(conn, "SELECT * FROM orders WHERE shop_id=? AND needs_help=1 AND status IN"
                              " ('draft','awaiting','paid')", sid),
        "deposits": len(money.pending(conn, money.ledger_of(sid))),
        "overdue": money.to_remind(conn, sid),
        "low": db.rows(conn, "SELECT * FROM products WHERE shop_id=? AND active=1 AND stock IS NOT NULL AND stock<=5"
                             " ORDER BY stock", sid),
    }
    return seller_page(request, conn, shop, "today.html", "today", todo=todo, month=insights.month(conn, sid),
                       has_products=bool(orders.catalog(conn, sid)))


# ---------------------------------------------------------------- 收單

@router.get("/inbox")
def inbox(request: Request, conn: Conn, shop: Shop):
    drafts = orders.listing(conn, shop["id"], "draft")
    for d in drafts:
        source = db.one(conn, "SELECT m.body, i.id AS picture FROM messages m LEFT JOIN images i ON i.id=m.image_id"
                              " WHERE m.id=?", d["message_id"])
        d["body"], d["picture"] = (source["body"], source["picture"]) if source else ("", None)
    messages = []
    for m in db.rows(conn, "SELECT * FROM messages WHERE shop_id=? AND status='todo' ORDER BY id DESC LIMIT 100",
                     shop["id"]):
        related = db.rows(conn, "SELECT * FROM orders WHERE shop_id=? AND sender=? AND sender<>'' AND status='awaiting'"
                                " ORDER BY id DESC LIMIT 5", shop["id"], m["sender"])
        messages.append({**dict(m), "orders": related})
    return seller_page(request, conn, shop, "inbox.html", "inbox", drafts=drafts, messages=messages,
                       products=orders.catalog(conn, shop["id"]), lessons=memory.suggestions(conn, shop["id"]),
                       can_read=vision.available())


@router.post("/inbox/images")
def upload(conn: Conn, shop: AnyShop, files: Annotated[list[UploadFile], File()], text: Text = ""):
    """上傳圖片，或從手機「分享」進來。一張讀不出來不影響其他張。"""
    if shop["easy_only"] and not orders.catalog(conn, shop["id"]):
        return go("/easy", "還沒放上賣的東西，請家人先幫忙弄", bad=True)
    if not orders.catalog(conn, shop["id"]):
        return go("/app/products", "請先放上商品，系統才看得懂客人在訂什麼", bad=True)
    total, problems = {"drafts": 0, "todo": 0, "skipped": 0, "slips": 0}, []
    files = [f for f in files if f.filename or f.size]
    if text.strip():
        for key, value in orders.take_messages(conn, shop["id"], text).items():
            total[key] += value
    elif not files:
        return go("/easy/add" if shop["easy_only"] else "/app/inbox", "還沒選圖片", bad=True)
    for file in files[:MAX_IMAGES]:
        try:
            for key, value in claims.take_image(conn, shop["id"], file.file.read(vision.MAX_BYTES + 1)).items():
                total[key] += value
        except vision.ImageError as error:
            problems.append(str(error))
    if len(files) > MAX_IMAGES:
        problems.append(f"一次最多 {MAX_IMAGES} 張，後面的請再傳一次")
    words = {"drafts": "{} 張草稿", "slips": "{} 張轉帳截圖", "todo": "{} 則其他訊息", "skipped": "{} 則之前讀過"}
    parts = [words[k].format(v) for k, v in total.items() if v]
    message = "讀到 " + "、".join(parts) + "。" if parts else ""
    if shop["easy_only"]:
        done = "好了，照片讀進來了" if total["drafts"] or total["slips"] or total["todo"] else "這張之前放過了"
        return go("/easy", done if parts else "這張照片看不清楚，請換一張或叫家人幫忙", bad=not parts)
    only_slips = total["slips"] and not (total["drafts"] or total["todo"])
    return go("/app/money#claims" if only_slips else "/app/inbox", message + "；".join(dict.fromkeys(problems)),
              bad=not parts)


@router.post("/share")
def share_fallback():
    """正常情況由 sw.js 接手；還沒啟動完成時請使用者再試一次。"""
    return go("/app/inbox", "還沒準備好接收分享，請再分享一次", bad=True)


@router.get("/images/{image_id}")
def image(conn: Conn, shop: AnyShop, image_id: int):
    data = db.scalar(conn, "SELECT jpeg FROM images WHERE id=? AND shop_id=?", image_id, shop["id"])
    if data is None:
        raise HTTPException(404)
    return Response(data, media_type="image/jpeg")


@router.post("/lessons")
def lesson(conn: Conn, shop: Shop, word: Text, product_id: Annotated[int, Form()], accept: Text = ""):
    memory.decide(conn, shop["id"], word, product_id, accept == "1")
    return go("/app/inbox", f"記住了，以後看到「{word}」就知道是什麼" if accept == "1" else "好，不記")


@router.post("/claims/{claim_id}/{action}")
def claim_action(conn: Conn, shop: Shop, claim_id: int, action: str, order_id: Annotated[int, Form()] = 0):
    if action == "link":
        claims.link(conn, shop["id"], claim_id, order_id)
        return go("/app/money#claims", "已記到這張單。等銀行明細進來就會自動對上。")
    if action == "close":
        claims.close(conn, shop["id"], claim_id)
        return go("/app/money#claims", "已收起")
    raise HTTPException(404)


@router.post("/inbox")
def paste(conn: Conn, shop: Shop, blob: Text = ""):
    if not blob.strip():
        return go("/app/inbox", "還沒貼上任何訊息", bad=True)
    if not orders.catalog(conn, shop["id"]):
        return go("/app/products", "請先放上商品，系統才看得懂客人在訂什麼", bad=True)
    r = orders.take_messages(conn, shop["id"], blob)
    parts = [f"整理出 {r['drafts']} 張草稿"]
    if r["todo"]:
        parts.append(f"{r['todo']} 則不是訂單，放在下面")
    if r["skipped"]:
        parts.append(f"{r['skipped']} 則之前貼過，已略過")
    return go("/app/inbox", "，".join(parts) + "。")


@router.post("/inbox/new")
def manual(conn: Conn, shop: Shop):
    orders.create_draft(conn, shop["id"], Extraction("order", parser="manual"), "manual")
    return go("/app/inbox", "開了一張空白草稿")


@router.post("/messages/{message_id}/{action}")
def handle_message(conn: Conn, shop: Shop, message_id: int, action: str, order_id: Annotated[int, Form()] = 0):
    row = db.one(conn, "SELECT * FROM messages WHERE id=? AND shop_id=? AND status='todo'", message_id, shop["id"])
    if row is None:
        return go("/app/inbox", "這則已經處理過了", bad=True)
    if action == "draft":
        orders.message_to_draft(conn, shop["id"], message_id)
        return go("/app/inbox", "已改成草稿")
    if action == "last5":
        orders.set_last5(conn, shop["id"], order_id, row["last5"], "來自訊息")
        money.run_auto(conn, money.ledger_of(shop["id"]))
    elif action != "done":
        raise HTTPException(404)
    conn.execute("UPDATE messages SET status='done' WHERE id=?", (message_id,))
    return go("/app/inbox", "已處理")


@router.post("/drafts/{order_id}")
async def save_draft(request: Request, conn: Conn, shop: Shop, order_id: int):
    form = await request.form()
    items = {int(k[4:]): int(v) for k, v in form.items()
             if k.startswith("qty_") and k[4:].isdigit() and str(v).isdigit() and 0 < int(v) <= 9999}
    fields = {k: T.normalize(str(form.get(k, ""))) if k == "address" else str(form.get(k, "")) for k in orders.FIELDS}
    before = orders.get(conn, shop["id"], order_id)
    if form.get("then") == "confirm" and items == before["items"] and any(
            f["level"] == "block" and f["code"] in orders.MUST_RESOLVE for f in before["flags"]):
        return go(f"/app/inbox#d{order_id}", "客人有品項沒講清楚，請先選好數量再確認（不需要的話，先按儲存）", bad=True)
    saved = orders.update(conn, shop["id"], order_id, items, **fields)
    if form.get("then") != "confirm":
        return go(f"/app/inbox#d{order_id}", "已儲存")
    try:
        done = orders.confirm(conn, shop["id"], order_id)
    except orders.OrderError as error:
        return go(f"/app/inbox#d{order_id}", str(error), bad=True)
    money.run_auto(conn, money.ledger_of(shop["id"]))
    return go(f"/app/orders/{order_id}", f"{done['code']} 成立，共 {saved['total']:,} 元。把下面的訊息傳給客人就好。")


# ---------------------------------------------------------------- 訂單

@router.get("/orders")
def order_list(request: Request, conn: Conn, shop: Shop, status: str = "", q: str = ""):
    wanted = (status,) if status in ("awaiting", "paid", "shipped", "cancelled", "refunded") else \
        ("awaiting", "paid", "shipped", "cancelled", "refunded")
    found = orders.listing(conn, shop["id"], *wanted)
    if q.strip():
        key = q.strip().lower()
        found = [o for o in found if key in f"{o['code']} {o['name']} {o['phone']} {T.digits(o['phone'])}".lower()]
    return seller_page(request, conn, shop, "orders.html", "orders", orders=found, status=status, q=q)


@router.get("/orders/{order_id}")
def order_detail(request: Request, conn: Conn, shop: Shop, order_id: int):
    order = orders.get(conn, shop["id"], order_id)
    if order["status"] == "draft":
        return go(f"/app/inbox#d{order_id}")
    events = db.rows(conn, "SELECT * FROM events WHERE order_id=? AND shop_id=? ORDER BY id", order_id, shop["id"])
    body = db.scalar(conn, "SELECT body FROM messages WHERE id=?", order["message_id"]) if order["message_id"] else ""
    return seller_page(request, conn, shop, "order.html", "orders", order=_links(request, shop, order),
                       events=events, body=body)


@router.post("/orders/{order_id}/{action}")
def order_action(conn: Conn, shop: Shop, order_id: int, action: str, tracking: Text = "", last5: Text = "",
                 back: Text = ""):
    sid = shop["id"]
    path = "/app/money" if back == "money" else "/app/ship" if back == "ship" else f"/app/orders/{order_id}"
    if action == "cancel":
        draft = orders.get(conn, sid, order_id)["status"] == "draft"
        orders.cancel(conn, sid, order_id)
        return go("/app/inbox" if draft else path, "已取消" if not draft else "草稿已刪除")
    if action == "ship":
        orders.ship(conn, sid, order_id, tracking)
        return go(path, "已標記出貨")
    if action == "remind":
        orders.remind(conn, sid, order_id)
        return go(path, "已記錄提醒。訊息要自己貼到 LINE 送出喔。")
    if action == "cash":
        money.record_cash(conn, sid, order_id)
        return go(path, "已記為收到")
    if action == "unsettle":
        money.unsettle(conn, sid, order_id)
        return go(path, "款項已拿掉，回到待付款")
    if action == "refund":
        orders.refund(conn, sid, order_id)
        return go(path, "已標記退款。實際退錢給客人要你自己匯。")
    if action == "last5":
        orders.set_last5(conn, sid, order_id, last5, "賣家填寫")
        money.run_auto(conn, money.ledger_of(sid))
        return go(path, "已儲存後五碼")
    raise HTTPException(404)


# ---------------------------------------------------------------- 收款

@router.get("/money")
def money_page(request: Request, conn: Conn, shop: Shop):
    sid = shop["id"]
    waiting = [_links(request, shop, o) for o in orders.listing(conn, sid, "awaiting")]
    late = {r["id"] for r in money.to_remind(conn, sid)}
    deposits = money.pending(conn, money.ledger_of(sid))
    waiting.sort(key=lambda o: (o["id"] not in late, o["confirmed_at"]))
    return seller_page(request, conn, shop, "money.html", "money", waiting=waiting, late=late,
                       claims=claims.pending(conn, sid),
                       claimed={t for d in deposits for t in d["targets"]}, deposits=deposits,
                       by_id={o["id"]: o for o in waiting})


@router.post("/money/import")
async def money_import(conn: Conn, shop: Shop, file: UploadFile):
    data = await file.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        return go("/app/money", "檔案太大，請縮短查詢期間再下載", bad=True)
    r = money.import_bank(conn, money.ledger_of(shop["id"]), data)
    message = f"讀到 {r['new']} 筆新的存入，自動對上 {r['auto']} 筆（{r['amount']:,} 元）。"
    if r["repeated"]:
        message += f"{r['repeated']} 筆之前匯入過，沒有重複算。"
    if r["skipped"]:
        message += f"有 {len(r['skipped'])} 列看不懂：{'；'.join(r['skipped'][:3])}"
    return go("/app/money", message)


@router.post("/money/{deposit_id}/{action}")
async def money_settle(request: Request, conn: Conn, shop: Shop, deposit_id: int, action: str):
    ledger = money.ledger_of(shop["id"])
    if action == "ignore":
        money.ignore(conn, ledger, deposit_id)
        return go("/app/money", "已略過這筆，不會算進訂單")
    if action != "settle":
        raise HTTPException(404)
    targets = [int(v) for v in (await request.form()).getlist("order_id") if str(v).isdigit()]
    money.settle(conn, ledger, deposit_id, targets)
    return go("/app/money", "已入帳")


# ---------------------------------------------------------------- 出貨、回購

@router.get("/ship")
def ship_page(request: Request, conn: Conn, shop: Shop):
    ready = orders.listing(conn, shop["id"], "paid")
    ready.sort(key=lambda o: (o["ship_date"] or "9999", o["id"]))
    totals: dict[str, int] = {}
    for o in ready:
        for line in o["lines"]:
            totals[line["name"]] = totals.get(line["name"], 0) + line["qty"]
    return seller_page(request, conn, shop, "ship.html", "ship", ready=ready, totals=totals)


@router.get("/ship.csv")
def ship_csv(conn: Conn, shop: Shop):
    data = insights.shipping_csv(orders.listing(conn, shop["id"], "paid", limit=5000))
    name = f"shipping-{clock.today().isoformat()}.csv"
    return Response(data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/rebuy")
def rebuy_page(request: Request, conn: Conn, shop: Shop):
    people = []
    for r in insights.rebuy_candidates(conn, shop["id"]):
        link = f"{base_url(request)}/again/{r['token']}"
        people.append({**dict(r), "say": wording.rebuy(shop, r["name"], link)})
    done = db.rows(conn, "SELECT * FROM orders WHERE shop_id=? AND source='rebuy' AND status IN ('paid','shipped')"
                         " ORDER BY id DESC LIMIT 20", shop["id"])
    return seller_page(request, conn, shop, "rebuy.html", "rebuy", people=people, done=done)


@router.post("/rebuy/{customer_id}")
def invited(conn: Conn, shop: Shop, customer_id: int):
    conn.execute("UPDATE customers SET invited_at=? WHERE id=? AND shop_id=?", (clock.iso(), customer_id, shop["id"]))
    return go("/app/rebuy", "已記錄。30 天內不會再提醒你邀這位客人。")


# ---------------------------------------------------------------- 商品、設定、方案

@router.get("/products")
def products_page(request: Request, conn: Conn, shop: Shop):
    rows = db.rows(conn, "SELECT * FROM products WHERE shop_id=? ORDER BY active DESC, id", shop["id"])
    return seller_page(request, conn, shop, "products.html", "products", products=rows)


@router.post("/products")
def product_save(conn: Conn, shop: Shop, name: Text = "", price: Text = "", aliases: Text = "", unit: Text = "盒",
                 stock: Text = "", max_qty: Text = "20", product_id: Annotated[int, Form()] = 0, active: Text = ""):
    name, unit = name.strip()[:40], unit.strip()[:4] or "盒"
    if not name or not price.isdigit() or int(price) > 1_000_000:
        return go("/app/products", "請填品名和價格（整數）", bad=True)
    if (stock and not stock.isdigit()) or not max_qty.isdigit() or int(max_qty) < 1:
        return go("/app/products", "庫存和數量要填整數，庫存留空表示不限", bad=True)
    words = "、".join(dict.fromkeys(w.strip()[:20] for w in T.split_words(aliases) if w.strip()))
    values = (name, words, int(price), unit, int(stock) if stock else None, int(max_qty))
    if product_id:
        conn.execute("UPDATE products SET name=?, aliases=?, price=?, unit=?, stock=?, max_qty=?, active=?"
                     " WHERE id=? AND shop_id=?", (*values, int(active == "1"), product_id, shop["id"]))
    else:
        conn.execute("INSERT INTO products (name, aliases, price, unit, stock, max_qty, shop_id) VALUES (?,?,?,?,?,?,?)",
                     (*values, shop["id"]))
    return go("/app/products", f"「{name}」已儲存")


@router.get("/settings")
def settings_page(request: Request, conn: Conn, shop: Shop):
    return seller_page(request, conn, shop, "settings.html", "settings",
                       hook=f"{base_url(request)}/line/webhook/{shop['slug']}", site=base_url(request))


@router.post("/settings")
def settings_save(conn: Conn, shop: Shop, name: Text = "", bank_name: Text = "", bank_account: Text = "",
                  shipping_fee: Text = "0", free_over: Text = "0", line_secret: Text = ""):
    fee, over = shipping_fee.strip() or "0", free_over.strip() or "0"
    if not name.strip() or not fee.isdigit() or not over.isdigit():
        return go("/app/settings", "店名必填，運費和免運門檻要填整數", bad=True)
    conn.execute("UPDATE shops SET name=?, bank_name=?, bank_account=?, shipping_fee=?, free_over=? WHERE id=?",
                 (name.strip()[:40], bank_name.strip()[:40], bank_account.strip()[:30], int(fee), int(over), shop["id"]))
    if line_secret.strip():  # 留空表示不改，畫面上也不會把舊的顯示出來
        conn.execute("UPDATE shops SET line_secret=? WHERE id=?", (line_secret.strip()[:80], shop["id"]))
    return go("/app/settings", "已儲存")


@router.post("/settings/easy")
def easy_link(request: Request, conn: Conn, shop: Shop):
    link = f"{base_url(request)}/easy/enter/{auth.new_invite(conn, shop['id'])}"
    return seller_page(request, conn, shop, "settings.html", "settings", easy=link, site=base_url(request),
                       hook=f"{base_url(request)}/line/webhook/{shop['slug']}")


@router.post("/settings/easy/close")
def easy_close(conn: Conn, shop: Shop):
    count = auth.close_easy(conn, shop["id"])
    return go("/app/settings", f"已讓 {count} 支手機的簡單模式失效")


@router.post("/settings/token")
def make_token(request: Request, conn: Conn, shop: Shop):
    """代碼直接顯示在這一頁，不放進網址或 cookie。"""
    return seller_page(request, conn, shop, "settings.html", "settings", token=auth.new_token(conn, shop["id"], "capture"),
                       hook=f"{base_url(request)}/line/webhook/{shop['slug']}", site=base_url(request))


# ---------------------------------------------------------------- 客服

@router.get("/help")
def help_page(request: Request, conn: Conn, shop: Shop):
    tickets = support.listing(conn, shop["id"])
    reply = seller_page(request, conn, shop, "help.html", "help", tickets=tickets, articles=support.articles(conn))
    conn.execute("UPDATE tickets SET unread=0 WHERE shop_id=?", (shop["id"],))
    return reply


@router.post("/help")
def help_ask(conn: Conn, shop: Shop, question: Text = ""):
    ticket = support.ask(conn, shop["id"], question)
    return go(f"/app/help#t{ticket}")


@router.post("/help/{ticket_id}")
def help_verdict(conn: Conn, shop: Shop, ticket_id: int, solved: Text = "", more: Text = ""):
    support.verdict(conn, shop["id"], ticket_id, solved == "1", more)
    return go(f"/app/help#t{ticket_id}", "太好了" if solved == "1" else "已經轉給真人，回覆後會在這裡通知你")


@router.get("/plan")
def plan_page(request: Request, conn: Conn, shop: Shop):
    invoice = db.one(conn, "SELECT * FROM invoices WHERE shop_id=? AND status='open' ORDER BY id DESC", shop["id"])
    history = db.rows(conn, "SELECT * FROM invoices WHERE shop_id=? AND status='paid' ORDER BY id DESC", shop["id"])
    return seller_page(request, conn, shop, "plan.html", "plan", invoice=invoice, history=history,
                       month=insights.month(conn, shop["id"]), bank=plans.platform_bank(),
                       invite=f"{base_url(request)}/signup?ref={shop['referral_code']}")


@router.post("/plan")
def plan_choose(conn: Conn, shop: Shop, plan: Text = ""):
    if not plans.platform_bank()["account"]:
        return go("/app/plan", "站長還沒設定收款帳號，暫時不能升級", bad=True)
    money.open_invoice(conn, shop["id"], plan)
    return go("/app/plan", "帳單開好了，匯款後填後五碼就會自動開通。")


@router.post("/plan/last5")
def plan_last5(conn: Conn, shop: Shop, last5: Text = ""):
    number = T.digits(last5)
    if len(number) != 5:
        return go("/app/plan", "請填帳號的最後 5 個數字", bad=True)
    conn.execute("UPDATE invoices SET last5=? WHERE shop_id=? AND status='open'", (number, shop["id"]))
    return go("/app/plan", "收到。站長對到款項後會自動開通。")
