"""看圖：對話截圖 → 訊息，轉帳截圖 → 金額與後五碼。

文字辨識在自己的主機上跑（RapidOCR），不用付費，照片不會傳給別人。
沒有安裝時其他功能照常使用：pip install "harvestloop[image]"

讀出來的東西一樣只是草稿。轉帳截圖更嚴格：**截圖不算收到錢**，只拿來找線索。
"""

from __future__ import annotations

import hashlib
import io
import re
import threading
from dataclasses import dataclass, field

from . import text as T
from .bankcsv import parse_date
from .parser import RawMessage

MAX_BYTES = 8_000_000
MAX_PIXELS = 30_000_000
LONG_SIDE = 2400

_lock = threading.Lock()
_engine = None


class ImageError(ValueError):
    """訊息會直接顯示給使用者看。"""


@dataclass
class Line:
    text: str
    left: float
    top: float
    right: float
    bottom: float
    score: float = 1.0

    @property
    def height(self) -> float:
        return self.bottom - self.top


@dataclass
class Slip:
    amount: int = 0
    last5: str = ""  # 轉出帳號（客人）
    to_last5: str = ""  # 轉入帳號（應該是賣家）
    day: str = ""
    serial: str = ""
    failed: bool = False


@dataclass
class Picture:
    kind: str  # slip / chat / empty
    lines: list[Line] = field(default_factory=list)
    messages: list[RawMessage] = field(default_factory=list)
    slip: Slip | None = None
    unsure: bool = False  # 有字看不清楚


def available() -> bool:
    try:
        import cv2  # noqa: F401
        import rapidocr  # noqa: F401
    except ImportError:
        return False
    return True


def clean(data: bytes) -> tuple[bytes, str]:
    """重新存成 JPEG：縮小、轉正、拿掉照片裡的拍攝地點等資訊，也確保真的是圖片。回傳（圖片, 指紋）。"""
    from PIL import Image, ImageOps, UnidentifiedImageError
    if len(data) > MAX_BYTES:
        raise ImageError("圖片太大，請選 8MB 以內的")
    try:
        with Image.open(io.BytesIO(data)) as raw:
            if raw.width * raw.height > MAX_PIXELS:
                raise ImageError("圖片尺寸太大，請截小一點的範圍")
            if min(raw.size) < 40:
                raise ImageError("圖片太小，看不清楚")
            picture = ImageOps.exif_transpose(raw).convert("RGB")
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError):
        raise ImageError("這個檔案不是看得懂的圖片，請用 JPG 或 PNG") from None
    picture.thumbnail((LONG_SIDE, LONG_SIDE))
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=88)
    return out.getvalue(), hashlib.sha256(picture.tobytes()).hexdigest()[:32]


