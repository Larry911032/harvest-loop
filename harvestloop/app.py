"""網站入口：uvicorn harvestloop.app:app"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from . import __version__, db
from .auth import AuthError
from .bankcsv import BankFileError
from .orders import OrderError
from .plans import QuotaExceeded
from .vision import ImageError
from .web import admin, api, easy, public, seller
from .web.deps import EasyOnly, NeedLogin, go, page

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(_: FastAPI):
    conn = db.connect()
    db.init(conn)
    conn.close()
    yield


app = FastAPI(title="收成 HarvestLoop", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None,
              openapi_url=None)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
for module in (public, seller, easy, admin, api):
    app.include_router(module.router)


def _back(request: Request, fallback: str) -> str:
    """回到剛剛那頁，只接受自己網站的路徑，避免被導去別的地方。"""
    path = urlsplit(request.headers.get("referer", "")).path
    return path if path.startswith("/") and not path.startswith("//") else fallback


@app.middleware("http")
async def protect(request: Request, call_next):
    # 防 CSRF：會改資料的請求，來源一定要是自己的網站。
    # 例外的三種不靠 cookie 認人：LINE 和 GitHub 用簽章，/api/ 用連線代碼。
    if request.method not in ("GET", "HEAD") and not request.url.path.startswith(("/line/", "/github/", "/api/")):
        origin = request.headers.get("origin") or request.headers.get("referer", "")
        if urlsplit(origin).netloc != request.headers.get("host"):
            return PlainTextResponse("來源不正確，請重新整理頁面再試一次", status_code=403)
    reply = await call_next(request)
    reply.headers["X-Content-Type-Options"] = "nosniff"
    reply.headers["X-Frame-Options"] = "DENY"
    reply.headers["Referrer-Policy"] = "same-origin"  # 客人的專屬連結不要外流給其他網站
    reply.headers["Content-Security-Policy"] = "default-src 'self'; form-action 'self'; frame-ancestors 'none'"
    if not request.url.path.startswith("/static"):
        reply.headers["Cache-Control"] = "no-store"
    return reply


@app.exception_handler(NeedLogin)
async def need_login(request: Request, __: NeedLogin):
    if request.url.path.startswith("/easy"):  # 長輩沒有密碼，不能丟給他一個要密碼的畫面
        return page(request, "easy_enter.html", shop=None, line=easy.share(easy.LOST))
    return RedirectResponse("/login", status_code=303)


@app.exception_handler(EasyOnly)
async def easy_only(_: Request, __: EasyOnly):
    return RedirectResponse("/easy", status_code=303)


@app.exception_handler(QuotaExceeded)
async def quota(request: Request, error: QuotaExceeded):
    if request.url.path.startswith("/easy"):
        return go("/easy", "這個月免費的張數用完了，請家人幫忙處理", bad=True)
    return go("/app/plan", str(error), bad=True)


@app.exception_handler(OrderError)
@app.exception_handler(BankFileError)
@app.exception_handler(AuthError)
@app.exception_handler(ImageError)
async def explain(request: Request, error: Exception):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": str(error)}, status_code=400)
    if request.method == "GET":
        return page(request, "error.html", 404, message=str(error))
    if request.url.path.startswith("/easy"):
        return go("/easy", str(error), bad=True)
    return go(_back(request, "/app"), str(error), bad=True)


@app.exception_handler(HTTPException)
async def http_error(request: Request, error: HTTPException):
    if request.url.path.startswith(("/line/", "/github/", "/api/")):
        return PlainTextResponse("", status_code=error.status_code)
    message = "找不到這個頁面" if error.status_code == 404 else "這個動作無法完成"
    return page(request, "error.html", error.status_code, message=message)
