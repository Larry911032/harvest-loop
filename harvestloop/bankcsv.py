"""讀銀行匯出的明細 CSV。各家欄位名稱不同，這裡用關鍵字找欄位。

看不懂的列不會默默丟掉，會列在 skipped 回報給賣家。
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections import Counter
from dataclasses import dataclass, field

from . import text as T

DATE_KEYS = ("交易日期", "交易日", "帳務日期", "記帳日", "入帳日", "日期", "date")
IN_KEYS = ("存入金額", "存入", "收入", "貸方", "轉入", "入帳金額", "credit", "deposit")
OUT_KEYS = ("支出", "提出", "借方", "轉出", "debit", "withdraw")
AMOUNT_KEYS = ("交易金額", "金額", "amount")
ACCOUNT_KEYS = ("對方帳號", "轉出入帳號", "轉入轉出帳號", "轉出帳號", "匯款帳號", "帳號", "account")
MEMO_KEYS = ("備註", "附言", "摘要", "說明", "存摺備註", "memo", "note")


@dataclass
class BankRow:
    date: str
    amount: int
    last5: str
    memo: str
    fingerprint: str


@dataclass
class BankFile:
    rows: list[BankRow] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    outgoing: int = 0


class BankFileError(ValueError):
    """檔案格式完全看不懂，訊息直接給使用者看。"""


def decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp950"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise BankFileError("檔案編碼看不懂，請用銀行網站直接下載的 CSV")


def _column(header: list[str], keys: tuple[str, ...], taken: set[int]) -> int | None:
    for key in keys:
        for i, cell in enumerate(header):
            if i not in taken and key in cell.lower().replace(" ", ""):
                return i
    return None


def parse_amount(cell: str) -> int | None:
    """'NT$1,280.00' → 1280；空白或 0 → 0；看不懂 → None。"""
    cleaned = re.sub(r"[,\s$]|NT|TWD|元", "", cell or "", flags=re.I)
    if cleaned in ("", "-", "--"):
        return 0
    match = re.fullmatch(r"([+-]?)(\d+)(?:\.(\d{1,2}))?", cleaned)
    if not match or int(match.group(3) or 0):
        return None
    return int(match.group(2)) * (-1 if match.group(1) == "-" else 1)


def parse_date(cell: str) -> str | None:
    """支援 2026/12/22、2026-12-22、20261222 和民國 115/12/22、1151222。"""
    match = re.match(r"\s*(\d{2,4})[/.-](\d{1,2})[/.-](\d{1,2})", cell) or \
        re.match(r"\s*(\d{3,4})(\d{2})(\d{2})(?!\d)", cell)
    if not match:
        return None
    year, month, day = map(int, match.groups())
    year += 1911 if year < 1000 else 0
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def _last5(account: str, memo: str) -> str:
    number = T.digits(account)
    if len(number) >= 5:
        return number[-5:]
    runs = re.findall(r"\d{5,16}", memo)
    return runs[0][-5:] if len(runs) == 1 else ""


def load(data: bytes) -> BankFile:
    content = decode(data)
    sample = content[:2000]
    delimiter = "\t" if sample.count("\t") > sample.count(",") else ","
    table = list(csv.reader(io.StringIO(content), delimiter=delimiter))

    for start, header in enumerate(table[:20]):  # 有些銀行前幾列是戶名、查詢區間
        taken: set[int] = set()
        cols: dict[str, int | None] = {}
        for name, keys in (("date", DATE_KEYS), ("in", IN_KEYS), ("out", OUT_KEYS), ("amount", AMOUNT_KEYS),
                           ("account", ACCOUNT_KEYS), ("memo", MEMO_KEYS)):
            cols[name] = _column(header, keys, taken)
            if cols[name] is not None:
                taken.add(cols[name])
        money = cols["in"] if cols["in"] is not None else cols["amount"]
        if cols["date"] is not None and money is not None:
            break
    else:
        raise BankFileError("找不到「日期」和「存入金額」欄位，請確認是銀行的交易明細")

    out = BankFile()
    seen: Counter[str] = Counter()

    def cell(row: list[str], index: int | None) -> str:
        return row[index].strip().strip("'=\"") if index is not None and index < len(row) else ""

    for number, row in enumerate(table[start + 1:], start + 2):
        if not any(c.strip() for c in row):
            continue
        day, amount = parse_date(cell(row, cols["date"])), parse_amount(cell(row, money))
        if day is None or amount is None:
            out.skipped.append(f"第 {number} 列：" + " ".join(c for c in row if c.strip())[:40])
            continue
        if amount <= 0:
            out.outgoing += 1
            continue
        account, memo = cell(row, cols["account"]), cell(row, cols["memo"])
        # 同一天可能真的有兩筆一模一樣的匯款，所以把「第幾次出現」也算進指紋，
        # 這樣重複匯入同一個檔案不會重複入帳，兩筆真的一樣的也不會被吃掉一筆。
        key = "|".join((day, str(amount), T.digits(account), memo))
        seen[key] += 1
        digest = hashlib.sha256(f"{key}|{seen[key]}".encode()).hexdigest()[:32]
        out.rows.append(BankRow(day, amount, _last5(account, memo), memo, digest))
    return out
