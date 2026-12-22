"""不用登入的頁面：首頁、註冊登入、客人看訂單、老客人回購、LINE webhook。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from .. import auth, claims, db, money, orders, support
from .. import text as T
from ..parser import Extraction, Flag
from .deps import COOKIE, HTTPS, Conn, go, page

router = APIRouter()
STATIC = Path(__file__).parent.parent / "static"
Text = Annotated[str, Form()]
MAX_REPORTS = 5  # 後五碼最多填幾次，避免有人亂猜別人的匯款


@router.get("/")
def landing(request: Request):
    return page(request, "landing.html", demo=os.getenv("DEMO_MODE") == "1")


@router.get("/signup")
def signup_form(request: Request, ref: str = ""):
    return page(request, "auth.html", mode="signup", ref=ref[:12])


def _signed_in(conn, shop_id: int, path: str, message: str = ""):
    reply = go(path, message)
    reply.set_cookie(COOKIE, auth.open_session(conn, shop_id), max_age=auth.SESSION_DAYS * 86400,
                     httponly=True, samesite="lax", secure=HTTPS)
    return reply


@router.post("/signup")
def signup(request: Request, conn: Conn, name: Text = "", email: Text = "", password: Text = "", ref: Text = ""):
    try:
        shop_id = auth.signup(conn, name, email, password, ref)
    except auth.AuthError as error:
        return page(request, "auth.html", 400, mode="signup", ref=ref, error=str(error), name=name, email=email)
    return _signed_in(conn, shop_id, "/app/products", "註冊好了。先放上你賣的東西，系統才看得懂客人在訂什麼。")


@router.get("/login")
def login_form(request: Request):
    return page(request, "auth.html", mode="login")


@router.post("/login")
def login(request: Request, conn: Conn, email: Text = "", password: Text = ""):
    try:
        shop_id = auth.login(conn, email, password, request.client.host if request.client else "")
    except auth.AuthError as error:
        return page(request, "auth.html", 400, mode="login", error=str(error), email=email)
    return _signed_in(conn, shop_id, "/app")


@router.post("/demo")
def demo(conn: Conn):
    """展示模式才有：一鍵進入示範店，看作品的人不用註冊。"""
    if os.getenv("DEMO_MODE") != "1":
        raise HTTPException(404)
    shop_id = db.scalar(conn, "SELECT id FROM shops WHERE email='demo@example.com'")
    if shop_id is None:
        raise HTTPException(404)
    return _signed_in(conn, shop_id, "/app")


@router.post("/logout")
def logout(request: Request, conn: Conn):
    auth.close_session(conn, request.cookies.get(COOKIE))
    reply = go("/")
    reply.delete_cookie(COOKIE)
    return reply


# ---------------------------------------------------------------- 客人的訂單頁

def _order(conn, token: str) -> tuple[dict, dict]:
    row = db.one(conn, "SELECT * FROM orders WHERE token=? AND status<>'draft'", token)
    if row is None:
        raise HTTPException(404)
    return orders.expand(conn, row), dict(db.one(conn, "SELECT * FROM shops WHERE id=?", row["shop_id"]))


@router.get("/o/{token}")
def buyer_order(request: Request, conn: Conn, token: str):
    order, shop = _order(conn, token)
    return page(request, "buyer_order.html", order=order, seller=shop, mask=T)


@router.post("/o/{token}")
def buyer_report(conn: Conn, token: str, last5: Text = ""):
    order, shop = _order(conn, token)
    tries = db.scalar(conn, "SELECT COUNT(*) FROM events WHERE order_id=? AND kind='last5' AND detail='客人填寫'",
                      order["id"])
    if tries >= MAX_REPORTS:
        return go(f"/o/{token}", "修改太多次了，請直接用 LINE 跟賣家說", bad=True)
    try:
        orders.set_last5(conn, shop["id"], order["id"], last5, "客人填寫")
    except orders.OrderError as error:
        return go(f"/o/{token}", str(error), bad=True)
    money.run_auto(conn, money.ledger_of(shop["id"]))  # 錢可能比後五碼更早進來
    return go(f"/o/{token}", "收到，謝謝！賣家對到款項後，這裡會變成「已付款」。")


# ---------------------------------------------------------------- 老客人回購

def _customer(conn, token: str) -> tuple[dict, dict]:
    row = db.one(conn, "SELECT * FROM customers WHERE token=?", token)
    if row is None:
        raise HTTPException(404)
    return dict(row), dict(db.one(conn, "SELECT * FROM shops WHERE id=?", row["shop_id"]))


@router.get("/again/{token}")
def again_form(request: Request, conn: Conn, token: str):
    customer, shop = _customer(conn, token)
    last = db.one(conn, "SELECT id FROM orders WHERE customer_id=? AND status='shipped' ORDER BY id DESC", customer["id"])
    before = orders.get(conn, shop["id"], last["id"])["items"] if last else {}
    return page(request, "buyer_again.html", customer=customer, seller=shop, before=before,
                products=[p for p in orders.catalog(conn, shop["id"]) if p.stock is None or p.stock > 0], mask=T)


@router.post("/again/{token}")
async def again(request: Request, conn: Conn, token: str):
    customer, shop = _customer(conn, token)
    form = await request.form()
    if db.scalar(conn, "SELECT COUNT(*) FROM orders WHERE customer_id=? AND status='draft'", customer["id"]) >= 3:
        return go(f"/again/{token}", "您已經有幾張單在等賣家確認了，請稍等一下", bad=True)
    items = {}
    for key, value in form.items():
        if key.startswith("qty_") and key[4:].isdigit() and str(value).isdigit() and 0 < int(value) <= 999:
            items[int(key[4:])] = int(value)
    if not items:
        return go(f"/again/{token}", "請至少選一樣", bad=True)
    found = Extraction("order", items, customer["name"], customer["phone"] or "", customer["address"],
                       note=str(form.get("note", ""))[:100], parser="form")
    address = str(form.get("address", "")).strip()[:120]
    if address:
        found.address = T.normalize(address)
        found.flags.append(Flag("new_address", "客人換了新地址"))
    orders.create_draft(conn, shop["id"], found, "rebuy", customer["name"], customer_id=customer["id"])
    return go(f"/again/{token}", "收到您的訂單了！賣家確認後會用 LINE 傳匯款資訊給您。")


@router.post("/again/{token}/stop")
def opt_out(conn: Conn, token: str):
    customer, _ = _customer(conn, token)
    conn.execute("UPDATE customers SET opt_out=1 WHERE id=?", (customer["id"],))
    return go(f"/again/{token}", "好的，之後不會再主動通知您。")


# ---------------------------------------------------------------- LINE 官方帳號

@router.post("/line/webhook/{slug}")
async def line_webhook(request: Request, conn: Conn, slug: str):
    """只收訊息、不回覆。用規則式解析，因為 LINE 要求很快回應，不能在這裡等雲端 AI。"""
    body = await request.body()
    shop = db.one(conn, "SELECT id, line_secret FROM shops WHERE slug=?", slug)
    if shop is None or not auth.line_signature_ok(shop["line_secret"], body, request.headers.get("x-line-signature", "")):
        raise HTTPException(403)
    try:
        events = json.loads(body).get("events", [])
    except (ValueError, AttributeError):
        raise HTTPException(400) from None
    for event in events:
        message = event.get("message") or {}
        if event.get("type") != "message" or message.get("type") != "text":
            continue
        user = (event.get("source") or {}).get("userId", "")
        key = "line:" + (event.get("webhookEventId") or message.get("id", ""))  # LINE 重送時編號不變
        orders.take_one(conn, shop["id"], key, "line", f"LINE-{user[-4:]}", message.get("text", ""), use_ai=False)
    return JSONResponse({"ok": True})


# ---------------------------------------------------------------- 商店上架會用到的公開頁面

@router.get("/privacy")
def privacy(request: Request):
    return page(request, "privacy.html", contact=os.getenv("SUPPORT_EMAIL", ""), keep=claims.KEEP_DAYS)


@router.get("/guide")
def guide(request: Request):
    return page(request, "guide.html", articles=support.built_in(), contact=os.getenv("SUPPORT_EMAIL", ""))


@router.get("/manifest.webmanifest")
def manifest():
    icons = [{"src": f"/static/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png", "purpose": p}
             for n in (192, 512) for p in ("any", "maskable")]
    return JSONResponse({
        "id": "/app", "name": "收成 HarvestLoop", "short_name": "收成", "lang": "zh-Hant-TW", "start_url": "/app", "scope": "/",
        "display": "standalone", "background_color": "#f7f9f5", "theme_color": "#1c2620", "icons": icons,
        "description": "把 LINE 訊息和截圖變成訂單，自動對帳",
        # 裝好之後，在 LINE 裡把截圖「分享」給收成，就會直接讀取
        "share_target": {"action": "/app/share", "method": "POST", "enctype": "multipart/form-data",
                         "params": {"title": "title", "text": "text", "url": "url",
                                    "files": [{"name": "files", "accept": ["image/*"]}]}},
    }, media_type="application/manifest+json")


@router.get("/sw.js")
def service_worker():
    return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Service-Worker-Allowed": "/"})


# ---------------------------------------------------------------- GitHub：Issue 修好後通知店家

@router.post("/github/webhook")
async def github_webhook(request: Request, conn: Conn):
    body = await request.body()
    if not support.github_signature_ok(body, request.headers.get("x-hub-signature-256", "")):
        raise HTTPException(403)
    try:
        event = json.loads(body)
        issue = event.get("issue") or {}
        number, action, reason = int(issue.get("number") or 0), event.get("action"), issue.get("state_reason")
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(400) from None
    told = 0
    if request.headers.get("x-github-event") == "issues" and action == "closed":
        told = support.issue_closed(conn, number, reason == "completed")
    return {"notified": told}


@router.get("/healthz")
def health(conn: Conn):
    conn.execute("SELECT 1")
    return {"ok": True}