def recognize(jpeg: bytes) -> tuple[list[Line], int]:
    """回傳（每一行文字與位置, 圖片寬度）。"""
    global _engine
    if not available():
        raise ImageError("這台主機還沒安裝圖片辨識，請先用文字貼上")
    import cv2
    import numpy as np
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    height, width = image.shape[:2]
    if width < 700:  # 小圖放大兩倍，小字才看得清楚
        image = cv2.resize(image, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    # 右緣的「號」等單字容易被切掉，四周補一圈邊
    image = cv2.copyMakeBorder(image, 24, 24, 24, 24, cv2.BORDER_REPLICATE)
    with _lock:  # 模型共用一份，一次處理一張，避免把主機記憶體用光
        if _engine is None:
            from rapidocr import RapidOCR
            _engine = RapidOCR(params={"Global.log_level": "warning"})
        result = _engine(image)
    if result.txts is None:
        return [], image.shape[1]
    lines = []
    for words, box, score in zip(result.txts, result.boxes, result.scores):
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        if words.strip():
            lines.append(Line(words.strip(), min(xs), min(ys), max(xs), max(ys), float(score)))
    return merge_rows(lines), image.shape[1]


def merge_rows(lines: list[Line]) -> list[Line]:
    """同一行被切成兩段、而且靠得很近時接回來。"""
    lines = sorted(lines, key=lambda x: (x.top, x.left))
    out: list[Line] = []
    for line in lines:
        for other in reversed(out[-4:]):
            overlap = min(line.bottom, other.bottom) - max(line.top, other.top)
            gap = line.left - other.right
            if overlap > 0.6 * min(line.height, other.height) and -0.3 * line.height < gap < 1.2 * line.height \
                    and not (_CLOCK.fullmatch(line.text) or _CLOCK.fullmatch(other.text)):
                other.text += (" " if gap > 0.3 * line.height else "") + line.text
                other.right, other.bottom = line.right, max(line.bottom, other.bottom)
                other.score = min(line.score, other.score)
                break
        else:
            out.append(line)
    return out


# ---------------------------------------------------------------- 轉帳截圖

_SLIP_WORDS = ("轉帳", "匯款", "轉出", "轉入", "交易時間", "交易日期", "交易序號", "手續費", "轉帳金額", "交易結果")
_FAIL = re.compile(r"失敗|未完成|取消交易|餘額不足|預約(?:轉帳|成功)|處理中")
_AMOUNT = re.compile(r"(?:nt\$?|twd|\$)\s*([\d,]+(?:\.\d+)?)|([\d,]+(?:\.00)?)\s*元")


def looks_like_slip(lines: list[Line]) -> bool:
    body = "".join(T.normalize(x.text) for x in lines)
    return sum(word in body for word in _SLIP_WORDS) >= 3


def _value(lines: list[Line], *labels: str, avoid: str = "") -> str:
    """找標題右邊的內容；沒有就找正下方。"""
    for label in labels:
        for line in lines:
            body = T.normalize(line.text).replace(" ", "")
            if label not in body or (avoid and avoid in body):
                continue
            rest = body.split(label, 1)[1].lstrip(":")
            if re.search(r"\d", rest):
                return rest
            beside = [x for x in lines if x is not line and x.left >= line.right - line.height
                      and abs((x.top + x.bottom) - (line.top + line.bottom)) < 1.1 * line.height]
            if beside:
                return T.normalize(" ".join(x.text for x in sorted(beside, key=lambda x: x.left)))
            below = [x for x in lines if 0 <= x.top - line.bottom < 1.6 * line.height
                     and x.left < line.right and x.right > line.left]
            if below:
                return T.normalize(min(below, key=lambda x: x.top).text)
    return ""


def _tail(value: str) -> str:
    """帳號可能是完整的，也可能被銀行遮成 ****24680。只有看得到五位數才算。"""
    value = re.sub(r"\(\d{3}\)|^\d{3}\s*-\s*(?=\d{6})", "", value)
    match = re.search(r"(\d{5})\D*$", re.sub(r"(?<=\d)[\s-]+(?=\d)", "", value))
    return match.group(1) if match else ""


def read_slip(lines: list[Line]) -> Slip:
    body = "\n".join(T.normalize(x.text) for x in lines)
    slip = Slip(failed=bool(_FAIL.search(body)))
    amount = _value(lines, "轉帳金額", "匯款金額", "交易金額", "轉出金額", "付款金額", "金額")
    numbers = re.findall(r"\d[\d,]*", amount)
    if numbers:
        slip.amount = int(numbers[0].replace(",", ""))
    else:  # 有些 App 只用大字顯示金額，沒有標題；取第一個不是 0 的
        found = [int((a or b).replace(",", "").split(".")[0]) for a, b in _AMOUNT.findall(body) if (a or b).strip(",")]
        slip.amount = next((n for n in found if n), 0)
    slip.last5 = _tail(_value(lines, "轉出帳號", "轉出帳戶", "付款帳號", "扣款帳號", "匯款帳號"))
    slip.to_last5 = _tail(_value(lines, "轉入帳號", "轉入帳戶", "收款帳號", "收款帳戶", "存入帳號"))
    slip.day = parse_date(_value(lines, "交易時間", "交易日期", "轉帳時間", "轉帳日期", "日期", "時間")) or ""
    slip.serial = T.digits(_value(lines, "交易序號", "交易編號", "序號"))[:30]
    return slip


# ---------------------------------------------------------------- 對話截圖

_CLOCK = re.compile(r"(?:已讀\s*\d*\s*)?(?:上午|下午|凌晨|早上|中午|晚上|am|pm)?\s*\d{1,2}[:.]\d{2}\s*(?:am|pm)?", re.I)
_NOISE = re.compile(r"已讀(?:\s*\d+)?|今天|昨天|\d{4}[./年]\d{1,2}[./月]\d{1,2}日?.{0,5}|輸入訊息|aa|[+>＜<=≡]", re.I)


def read_chat(lines: list[Line], width: float = 0) -> list[RawMessage]:
    """左邊的泡泡是客人、右邊是自己。同一位客人連續講的話合併成一則。

    名字在泡泡上方、對齊泡泡的邊，所以會比泡泡裡的字更靠左。
    """
    body = [x for x in lines if not _CLOCK.fullmatch(x.text) and not _NOISE.fullmatch(x.text)]
    if not body:
        return []
    width = width or max(x.right for x in lines)
    size = sorted(x.height for x in body)[len(body) // 2]

    def is_name(i: int) -> bool:
        if i + 1 >= len(body):
            return False
        line, below = body[i], body[i + 1]
        return (len(line.text) <= 14 and 0.35 * size < below.left - line.left < 2 * size
                and -0.3 * size < below.top - line.bottom < 1.6 * size)

    names = {i for i in range(len(body)) if is_name(i)}
    spoken = [x for i, x in enumerate(body) if i not in names]
    left = min(x.left for x in spoken)
    groups: list[RawMessage] = []
    sender, talking, before = "", False, None
    for i, line in enumerate(body):
        if i in names:
            talking = talking and line.text == sender
            sender, before = line.text, None
        elif line.left - left > 1.5 * size:
            talking, before = False, None  # 自己講的
        else:
            if not talking:
                groups.append(RawMessage(sender, line.text))
            else:  # 句子太長被泡泡折行時要接回去，否則「39」和「號」會斷開
                wrapped = before is not None and line.top - before.bottom < 0.7 * size and (
                    before.right >= 0.66 * width or re.match(r"[號樓巷弄段之]", line.text))
                groups[-1].text += ("" if wrapped else "\n") + line.text
            talking, before = True, line
    return groups


def read(jpeg: bytes) -> Picture:
    lines, width = recognize(jpeg)
    unsure = any(x.score < 0.75 for x in lines)
    if not lines:
        return Picture("empty")
    if looks_like_slip(lines):
        return Picture("slip", lines, slip=read_slip(lines), unsure=unsure)
    messages = [m for m in read_chat(lines, width) if len(re.sub(r"\W", "", m.text)) >= 2]  # 只有一個字的多半是圖案
    return Picture("chat", lines, messages, unsure=unsure)
