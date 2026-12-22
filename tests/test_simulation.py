"""模擬本身也要測：系統正確時不能誤報，系統寫壞時一定要抓得到。"""

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import evaluate  # noqa: E402
import simulate  # noqa: E402

from harvestloop import money, reconcile  # noqa: E402


def run(seasons=6):
    total = Counter()
    for seed in range(seasons):
        total.update(simulate.season(seed, 60))
    return total


def test_books_balance_over_many_seasons():
    s = run()
    assert s["自動入帳"] > 200 and s["回購單"] > 0
    assert not (s["自動入帳記錯"] or s["帳目錯誤"] or s["庫存錯誤"] or s["重複匯入多算"])


def test_simulation_catches_a_careless_matcher(monkeypatch):
    def careless(receivables, deposits):  # 只要有建議就直接入帳
        used, out = set(), []
        for m in reconcile.match(receivables, deposits):
            ok = m.receivable_ids and not used & set(m.receivable_ids)
            used |= set(m.receivable_ids) if ok else set()
            out.append(reconcile.Match(m.deposit_id, m.receivable_ids, "auto" if ok else "none", m.reason))
        return out

    monkeypatch.setattr(money, "match", careless)
    assert run()["自動入帳記錯"] > 0


def test_parser_quality_does_not_regress():
    for split, floor in (("dev", 16), ("round1", 30), ("round2", 23)):
        catalogs, cases = evaluate.load(split)
        s = evaluate.summarize([evaluate.judge(c, catalogs[c["catalog"]]) for c in cases])
        assert s["silent_errors"] == 0 and s["order_ok"] >= floor, split
