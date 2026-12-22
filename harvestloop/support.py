"""客服閉環。

店家發問 → 先查他自己的資料、再查說明文章 → 答不了就轉給站長 → 站長的回答可以存成新文章，
下次同樣的問題就會自動回答 → 如果是程式問題就開 GitHub Issue → 修好後自動通知當初發問的人。

AI 客服不會自己編答案，只會從已經有的文章裡選；沒把握就說沒把握。
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import math
import os
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import httpx

from . import __version__, clock, db, llm, money, orders, plans
from . import text as T
from .parser import redact

log = logging.getLogger("harvestloop.support")
CONFIDENT = 0.30  # 低於這個分數就不敢回答，轉給真人
MAYBE = 0.12  # 沒把握但有點像的，附上標題讓店家自己看


@dataclass(frozen=True)
class Article:
    key: str
    title: str
    ask: str
    body: str


@lru_cache
def built_in() -> tuple[Article, ...]:
    text = (Path(__file__).parent / "help.md").read_text("utf-8")
    found = []
    for i, block in enumerate(re.split(r"^## ", text, flags=re.M)[1:]):
        head, _, body = block.partition("\n")
        title, _, ask = head.partition("|")
        found.append(Article(f"help-{i}", title.strip(), ask.strip(), body.strip()))
    return tuple(found)


def articles(conn: sqlite3.Connection) -> list[Article]:
    learned = [Article(f"learned-{r['id']}", r["title"], "", r["body"])
               for r in db.rows(conn, "SELECT * FROM articles ORDER BY id")]
    return [*built_in(), *learned]


# ---------------------------------------------------------------- 找答案

_STOP = re.compile(r"請問|我想問|想問|一下|你好|您好|謝謝|老闆|為什麼|怎麼樣|怎麼辦|怎麼|可以|可不可以|如何|什麼|是不是|"
                   r"有沒有|能不能|會不會|嗎|呢|啊|了|的|我|你|要|會|能|有|是|在|這|那|[^\w\u4e00-\u9fff]")


def _grams(value: str) -> Counter:
    grams: Counter = Counter()
    for part in _STOP.sub(" ", T.normalize(value)).split():
        grams.update([part] if len(part) == 1 or part.isascii() else (part[i:i + 2] for i in range(len(part) - 1)))
    return grams


def search(question: str, pool: list[Article]) -> list[tuple[float, Article]]:
    """用兩個字一組的方式比對，罕見的詞分數較高。回傳 0～1 的分數，代表問題裡有多少內容被文章涵蓋。"""
    asked = _grams(question)
    if not asked:
        return []
    heads = [_grams(a.title + " " + a.ask) for a in pool]
    bodies = [_grams(a.body) for a in pool]
    spread = Counter(g for h, b in zip(heads, bodies) for g in h.keys() | b.keys())
    weight = {g: math.log(1 + len(pool) / (1 + spread[g])) for g in asked}
    whole = sum(weight.values())
    scored = [(sum(w * (1 if g in head else 0.35 if g in body else 0) for g, w in weight.items()) / whole, a)
              for head, body, a in zip(heads, bodies, pool)]
    return sorted(scored, key=lambda pair: -pair[0])


def diagnose(conn: sqlite3.Connection, shop_id: int, question: str) -> str:
    """問題跟他自己的單有關時，直接查給他看，比說明文章有用。"""
    body = T.normalize(question)
    code = re.search(r"h\d{4,}", body)
    if code:
        row = db.one(conn, "SELECT id FROM orders WHERE shop_id=? AND lower(code)=?", shop_id, code.group(0))
        if row is None:
            return f"你的店裡沒有 {code.group(0).upper()} 這張單，請確認編號。"
        o = orders.get(conn, shop_id, row["id"])
        if o["status"] == "awaiting":
            hints = [d for d in money.pending(conn, money.ledger_of(shop_id)) if o["id"] in d["targets"]]
            if hints:
                return (f"{o['code']} 還差 {o['due']:,} 元。有一筆 {hints[0]['amount']:,} 元可能是這張單的"
                        f"（{hints[0]['reason']}），請到「收款」確認。")
            why = (f"後五碼是 {o['last5']}，但匯入的明細裡還沒有相符的款項" if o["last5"]
                   else "還沒填後五碼，所以沒辦法自動對帳")
            return f"{o['code']} 還差 {o['due']:,} 元，{why}。"
        state = {"paid": "已付款，等你出貨。要改收款的話，到訂單頁按「對錯了，拿掉款項」",
                 "shipped": "已經出貨，不能再修改", "cancelled": "已經取消", "refunded": "已經標記退款"}[o["status"]]
        return f"{o['code']} {state}。"
    if re.search(r"(?:不能|無法|沒辦法|按不).{0,4}(?:確認|成立|下去|按)", body):
        stuck = [o for o in orders.listing(conn, shop_id, "draft") if o["blocked"]]
        if stuck:
            why = "；".join(f"{o['name'] or '未填姓名'}：" + "、".join(f["text"] for f in o["flags"] if f["level"] == "block")
                           for o in stuck[:3])
            return f"有 {len(stuck)} 張草稿還不能成立。{why}。處理好後按「儲存」，紅色提醒消失就能確認。"
    if re.search(r"(?:剩|還有|用了|用掉).{0,4}(?:幾張|多少張|額度)|額度.{0,4}(?:剩|多少)", body):
        shop = db.one(conn, "SELECT * FROM shops WHERE id=?", shop_id)
        if plans.is_paid(shop):
            return f"你目前的方案不限張數，用到 {clock.local(shop['plan_until'], '%Y/%m/%d')}。"
        return f"免費版這個月已用 {plans.used(conn, shop_id)} 張，上限是 {plans.FREE_ORDERS} 張。"
    return ""


def ask(conn: sqlite3.Connection, shop_id: int, question: str) -> int:
    question = question.strip()[:1000]
    if len(question) < 2:
        raise orders.OrderError("請寫一下遇到什麼問題")
    if db.scalar(conn, "SELECT COUNT(*) FROM tickets WHERE shop_id=? AND created_at>=?", shop_id, clock.days_ago(1)) >= 30:
        raise orders.OrderError("今天問太多次了，請明天再來，或直接寫信給我們")
    answer, key, maybe = diagnose(conn, shop_id, question), "diagnose", []
    if not answer:
        pool = articles(conn)
        ranked = search(question, pool)
        best = ranked[0] if ranked else (0, None)
        if best[0] >= CONFIDENT:
            answer, key = best[1].body, best[1].key
        else:  # 字面上找不到，才請 AI 從現有文章裡挑一篇；它只能選，不能自己寫
            picked = llm.choose(redact(question), {a.key: a.title for a in pool})
            chosen = next((a for a in pool if a.key == picked), None)
            answer, key = (chosen.body, chosen.key) if chosen else ("", "")
            maybe = [a.title for score, a in ranked[:2] if score >= MAYBE]
    with db.tx(conn):
        ticket = conn.execute(
            "INSERT INTO tickets (shop_id, question, state, article, context, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (shop_id, question, "bot" if answer else "open", key, _context(conn, shop_id), clock.iso(), clock.iso())).lastrowid
        hint = f"可以先看看說明文章：{'、'.join(f'「{t}」' for t in maybe)}。" if maybe else ""
        _note(conn, ticket, "bot", answer or f"這題我沒有把握，已經轉給真人。回覆後會在這裡通知你。{hint}")
    return ticket


def _context(conn: sqlite3.Connection, shop_id: int) -> str:
    """幫站長省下來回詢問的基本狀況。只放數量，不放任何客人資料。"""
    shop = db.one(conn, "SELECT * FROM shops WHERE id=?", shop_id)
    count = {r["status"]: r["n"] for r in db.rows(
        conn, "SELECT status, COUNT(*) AS n FROM orders WHERE shop_id=? GROUP BY status", shop_id)}
    return (f"版本 {__version__}／{'付費' if plans.is_paid(shop) else '免費'}／商品 {len(orders.catalog(conn, shop_id))}／"
            f"草稿 {count.get('draft', 0)}／待付款 {count.get('awaiting', 0)}／待出貨 {count.get('paid', 0)}／"
            f"上次匯入明細 {clock.local(shop['last_import_at']) or '沒有'}")


def _note(conn: sqlite3.Connection, ticket_id: int, who: str, body: str) -> None:
    conn.execute("INSERT INTO ticket_notes (ticket_id, who, body, at) VALUES (?,?,?,?)",
                 (ticket_id, who, body[:4000], clock.iso()))


def _ticket(conn: sqlite3.Connection, ticket_id: int, shop_id: int | None = None) -> sqlite3.Row:
    row = db.one(conn, "SELECT * FROM tickets WHERE id=?", ticket_id)
    if row is None or (shop_id is not None and row["shop_id"] != shop_id):
        raise orders.OrderError("找不到這個問題")
    return row


def _move(conn: sqlite3.Connection, ticket_id: int, state: str, unread: bool = False) -> None:
    conn.execute("UPDATE tickets SET state=?, unread=?, updated_at=? WHERE id=?",
                 (state, int(unread), clock.iso(), ticket_id))


# ---------------------------------------------------------------- 店家

def verdict(conn: sqlite3.Connection, shop_id: int, ticket_id: int, solved: bool, more: str = "") -> None:
    with db.tx(conn):
        if _ticket(conn, ticket_id, shop_id)["state"] == "done" and solved:
            return
        if more.strip():
            _note(conn, ticket_id, "user", more.strip())
        _move(conn, ticket_id, "done" if solved else "open")


def listing(conn: sqlite3.Connection, shop_id: int | None = None, *states: str) -> list[dict]:
    where, args = [], []
    if shop_id is not None:
        where, args = ["t.shop_id=?"], [shop_id]
    if states:
        where.append(f"t.state IN ({','.join('?' * len(states))})")
        args += states
    sql = "SELECT t.*, s.name AS shop FROM tickets t JOIN shops s ON s.id=t.shop_id"
    sql += (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY t.updated_at DESC, t.id DESC LIMIT 100"
    return [{**dict(r), "notes": db.rows(conn, "SELECT * FROM ticket_notes WHERE ticket_id=? ORDER BY id", r["id"])}
            for r in db.rows(conn, sql, *args)]


def unread(conn: sqlite3.Connection, shop_id: int) -> int:
    return db.scalar(conn, "SELECT COUNT(*) FROM tickets WHERE shop_id=? AND unread=1", shop_id)


# ---------------------------------------------------------------- 站長

def reply(conn: sqlite3.Connection, ticket_id: int, body: str, learn_as: str = "") -> None:
    """回覆店家。learn_as 有填時，把這次的回答存成文章，下次就能自動回答。"""
    if not body.strip():
        raise orders.OrderError("請填寫回覆內容")
    with db.tx(conn):
        _ticket(conn, ticket_id)
        _note(conn, ticket_id, "owner", body.strip())
        conn.execute("UPDATE tickets SET draft='' WHERE id=?", (ticket_id,))
        _move(conn, ticket_id, "replied", unread=True)
        if learn_as.strip():
            conn.execute("INSERT INTO articles (title, body, created_at) VALUES (?,?,?)",
                         (learn_as.strip()[:80], body.strip()[:2000], clock.iso()))


def issue_text(ticket: sqlite3.Row) -> tuple[str, str]:
    """Issue 是公開的，所以先遮掉個資；站長送出前還會再看一次。"""
    question = redact(ticket["question"])
    title = "[回報] " + re.sub(r"\s+", " ", question)[:60]
    quoted = "> " + question.replace("\n", "\n> ")
    return title, f"店家回報：\n\n{quoted}\n\n環境：{ticket['context']}\n\n回報編號：T{ticket['id']}"


def open_issue(conn: sqlite3.Connection, ticket_id: int, title: str, body: str,
               client: httpx.Client | None = None) -> int:
    repo, token = os.getenv("GITHUB_REPO", ""), os.getenv("GITHUB_TOKEN", "")
    if not repo or not token:
        raise orders.OrderError("還沒設定 GITHUB_REPO 和 GITHUB_TOKEN")
    if _ticket(conn, ticket_id)["issue_no"]:
        raise orders.OrderError("這個問題已經開過 Issue 了")
    owned = client is None
    client = client or httpx.Client(timeout=15)
    try:
        answer = client.post(f"https://api.github.com/repos/{repo}/issues",
                             headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                             json={"title": title[:200], "body": body[:8000], "labels": ["from-support"]})
        answer.raise_for_status()
        number = int(answer.json()["number"])
    except (httpx.HTTPError, ValueError, KeyError) as error:
        log.warning("開 Issue 失敗：%s", type(error).__name__)
        raise orders.OrderError("GitHub 沒有回應，請稍後再試") from None
    finally:
        if owned:
            client.close()
    with db.tx(conn):
        conn.execute("UPDATE tickets SET issue_no=? WHERE id=?", (number, ticket_id))
        _note(conn, ticket_id, "bot", "確認是程式的問題，已經排入修正。修好會在這裡通知你。")
        _move(conn, ticket_id, "fixing", unread=True)
    return number


def github_signature_ok(body: bytes, signature: str) -> bool:
    secret = os.getenv("GITHUB_WEBHOOK_SECRET", "")
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return bool(secret) and hmac.compare_digest(expected.encode(), signature.encode())


def issue_closed(conn: sqlite3.Connection, number: int, completed: bool) -> int:
    """GitHub 上的 Issue 關閉時呼叫。真的修好才通知店家；決定不修的退回站長，由人說明。"""
    found = db.rows(conn, "SELECT id FROM tickets WHERE issue_no=? AND state='fixing'", number)
    with db.tx(conn):
        for row in found:
            if completed:
                _note(conn, row["id"], "bot", "你回報的問題已經修好了，謝謝你告訴我們。如果還是不行，再按「沒有解決」。")
                _move(conn, row["id"], "replied", unread=True)
            else:
                _move(conn, row["id"], "open")
    return len(found)


def numbers(conn: sqlite3.Connection) -> dict:
    """客服有沒有越來越輕鬆：看有多少問題不用真人就解決。"""
    total = db.scalar(conn, "SELECT COUNT(*) FROM tickets")
    auto = db.scalar(conn, "SELECT COUNT(*) FROM tickets t WHERE state='done' AND NOT EXISTS"
                           " (SELECT 1 FROM ticket_notes n WHERE n.ticket_id=t.id AND n.who='owner') AND issue_no IS NULL")
    return {"total": total, "auto": auto, "rate": round(auto / total * 100) if total else None,
            "waiting": db.scalar(conn, "SELECT COUNT(*) FROM tickets WHERE state='open'"),
            "learned": db.scalar(conn, "SELECT COUNT(*) FROM articles")}
