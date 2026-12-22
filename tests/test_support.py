import hashlib
import hmac
import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from harvestloop import auth, db, llm, manage, support
from harvestloop.app import app

from .conftest import awaiting, bank, draft, make_shop, pid

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))


@pytest.fixture
def web(conn):
    with TestClient(app, headers={"origin": "http://testserver"}) as client:
        yield client


@pytest.fixture
def boss(web, conn):
    make_shop(conn, "站長", "root@example.com", is_admin=True)
    web.post("/login", data={"email": "root@example.com", "password": "password123"})
    return web


def state(conn, ticket):
    return db.scalar(conn, "SELECT state FROM tickets WHERE id=?", ticket)


def last(conn, ticket):
    return db.scalar(conn, "SELECT body FROM ticket_notes WHERE ticket_id=? ORDER BY id DESC", ticket)


def test_known_question_is_answered(conn, shop):
    t = support.ask(conn, shop, "明細匯入兩次會重複算嗎")
    assert state(conn, t) == "bot" and "不會重複算" in last(conn, t)


def test_unknown_question_goes_to_human_and_says_so(conn, shop):
    t = support.ask(conn, shop, "可以串蝦皮嗎")
    assert state(conn, t) == "open" and "沒有把握" in last(conn, t)


def test_looks_up_his_own_order(conn, shop):
    oid = awaiting(conn, shop)
    assert "還沒填後五碼" in last(conn, support.ask(conn, shop, "h1001為什麼沒對到"))
    conn.execute("UPDATE orders SET last5='12345' WHERE id=?", (oid,))
    bank(conn, shop, (900, "12345"))
    assert "少 100 元" in last(conn, support.ask(conn, shop, "H1001 為什麼沒對到"))


def test_cannot_look_up_other_shops_order(conn, shop):
    other = make_shop(conn, "別家", "b@example.com")
    awaiting(conn, other)
    assert "沒有 H1001" in last(conn, support.ask(conn, shop, "H1001 怎麼了"))


def test_explains_blocked_draft(conn, shop):
    draft(conn, shop, address="")
    assert "缺地址" in last(conn, support.ask(conn, shop, "為什麼不能確認"))


def test_human_answer_becomes_automatic_next_time(conn, shop):
    first = support.ask(conn, shop, "可以串蝦皮嗎")
    support.reply(conn, first, "目前還不能串蝦皮，可以先把訂單貼進來。", "可以串蝦皮嗎")
    assert support.unread(conn, shop) == 1
    again = support.ask(conn, make_shop(conn, "別家", "b@example.com"), "請問可以串蝦皮嗎")
    assert state(conn, again) == "bot" and "目前還不能串蝦皮" in last(conn, again)


def test_unsolved_goes_back_to_human(conn, shop):
    t = support.ask(conn, shop, "運費怎麼設定")
    support.verdict(conn, shop, t, False, "我設了沒有用")
    assert state(conn, t) == "open"


def test_other_shop_cannot_touch_ticket(conn, shop):
    from harvestloop.orders import OrderError
    t = support.ask(conn, shop, "可以串蝦皮嗎")
    with pytest.raises(OrderError):
        support.verdict(conn, make_shop(conn, "別家", "b@example.com"), t, True)


def test_issue_hides_personal_data_then_notifies_when_fixed(conn, shop, web, monkeypatch):
    monkeypatch.setenv("GITHUB_REPO", "me/app")
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "s")
    t = support.ask(conn, shop, "蝦皮壞掉 王小明 0912345678 彰化縣大村鄉中正西路207巷39號")
    title, body = support.issue_text(db.one(conn, "SELECT * FROM tickets WHERE id=?", t))
    assert not any(x in title + body for x in ("0912345678", "中正西路", "王小明"))
    sent = []

    def github(request):
        sent.append(json.loads(request.content))
        return httpx.Response(201, json={"number": 7})

    assert support.open_issue(conn, t, title, body, httpx.Client(transport=httpx.MockTransport(github))) == 7
    assert sent[0]["labels"] == ["from-support"] and state(conn, t) == "fixing"

    def close(reason, secret="s"):
        raw = json.dumps({"action": "closed", "issue": {"number": 7, "state_reason": reason}}).encode()
        sign = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        return web.post("/github/webhook", content=raw, headers={"x-hub-signature-256": sign, "x-github-event": "issues"})

    assert close("completed", "wrong").status_code == 403 and state(conn, t) == "fixing"
    assert close("completed").json() == {"notified": 1}
    assert state(conn, t) == "replied" and "修好了" in last(conn, t) and support.unread(conn, shop) >= 1


def test_wont_fix_returns_to_owner_without_false_promise(conn, shop):
    t = support.ask(conn, shop, "可以串蝦皮嗎")
    conn.execute("UPDATE tickets SET state='fixing', issue_no=3 WHERE id=?", (t,))
    support.issue_closed(conn, 3, False)
    assert state(conn, t) == "open" and "修好" not in last(conn, t)


def test_webhook_closed_without_secret(web, monkeypatch):
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)
    sign = "sha256=" + hmac.new(b"", b"{}", hashlib.sha256).hexdigest()
    assert web.post("/github/webhook", content=b"{}", headers={"x-hub-signature-256": sign}).status_code == 403


