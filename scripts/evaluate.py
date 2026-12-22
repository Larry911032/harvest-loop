"""解析評測：python scripts/evaluate.py [dev|round1|round2] [--verbose]

dev    ：寫程式時一直看著調整的題目
round1 ：第一次考試。考完後拿錯題來改程式，所以之後再跑的分數不能當成考試成績
round2 ：改完後重新出的題目。README 引用的是「第一次跑」的成績

最重要的指標不是正確率，而是「沉默錯誤」：判讀錯了，卻沒有提醒賣家看。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harvestloop import guard, text  # noqa: E402
from harvestloop.parser import Product, parse  # noqa: E402

TODAY = date(2026, 12, 22)


def load(name: str) -> tuple[dict, list[dict]]:
    catalogs = {key: [Product(p["id"], p["name"], p["price"], tuple(p["aliases"]), p["unit"]) for p in rows]
                for key, rows in json.loads((ROOT / "data/eval/catalogs.json").read_text("utf-8")).items()}
    lines = (ROOT / f"data/eval/{name}.jsonl").read_text("utf-8").splitlines()
    return catalogs, [json.loads(line) for line in lines if line.strip()]


def squash(value: str) -> str:
    return text.normalize(value).replace(" ", "")


def judge(case: dict, catalog: list[Product]) -> dict:
    got = parse(case["text"], catalog, case["sender"], TODAY)
    wrong = []
    if got.intent != case["intent"]:
        wrong.append(f"意圖 {got.intent}≠{case['intent']}")
    if case["intent"] == "order":
        want = {int(k): v for k, v in case["items"].items()}
        if got.items != want:
            wrong.append(f"品項 {got.items}≠{want}")
        if case["name"] and got.name != text.normalize(case["name"]):
            wrong.append(f"姓名 {got.name}≠{case['name']}")
        if text.digits(got.phone) != case["phone"] and not (case["unclear"] and not case["phone"]):
            wrong.append(f"電話 {got.phone}≠{case['phone']}")
        if squash(got.address) != squash(case["address"]) and not (case["unclear"] and not case["address"]):
            wrong.append(f"地址 {got.address}≠{case['address']}")
        if got.delivery != case["delivery"]:
            wrong.append(f"取貨 {got.delivery}≠{case['delivery']}")
    if case["last5"] and got.last5 != case["last5"]:
        wrong.append(f"後五碼 {got.last5}≠{case['last5']}")
    flags = [f.code for f in got.flags]
    if got.intent == "order":  # 跟實際畫面一樣，第二層檢查的提醒也算
        order = {"items": got.items, "name": got.name, "phone": got.phone,
                 "address": got.address, "delivery": got.delivery}
        flags += [f.code for f in guard.check(order, {p.id: p for p in catalog})]
    return {"id": case["id"], "intent": case["intent"], "got_intent": got.intent, "wrong": wrong, "flags": flags,
            "unclear": case["unclear"], "text": case["text"]}


def summarize(rows: list[dict]) -> dict:
    orders = [r for r in rows if r["intent"] == "order"]
    drafted = [r for r in rows if r["got_intent"] == "order"]
    clean = [r for r in drafted if not r["flags"]]
    unclear = [r for r in orders if r["unclear"]]
    # 訂單被當成別的類型時，會進「待處理訊息」讓人看，不會變成錯單，但仍算判讀錯
    return {
        "messages": len(rows), "orders": len(orders),
        "intent_ok": sum(not any(w.startswith("意圖") for w in r["wrong"]) for r in rows),
        "order_ok": sum(not r["wrong"] for r in orders),
        "clean": len(clean), "silent_errors": sum(bool(r["wrong"]) for r in clean),
        "unclear": len(unclear), "unclear_caught": sum(bool(r["flags"]) or r["got_intent"] != "order" for r in unclear),
    }


def main() -> None:
    args = argparse.ArgumentParser()
    args.add_argument("split", nargs="?", default="round2", choices=["dev", "round1", "round2"])
    args.add_argument("--verbose", action="store_true")
    options = args.parse_args()
    catalogs, cases = load(options.split)
    rows = [judge(c, catalogs[c["catalog"]]) for c in cases]
    s = summarize(rows)
    print(f"[{options.split}] 訊息 {s['messages']} 則，其中訂單 {s['orders']} 則")
    print(f"  意圖判斷正確        {s['intent_ok']}/{s['messages']}")
    print(f"  訂單所有欄位全對    {s['order_ok']}/{s['orders']}")
    print(f"  沒有任何提醒的草稿  {s['clean']}（可以直接按確認）")
    print(f"  其中其實是錯的      {s['silent_errors']}（沉默錯誤，越低越好）")
    print(f"  本來就模糊的訂單    {s['unclear_caught']}/{s['unclear']} 有被攔下來")
    if options.verbose:
        for r in rows:
            if r["wrong"]:
                print(f"  {r['id']} {'沉默!' if not r['flags'] else '有提醒'} {r['wrong']} {r['flags']} ｜ "
                      + r["text"].replace("\n", "／"))


if __name__ == "__main__":
    main()
