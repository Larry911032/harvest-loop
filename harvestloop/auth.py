"""帳號、密碼、登入狀態。密碼只存 scrypt 雜湊，登入憑證只存雜湊，資料庫外洩也不能直接登入。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
from collections import defaultdict
from datetime import timedelta

from . import clock, db, plans

SESSION_DAYS = 30
EASY_DAYS = 400  # 一年一季的作物，隔年打開還要能用；有在用就會自動延長
INVITE_DAYS = 3
_failures: dict[str, list[float]] = defaultdict(list)


class AuthError(ValueError):
    pass


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def check_password(password: str, stored: str) -> bool:
    salt = base64.b64decode(stored.split("$")[0])
    return hmac.compare_digest(hash_password(password, salt), stored)


_DUMMY = hash_password("not-a-real-password")


def signup(conn: sqlite3.Connection, name: str, email: str, password: str,
           referral: str = "", is_admin: bool = False) -> int:
    name, email = name.strip()[:40], email.strip().lower()
    if not name:
        raise AuthError("請填店名")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise AuthError("Email 格式不正確")
    if len(password) < 8:
        raise AuthError("密碼至少 8 個字")
    if db.one(conn, "SELECT 1 FROM shops WHERE email=?", email):
        raise AuthError("這個 Email 已經註冊過了")
    friend = db.scalar(conn, "SELECT id FROM shops WHERE referral_code=?", referral.strip().upper()) if referral else None
    until = clock.iso(clock.now() + timedelta(days=plans.TRIAL_DAYS))
    return conn.execute(
        "INSERT INTO shops (slug, name, email, password_hash, is_admin, plan, plan_until, referral_code,"
        " referred_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (secrets.token_hex(6), name, email, hash_password(password), int(is_admin), "trial", until,
         secrets.token_hex(3).upper(), friend, clock.iso())).lastrowid


def login(conn: sqlite3.Connection, email: str, password: str, address: str) -> int:
    key, now = f"{email.strip().lower()}|{address}", clock.now().timestamp()
    recent = [t for t in _failures[key] if now - t < 900]
    _failures[key] = recent
    if len(recent) >= 8:
        raise AuthError("試太多次了，請 15 分鐘後再來")
    shop = db.one(conn, "SELECT id, password_hash FROM shops WHERE email=?", email.strip().lower())
    # 帳號不存在時也算一次雜湊，讓人無法從回應時間猜出哪些 Email 有註冊
    if not check_password(password, shop["password_hash"] if shop else _DUMMY) or shop is None:
        recent.append(now)
        raise AuthError("Email 或密碼不對")
    _failures.pop(key, None)
    return shop["id"]


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def open_session(conn: sqlite3.Connection, shop_id: int, easy: bool = False) -> str:
    """easy 的登入只能用簡單模式，碰不到收款帳號和設定。"""
    token = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM sessions WHERE expires_at<?", (clock.iso(),))
    days = EASY_DAYS if easy else SESSION_DAYS
    conn.execute("INSERT INTO sessions (token_hash, shop_id, expires_at, easy) VALUES (?,?,?,?)",
                 (_digest(token), shop_id, clock.iso(clock.now() + timedelta(days=days)), int(easy)))
    return token


def session_shop(conn: sqlite3.Connection, token: str | None) -> sqlite3.Row | None:
    if not token:
        return None
    return db.one(conn, "SELECT s.*, x.easy AS easy_only FROM sessions x JOIN shops s ON s.id=x.shop_id"
                        " WHERE x.token_hash=? AND x.expires_at>?", _digest(token), clock.iso())


def new_invite(conn: sqlite3.Connection, shop_id: int) -> str:
    """家人產生、傳給長輩的一次性連結，點了就進簡單模式，不用帳號密碼。"""
    token = secrets.token_urlsafe(24)
    conn.execute("DELETE FROM invites WHERE shop_id=? OR expires_at<?", (shop_id, clock.iso()))
    conn.execute("INSERT INTO invites VALUES (?,?,?)",
                 (_digest(token), shop_id, clock.iso(clock.now() + timedelta(days=INVITE_DAYS))))
    return token


def invite_shop(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    return db.one(conn, "SELECT s.* FROM invites i JOIN shops s ON s.id=i.shop_id WHERE i.token_hash=? AND i.expires_at>?",
                  _digest(token), clock.iso())


def use_invite(conn: sqlite3.Connection, token: str) -> str | None:
    """用掉連結並登入。兩支手機同時點，只有一支會成功。"""
    with db.tx(conn):
        shop = invite_shop(conn, token)
        if shop is None or not conn.execute("DELETE FROM invites WHERE token_hash=?", (_digest(token),)).rowcount:
            return None
        return open_session(conn, shop["id"], easy=True)


def extend_easy(conn: sqlite3.Connection, token: str) -> None:
    conn.execute("UPDATE sessions SET expires_at=? WHERE token_hash=? AND easy=1",
                 (clock.iso(clock.now() + timedelta(days=EASY_DAYS)), _digest(token)))


def close_easy(conn: sqlite3.Connection, shop_id: int) -> int:
    """手機弄丟時，讓所有簡單模式的登入失效。"""
    conn.execute("DELETE FROM invites WHERE shop_id=?", (shop_id,))
    return conn.execute("DELETE FROM sessions WHERE shop_id=? AND easy=1", (shop_id,)).rowcount


def new_token(conn: sqlite3.Connection, shop_id: int, kind: str) -> str:
    """給擴充功能（capture）或客服助手（support）用的連線代碼。只顯示一次，每種同時只有一組有效。"""
    token = f"hl_{kind}_{secrets.token_urlsafe(24)}"
    conn.execute("DELETE FROM api_tokens WHERE shop_id=? AND kind=?", (shop_id, kind))
    conn.execute("INSERT INTO api_tokens (token_hash, shop_id, kind, created_at) VALUES (?,?,?,?)",
                 (_digest(token), shop_id, kind, clock.iso()))
    return token


def token_shop(conn: sqlite3.Connection, header: str, kind: str) -> sqlite3.Row | None:
    token = header.removeprefix("Bearer ").strip()
    shop = db.one(conn, "SELECT s.* FROM api_tokens t JOIN shops s ON s.id=t.shop_id WHERE t.token_hash=? AND t.kind=?",
                  _digest(token), kind)
    if shop:
        conn.execute("UPDATE api_tokens SET used_at=? WHERE token_hash=?", (clock.iso(), _digest(token)))
    return shop


def close_session(conn: sqlite3.Connection, token: str | None) -> None:
    if token:
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (_digest(token),))


def line_signature_ok(secret: str, body: bytes, signature: str) -> bool:
    """LINE 官方規定的驗證方式：用原始內容做 HMAC-SHA256 再 base64。"""
    if not secret or not signature:
        return False
    expected = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest())
    return hmac.compare_digest(expected, signature.encode())