def test_ai_may_only_choose_existing_article():
    def client(answer):
        reply = httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})
        return httpx.Client(transport=httpx.MockTransport(lambda _: reply))
    chain, titles = [llm.Provider("https://x.test", "m")], {"help-1": "甲"}
    assert llm.choose("q", titles, chain, client({"article": "help-1"})) == "help-1"
    for bad in ({"article": "編的"}, {"article": ["help-1"]}, {}, []):
        assert llm.choose("q", titles, chain, client(bad)) == ""


def test_support_exam_wrong_answers_do_not_grow():
    import evaluate_support
    assert evaluate_support.run("support_exam")[0]["答錯"] <= 1
    assert evaluate_support.run("support_dev")[0]["答錯"] == 0


# ---------------------------------------------------------------- 網頁與 API

def test_owner_pages_and_reply(boss, conn, shop):
    t = support.ask(conn, shop, "可以串蝦皮嗎")
    assert "可以串蝦皮嗎" in boss.get("/admin/support").text
    boss.post(f"/admin/support/{t}/reply", data={"body": "還不行", "learn_as": "串蝦皮"})
    assert state(conn, t) == "replied" and db.scalar(conn, "SELECT COUNT(*) FROM articles") == 1


def test_seller_help_flow_and_public_pages(web, conn, shop):
    web.post("/login", data={"email": "a@example.com", "password": "password123"})
    assert "不會重複算" in web.post("/app/help", data={"question": "明細匯入兩次會重複算嗎"}).text
    web.post("/app/help/1", data={"solved": "1"})
    assert state(conn, 1) == "done" and support.numbers(conn)["rate"] == 100
    assert web.get("/admin/support").status_code == 404
    for path in ("/privacy", "/guide", "/sw.js"):
        assert web.get(path).status_code == 200
    assert web.get("/manifest.webmanifest").json()["share_target"]["action"] == "/app/share"


def test_capture_api_needs_right_token(web, conn, shop):
    good = {"authorization": "Bearer " + auth.new_token(conn, shop, "capture")}
    assert web.get("/api/capture", headers=good).json() == {"shop": "阿賢葡萄園"}
    assert web.post("/api/capture", data={"text": "5斤兩盒 0912345678 自取"}, headers=good).json()["drafts"] == 1
    assert web.post("/api/capture", files={"image": ("x.png", b"junk")}, headers=good).status_code == 400
    for bad in ({}, {"authorization": "Bearer x"}, {"authorization": "Bearer " + auth.new_token(conn, shop, "support")}):
        assert web.get("/api/capture", headers=bad).status_code == 401
    old = good
    auth.new_token(conn, shop, "capture")
    assert web.get("/api/capture", headers=old).status_code == 401


def test_assistant_can_draft_but_not_send(boss, conn, shop):
    t = support.ask(conn, shop, "可以串蝦皮嗎 我是王小明 0912345678")
    root = db.scalar(conn, "SELECT id FROM shops WHERE is_admin=1")
    helper = {"authorization": "Bearer " + auth.new_token(conn, root, "support")}
    seen = boss.get("/api/support", headers=helper)
    assert "0912345678" not in seen.text and seen.json()["tickets"][0]["id"] == t
    assert boss.post(f"/api/support/{t}/draft", data={"body": "草稿內容"}, headers=helper).status_code == 200
    assert state(conn, t) == "open" and support.unread(conn, shop) == 0
    assert "草稿內容" in boss.get("/admin/support").text
    seller = {"authorization": "Bearer " + auth.new_token(conn, shop, "support")}
    assert boss.get("/api/support", headers=seller).status_code == 401


def test_image_belongs_to_one_shop(web, conn, shop):
    conn.execute("INSERT INTO images (shop_id, fingerprint, jpeg, created_at) VALUES (?,?,?,?)", (shop, "f", b"jpg", "x"))
    make_shop(conn, "別家", "b@example.com")
    web.post("/login", data={"email": "b@example.com", "password": "password123"})
    assert web.get("/app/images/1").status_code == 404
    web.post("/login", data={"email": "a@example.com", "password": "password123"})
    assert web.get("/app/images/1").content == b"jpg"


def test_upload_reports_bad_image_without_crash(web, conn, shop):
    web.post("/login", data={"email": "a@example.com", "password": "password123"})
    page = web.post("/app/inbox/images", files=[("files", ("a.png", b"junk")), ("files", ("b.png", b"junk"))])
    assert page.status_code == 200 and "不是看得懂的圖片" in page.text


def test_delete_shop_removes_everything(conn, shop):
    make_shop(conn, "留下的", "keep@example.com")
    oid = awaiting(conn, shop, last5="12345", items={pid(conn, shop): 1})
    bank(conn, shop, (1000, "12345"))
    support.ask(conn, shop, "可以串蝦皮嗎")
    conn.execute("INSERT INTO images (shop_id, fingerprint, jpeg, created_at) VALUES (?,?,?,?)", (shop, "f", b"j", "x"))
    assert manage.main(["delete-shop", "a@example.com"]) == 0
    dump = "\n".join(conn.iterdump())
    assert "王小明" not in dump and "阿賢" not in dump and "留下的" in dump and oid
