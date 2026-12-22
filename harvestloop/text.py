"""中文訊息的共用小工具：全形轉半形、中文數字、遮個資。"""

from __future__ import annotations

import re
import unicodedata
from datetime import date

_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9}
CN_NUM = "零〇一二兩三四五六七八九十"
# 規格單位：出現在商品名裡的「五斤」要先統一成「5斤」，才對得上商品清單
SPEC_UNITS = "斤|公斤|台斤|kg|g|克|入|粒|顆"


def cn_to_int(text: str) -> int | None:
    """「十二」→12、「兩」→2、「15」→15；看不懂回 None。支援到 99。"""
    text = text.strip()
    if not text:
        return None
    if text.isascii() and text.isdigit():
        return int(text)
    if "十" in text:
        left, _, right = text.partition("十")
        if "十" in right or len(left) > 1 or len(right) > 1:
            return None
        tens = _DIGITS.get(left) if left else 1
        ones = _DIGITS.get(right) if right else 0
        return None if tens is None or ones is None else tens * 10 + ones
    return _DIGITS.get(text) if len(text) == 1 else None


def normalize(text: str) -> str:
    """全形轉半形、小寫、臺→台、規格的中文數字轉阿拉伯數字。"""
    text = unicodedata.normalize("NFKC", text or "").replace("臺", "台").replace("\r\n", "\n")
    text = re.sub(r"[ \t\u3000]+", " ", text).strip().lower()

    def spec(match: re.Match) -> str:
        value = cn_to_int(match.group(1))
        return match.group(0) if value is None else f"{value}{match.group(2)}"

    text = re.sub(rf"(?<=\d)(?=[{CN_NUM}]{{1,3}}\s*(?:{SPEC_UNITS}))", " ", text)  # 「+2五斤」不能黏成「25斤」

    return re.sub(rf"([{CN_NUM}]{{1,3}})\s*({SPEC_UNITS})", spec, text)


def digits(text: str) -> str:
    return re.sub(r"\D", "", text or "")


def format_phone(raw: str) -> str:
    """統一成 0912-345-678，順便避免試算表吃掉開頭的 0。"""
    number = digits(raw)
    if number.startswith("886"):
        number = "0" + number[3:]
    if re.fullmatch(r"09\d{8}", number):
        return f"{number[:4]}-{number[4:7]}-{number[7:]}"
    return number


def mask_name(name: str) -> str:
    return name[:1] + "○" * max(len(name) - 1, 0) if name else ""


def mask_phone(phone: str) -> str:
    number = digits(phone)
    return f"{number[:4]}-***-{number[-3:]}" if len(number) >= 9 else ("***" if number else "")


def mask_address(address: str) -> str:
    return address[:6] + "……" if len(address) > 6 else address


def split_words(value: str) -> list[str]:
    """別名可以用頓號、逗號或換行隔開。"""
    return re.split(r"[、,，\n]+", value or "")


def day(iso_day: str) -> str:
    """2026-12-25 → 12/25（五）"""
    when = date.fromisoformat(iso_day)
    return f"{when.month}/{when.day}（{'一二三四五六日'[when.weekday()]}）"


def day_label(order: dict) -> str:
    """12/25（五）寄出／到貨。沒講清楚的就只寫日期。"""
    if not order["ship_date"]:
        return ""
    return day(order["ship_date"]) + {"寄": "寄出", "到": "到貨"}.get(order["date_is"], "")
