"""對帳引擎：哪一筆匯款是哪一張單的錢。

純函式、不碰資料庫，所以「賣家收買家的錢」和「平台收賣家的訂閱費」共用同一套。

核心規則：**只有唯一解才自動入帳**。只要有第二種可能，就變成建議，讓人按。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations


@dataclass(frozen=True)
class Receivable:
    id: int
    amount: int  # 還沒收到的金額
    last5: str = ""
    code: str = ""
    owner: str = ""  # 同一個客人的單才能合併付款
    name: str = ""


@dataclass(frozen=True)
class Deposit:
    id: int
    amount: int
    last5: str = ""
    memo: str = ""


@dataclass(frozen=True)
class Match:
    deposit_id: int
    receivable_ids: tuple[int, ...]
    level: str  # auto / suggest / none
    reason: str


def match(receivables: list[Receivable], deposits: list[Deposit]) -> list[Match]:
    by_key: dict[tuple[str, int], list[Receivable]] = defaultdict(list)
    by_last5: dict[str, list[Receivable]] = defaultdict(list)
    by_amount: dict[int, list[Receivable]] = defaultdict(list)
    for r in receivables:
        by_amount[r.amount].append(r)
        if r.last5:
            by_key[r.last5, r.amount].append(r)
            by_last5[r.last5].append(r)
    same: dict[tuple[str, int], list[Deposit]] = defaultdict(list)
    for d in deposits:
        same[d.last5, d.amount].append(d)

    result: dict[int, Match] = {}
    taken: set[int] = set()

    # 第一輪：備註寫了訂單編號，或「後五碼＋金額」唯一對上
    for d in deposits:
        coded = [r for r in receivables if r.code and r.code.lower() in d.memo.lower() and r.amount == d.amount]
        if len(coded) == 1 and coded[0].id not in taken:
            taken.add(coded[0].id)
            result[d.id] = Match(d.id, (coded[0].id,), "auto", "備註有訂單編號，金額相符")
    for (last5, amount), group in same.items():
        group = [d for d in group if d.id not in result]
        targets = [r for r in by_key.get((last5, amount), []) if r.id not in taken] if last5 else []
        if not group or not targets:
            continue
        one_owner = len({r.owner or r.id for r in targets}) == 1
        if len(group) == len(targets) and one_owner:  # 含最常見的一對一
            for d, r in zip(group, targets):
                taken.add(r.id)
                result[d.id] = Match(d.id, (r.id,), "auto", "後五碼和金額都相符")

    # 第二輪：剩下的只給建議
    for d in deposits:
        if d.id not in result:
            result[d.id] = _suggest(d, by_key, by_last5, by_amount, taken)
    return [result[d.id] for d in deposits]


def _suggest(d: Deposit, by_key, by_last5, by_amount, taken: set[int]) -> Match:
    def free(rows: list[Receivable]) -> list[Receivable]:
        return [r for r in rows if r.id not in taken]

    if d.last5:
        exact = by_key.get((d.last5, d.amount), [])
        if exact and not free(exact):
            return Match(d.id, (), "none", "這張單已經有另一筆錢了，可能重複匯款")
        if free(exact):
            return Match(d.id, (free(exact)[0].id,), "suggest", "後五碼和金額相符，但不只一種可能")
        same_account = free(by_last5.get(d.last5, []))
        owners = defaultdict(list)
        for r in same_account:
            owners[r.owner or r.id].append(r)
        for rows in owners.values():
            for size in range(2, min(len(rows), 5) + 1):
                hits = [c for c in combinations(rows[:10], size) if sum(r.amount for r in c) == d.amount]
                if len(hits) == 1:
                    return Match(d.id, tuple(r.id for r in hits[0]), "suggest", f"一次付了 {size} 張單")
        if len(same_account) == 1:
            gap = d.amount - same_account[0].amount
            word = f"多 {gap} 元" if gap > 0 else f"少 {-gap} 元"
            return Match(d.id, (same_account[0].id,), "suggest", f"後五碼相符，但金額{word}")

    # 訂單自己寫了別的後五碼，就不能只靠金額相同去猜
    rows = [r for r in free(by_amount.get(d.amount, [])) if not (r.last5 and d.last5)]
    named = [r for r in rows if r.name and len(r.name) >= 2 and r.name in d.memo]
    if len(named) == 1:
        return Match(d.id, (named[0].id,), "suggest", "金額相符，備註有客人名字")
    if len(rows) == 1:
        return Match(d.id, (rows[0].id,), "suggest", "只有金額相符，請確認是誰匯的")
    if len(rows) > 1:
        return Match(d.id, (), "none", f"有 {len(rows)} 張單都是這個金額，要問客人")
    return Match(d.id, (), "none", "找不到對應的單")
