"""所有頁面共用的東西：資料庫連線、登入檢查、畫面模板、提示訊息。"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
from pathlib import Path
from typing import Annotated

from fastapi import Depends, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import auth, clock, db, insights, plans, support
from .. import text as T

COOKIE = "harvest_session"
FLASH = "harvest_flash"
HTTPS = os.getenv("HTTPS_ONLY", "0") == "1"
STATUS = {"draft": "草稿", "awaiting": "待付款", "paid": "待出貨", "shipped": "已出貨",
          "cancelled": "已取消", "refunded": "已退款"}
PLAN_NAMES = {"free": "免費版", "trial": "試用中", "gift": "推薦贈送", **{p.key: p.name for p in plans.PLANS.values()}}
INTENT = {"payment": "回報匯款", "change": "想改單", "cancel": "想取消", "question": "在問問題", "other": "其他"}
EVENTS = {"draft": "建立草稿", "edited": "賣家修改", "confirmed": "賣家確認成立", "received": "收到款項",
          "overpaid": "多付", "unsettled": "拿掉款項", "reminded": "提醒付款", "last5": "填寫後五碼",
          "shipped": "出貨", "cancelled": "取消", "refunded": "已退款", "reopened": "按錯，退回",
          "unshipped": "按錯，收回寄出", "asked_help": "請家人幫忙"}

templates = Jinja2Templates(directory=Path(__file__).parent.parent / "templates")
templates.env.filters["money"] = lambda v: f"{v or 0:,}"
templates.env.filters["local"] = clock.local
templates.env.filters["day"] = T.day_label
templates.env.globals.update(STATUS=STATUS, PLAN_NAMES=PLAN_NAMES, INTENT=INTENT, EVENTS=EVENTS, plans=plans)


class NeedLogin(Exception):
    pass


class EasyOnly(Exception):
    """長輩的手機只能用簡單模式。"""


def get_db():
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


Conn = Annotated[sqlite3.Connection, Depends(get_db)]


def any_shop(request: Request, conn: Conn) -> sqlite3.Row:
    shop = auth.session_shop(conn, request.cookies.get(COOKIE))
    if shop is None:
        raise NeedLogin
    return shop


AnyShop = Annotated[sqlite3.Row, Depends(any_shop)]


def full_shop(shop: AnyShop) -> sqlite3.Row:
    if shop["easy_only"]:
        raise EasyOnly
    return shop


Shop = Annotated[sqlite3.Row, Depends(full_shop)]


def base_url(request: Request) -> str:
    """給客人的連結。放在反向代理後面時請設定 PUBLIC_URL。"""
    return os.getenv("PUBLIC_URL", str(request.base_url)).rstrip("/")


def go(path: str, message: str = "", bad: bool = False) -> RedirectResponse:
    reply = RedirectResponse(path, status_code=303)
    if message:
        packed = base64.urlsafe_b64encode(json.dumps([message[:600], bad]).encode()).decode()
        reply.set_cookie(FLASH, packed, max_age=60, httponly=True, samesite="lax", secure=HTTPS)
    return reply


def page(request: Request, name: str, http_status: int = 200, **data):
    flash = None
    if packed := request.cookies.get(FLASH):
        try:
            flash = json.loads(base64.urlsafe_b64decode(packed))
        except ValueError:
            flash = None
    reply = templates.TemplateResponse(request, name, {"flash": flash, **data}, status_code=http_status)
    if packed:
        reply.delete_cookie(FLASH)
    return reply


def seller_page(request: Request, conn: sqlite3.Connection, shop: sqlite3.Row, name: str, stage: str, **data):
    return page(request, name, shop=shop, stage=stage, loop_data=insights.loop(conn, shop["id"]),
                paid_plan=plans.is_paid(shop), quota_used=plans.used(conn, shop["id"]),
                unread=support.unread(conn, shop["id"]), **data)
