"""站長後台：平台自己怎麼賺錢。收訂閱費用的是跟賣家同一套對帳引擎。"""

from __future__ import annotations

import os
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile

from .. import auth, db, insights, money, support
from .deps import Conn, Shop, go, page
from .seller import MAX_FILE

router = APIRouter(prefix="/admin")
Text = Annotated[str, Form()]


def _only_admin(shop) -> None:
    if not shop["is_admin"]:
        raise HTTPException(404)  # 不透露這個頁面存在


@router.get("")
def home(request: Request, conn: Conn, shop: Shop):
    _only_admin(shop)
    invoices = db.rows(conn, "SELECT i.*, s.name FROM invoices i JOIN shops s ON s.id=i.shop_id"
                             " WHERE i.status IN ('open','paid') ORDER BY i.status, i.id DESC LIMIT 100")
    shops = db.rows(conn, "SELECT s.*, (SELECT COUNT(*) FROM orders o WHERE o.shop_id=s.id AND o.confirmed_at IS NOT NULL)"
                          " AS orders FROM shops s WHERE is_admin=0 ORDER BY id DESC LIMIT 100")
    return page(request, "admin.html", shop=shop, numbers=insights.platform(conn), invoices=invoices, shops=shops,
                deposits=money.pending(conn, money.PLATFORM), by_id={i["id"]: i for i in invoices})


@router.post("/import")
async def bank_import(conn: Conn, shop: Shop, file: UploadFile):
    _only_admin(shop)
    data = await file.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        return go("/admin", "檔案太大", bad=True)
    r = money.import_bank(conn, money.PLATFORM, data)
    return go("/admin", f"新的存入 {r['new']} 筆，自動開通 {r['auto']} 家（{r['amount']:,} 元）")


@router.post("/deposits/{deposit_id}/{action}")
async def settle(request: Request, conn: Conn, shop: Shop, deposit_id: int, action: str):
    _only_admin(shop)
    if action == "ignore":
        money.ignore(conn, money.PLATFORM, deposit_id)
        return go("/admin", "已略過")
    if action != "settle":
        raise HTTPException(404)
    targets = [int(v) for v in (await request.form()).getlist("invoice_id") if str(v).isdigit()]
    money.settle(conn, money.PLATFORM, deposit_id, targets)
    return go("/admin", "已入帳並開通")


# ---------------------------------------------------------------- 客服

@router.get("/support")
def support_page(request: Request, conn: Conn, shop: Shop):
    _only_admin(shop)
    tickets = support.listing(conn, None, "open", "fixing", "replied", "bot")
    for t in tickets:
        t["issue_title"], t["issue_body"] = support.issue_text(t)
    tickets.sort(key=lambda t: ("open", "fixing", "replied", "bot").index(t["state"]))
    return page(request, "admin_support.html", shop=shop, tickets=tickets, numbers=support.numbers(conn),
                repo=os.getenv("GITHUB_REPO", ""), can_open=bool(os.getenv("GITHUB_TOKEN")))


@router.post("/support/token")
def support_token(request: Request, conn: Conn, shop: Shop):
    _only_admin(shop)
    return page(request, "admin_support.html", shop=shop, tickets=[], numbers=support.numbers(conn), repo="", can_open=False,
                token=auth.new_token(conn, shop["id"], "support"))


@router.post("/support/{ticket_id}/{action}")
def support_action(conn: Conn, shop: Shop, ticket_id: int, action: str, body: Text = "", learn_as: Text = "",
                   title: Text = ""):
    _only_admin(shop)
    if action == "reply":
        support.reply(conn, ticket_id, body, learn_as)
        return go("/admin/support", "已回覆" + ("，下次同樣的問題會自動回答" if learn_as.strip() else ""))
    if action == "issue":
        number = support.open_issue(conn, ticket_id, title, body)
        return go("/admin/support", f"已開 Issue #{number}，關閉時會自動通知店家")
    raise HTTPException(404)
