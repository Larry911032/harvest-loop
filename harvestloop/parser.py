"""規則式解析器：把一則 LINE 私訊拆成訂單欄位。

設計原則只有一條：**沒把握就說沒把握**。
解析錯不可怕，可怕的是錯了又沒有標出來，賣家照著出貨。
所以每個「猜」的動作都會留下一個 flag，畫面上會提醒賣家看。

不需要網路、不花錢，也是雲端 AI 掛掉時的備援。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import text as T

NUM = rf"(?:\d{{1,4}}|[{T.CN_NUM}]{{1,3}})"
UNIT = "盒|箱|份|包|袋|組|罐|瓶|個|條|串|籃|件|顆|粒|斤|台"

CITY = ("台北|新北|桃園|台中|台南|高雄|基隆|新竹|嘉義|苗栗|彰化|南投|雲林|屏東|宜蘭|花蓮|台東|"
        "澎湖|金門|連江")
SURNAMES = ("陳林黃張李王吳劉蔡楊許鄭謝郭洪曾邱廖賴周徐蘇葉莊呂江何蕭羅高潘簡朱鍾彭游詹胡施沈余趙盧"
            "梁顏柯孫魏翁戴范宋方鄧杜傅侯曹薛丁卓馬阮董唐溫藍蔣石古紀姚連馮歐程湯田康姜汪白鄒尤巫"
            "鐘黎涂龔嚴韓袁金童陸夏柳凃邵錢伍倪溪于譚駱熊任甘秦顧毛章史官萬俞雷粘池包")
SURNAME = rf"(?:歐陽|張簡|范姜|司馬|上官|[{SURNAMES}])"

PHONE_RE = re.compile(r"(?<!\d)(?:\+?886[-\s]?9|09)\d{2}[-\s]?\d{3}[-\s]?\d{3}(?!\d)"
                      r"|(?<!\d)\(?0[2-8]\d?\)?[-\s]?\d{3,4}[-\s]?\d{4}(?!\d)")
LAST5_RE = re.compile(r"(?:(?:後|末|尾)\s*(?:五|5)\s*(?:碼|位)?|末碼)\D{0,6}(\d{5})(?!\d)"
                      r"|(?<!\d)(\d{5})\s*(?:已匯|匯了|轉了|已轉|匯款了)")
STREET = (r"[^\n,;。!?]{0,24}?\d+(?:\s*(?:-|之)\s*\d+)?\s*號(?:\s*之\s*\d+)?"
          r"(?:\s*(?:\d+|[一二三四五六七八九十]+)\s*(?:樓|f)(?:\s*(?:之|-)\s*\d+)?)?(?:\s*\w?\d*室)?")
ADDRESS_RE = re.compile(
    rf"(?:(?<!\d)\d{{3}}(?:\d{{2,3}})?\s*)?(?:{CITY})(?:縣|市)?\s*{STREET}"
    rf"|(?!.{{1,2}}(?:{CITY}))[^\W\da-z寄送到址在往給]{{2,3}}(?:鄉|鎮|市|區){STREET}")
STORE_RE = re.compile(r"(?:7-?11|小7|統一超商|全家|萊爾富|ok超商)\s*[\u4e00-\u9fff]{1,8}?(?:門市|店)")
PICKUP_RE = re.compile(r"自取|自己(?:去|過去)?拿|現場拿|過去拿|去你(?:們)?那(?:邊|裡)?拿")

NAME_LABEL_RE = re.compile(
    rf"(?:收件人?|姓名|名字|寄給|收貨人)\s*[:是]?\s*({SURNAME}[\u4e00-\u9fff]{{1,3}}?)(?=$|[\s,，.。:;0-9(]|電話|手機|地址)")
NAME_SELF_RE = re.compile(rf"(?:我是|我叫|這邊是)\s*({SURNAME}(?:小姐|先生|太太|媽媽|[\u4e00-\u9fff]{{1,2}}))")
NAME_LINE_RE = re.compile(rf"(?:^|[\n,\s])({SURNAME}(?:小姐|先生|太太|[\u4e00-\u9fff]{{1,2}}))(?=\s*(?:$|[\n,\s:]|\u2400))")

# 剛好用姓氏開頭的常用詞，不是人名
NOT_NAME_RE = re.compile(r"謝謝|感謝|方便|馬上|高興|何時|連絡|連同|白天|金額|程度|石頭|江湖|溫度|紀錄|史上|毛重|于是|萬一"
                         r"|夏天|顏色|余額|姓|包裝|池上")

CANCEL_RE = re.compile(r"取消|退訂|不要了|先不訂|不訂了")
WANT_RE = re.compile(r"要|訂|買|留|來|給我")
STOCK_RE = re.compile(r"還有|有嗎|剩")
CHANGE_RE = re.compile(r"改成|改為|改地址|更改|可以改|能改|幫我改|改到|寫錯了|想改|要改|換成|加訂|多加")
FIX_RE = re.compile(r"不對|更正|打錯|說錯|應該是|寫錯")
PAID_RE = re.compile(r"已匯|匯好|匯過去|轉過去|匯款了|匯了|轉帳了|轉好|轉了|已轉|付款了|付好了|已付")
ASK_RE = re.compile(r"[?]|嗎|請問|想問|多少|怎麼(?:訂|買|賣)|還有沒有|有沒有|幾號出|什麼時候|何時|運費")
COMPLAINT_RE = re.compile(r"爛|壞掉|壞了|瑕疵|破掉|破了|少寄|寄錯|漏寄|發霉|退錢|退款")
HAGGLE_RE = re.compile(r"算我|便宜|打折|折扣|優惠|免運|湊整|去尾")
LATER_RE = re.compile(r"老樣子|跟上次一樣|一樣的|照舊|同上次|上次那")

WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


@dataclass(frozen=True)
class Product:
    id: int
    name: str
    price: int
    aliases: tuple[str, ...] = ()
    unit: str = "盒"
    stock: int | None = None
    max_qty: int = 20


@dataclass
class Flag:
    """level='check' 要看一眼；level='block' 沒處理好不能成立訂單。"""

    code: str
    text: str
    level: str = "check"


@dataclass
class Extraction:
    intent: str = "other"  # order / payment / change / cancel / question / other
    items: dict[int, int] = field(default_factory=dict)  # 商品 id → 數量
    name: str = ""
    phone: str = ""
    address: str = ""
    delivery: str = "home"  # home / pickup
    last5: str = ""
    ship_date: str = ""  # YYYY-MM-DD
    date_is: str = ""  # 上面那天是「寄」出還是「到」貨；沒講清楚就留空白
    keep: str = ""  # 冷藏 / 冷凍 / 常溫；沒講或沒把握就留空白
    note: str = ""
    flags: list[Flag] = field(default_factory=list)
    parser: str = "rule"
    unclear: list[tuple[tuple[int, ...], int | None]] = field(default_factory=list)  # 沒講清楚的：(可能的商品, 數量)
    unknown: list[tuple[str, int]] = field(default_factory=list)  # 不認識的講法：(「大盒」, 3)

    def flag(self, code: str, text: str, level: str = "check") -> None:
        if all(f.code != code or f.text != text for f in self.flags):
            self.flags.append(Flag(code, text, level))


# ---------------------------------------------------------------- 訊息切割

_LINE_ROW = re.compile(r"^(?:(上午|下午|凌晨|早上|中午|晚上)\s*)?(\d{1,2}:\d{2})(?:\t|\s+)([^\t\n]{1,20}?)(?:\t|\s+)(.+)$")
_TAB_ROW = re.compile(r"^(上午|下午|凌晨|早上|中午|晚上)?\s*(\d{1,2}:\d{2})\t([^\t\n]{1,30})\t(.+)$")
_LINE_DAY = re.compile(r"^\d{4}[./-]\d{1,2}[./-]\d{1,2}.{0,8}$")


@dataclass
class RawMessage:
    sender: str
    text: str
    stamp: str = ""  # 對話裡的日期時間，用來判斷同一則有沒有貼過


def split_messages(blob: str) -> list[RawMessage]:
    """支援兩種貼法：LINE 匯出／複製的對話（有時間和名字），或直接貼文字、用空白行隔開。

    對話格式裡，同一個人連續講的話會合併成一則，因為大家習慣把一張單拆成好幾句傳。
    """
    lines = (blob or "").replace("\r\n", "\n").split("\n")
    rows = [_TAB_ROW.match(line.strip("\ufeff ")) or _LINE_ROW.match(line.strip("\ufeff ")) for line in lines]
    if not any(rows):
        parts = re.split(r"\n\s*(?:\n|-{3,}\s*\n)", (blob or "").strip())
        return [RawMessage("", p.strip()) for p in parts if p.strip()]

    out: list[RawMessage] = []
    day = ""
    for line, row in zip(lines, rows):
        line = line.strip("\ufeff ")
        if _LINE_DAY.match(line):
            day = re.sub(r"\s.*", "", line)
        elif row:
            sender, body = row.group(3).strip(), row.group(4).strip()
            if out and out[-1].sender == sender and out[-1].stamp.startswith(day):
                out[-1].text += "\n" + body
            else:
                out.append(RawMessage(sender, body, f"{day} {row.group(1) or ''}{row.group(2)}"))
        elif line and out:
            out[-1].text += "\n" + line  # 多行訊息的後半段
    return out


# ---------------------------------------------------------------- 欄位

def _blank(body: str, start: int, end: int) -> str:
    """把已經用掉的片段換成佔位符，長度不變，避免地址的「二段5號」被當成數量。"""
    return body[:start] + "\u2400" * (end - start) + body[end:]


def _take(pattern: re.Pattern, body: str) -> tuple[list[str], str]:
    found = []
    for match in list(pattern.finditer(body)):
        value = next((g for g in match.groups() if g), None) if pattern.groups else None
        found.append((value or match.group(0)).strip())
        body = _blank(body, *match.span())
    return found, body


# 截圖讀出來的字常常沒有空格，名字會黏在前後的字上。這兩種找法比較大膽，所以會多一個提醒。
NAME_TITLE_RE = re.compile(rf"({SURNAME}[\u4e00-\u9fff]{{0,2}}?(?:小姐|先生|太太|媽媽|同學|經理|老師|奶奶|爺爺|阿姨))")
NAME_STUCK_RE = re.compile(rf"\u2400\s*({SURNAME}[\u4e00-\u9fff]{{1,2}})(?=$|[\s,\u2400]|自取|自己)"
                           rf"|(?:[{UNIT}個的]|送禮用|謝謝|找)\s*({SURNAME}[\u4e00-\u9fff]{{2}})(?=\s*\u2400)")


def _guess_name(body: str) -> tuple[str, str]:
    for pattern in (NAME_TITLE_RE, NAME_STUCK_RE):
        for match in pattern.finditer(body):
            group = next(i for i, g in enumerate(match.groups(), 1) if g)
            if not NOT_NAME_RE.match(match.group(group)):
                return match.group(group), _blank(body, *match.span(group))
    return "", body


def _find_name(body: str) -> tuple[str, str]:
    for pattern in (NAME_LABEL_RE, NAME_SELF_RE, NAME_LINE_RE):
        for match in pattern.finditer(body):
            if not NOT_NAME_RE.match(match.group(1)):
                return match.group(1), _blank(body, *match.span(1))
    return "", body


_DAYS = (r"(?:(?:(?:下下|下|這|本)?(?:週|周|禮拜|星期)[一二三四五六日天]+"
         r"(?:[跟和、到或]?(?:週|周|禮拜|星期)?[一二三四五六日天])*)"
         r"|大後天|後天|明天|今天|週末|周末|假日|平日|\d{1,2}\s*(?:/|月)\s*\d{1,2}(?:日|號)?)")
_CANNOT = (r"(?:不在|沒在|沒人|不能收|無法收|不方便|沒空|不收"
           r"|(?:不要|別|不用|不能|不可以?|勿)\s*(?:寄|送|到|出貨))")
AVOID_RE = re.compile(rf"(?:不要|別|不能|不可以?)\s*(?:在)?\s*{_DAYS}\s*(?:寄|送|到)?"
                      rf"|{_DAYS}[^\n\u2400,;。!?]{{0,6}}?{_CANNOT}(?:家)?(?:\s*{_CANNOT})*")
COD_RE = re.compile(r"貨到(?:付|收|再|才)|(?<!收)到付(?!款)|收到(?:東西|貨|水果)?(?:後|再|才)+(?:付|匯|轉|給錢)|代收貨款|貨到")
_SENDER_RE = re.compile(r"寄件(?:人|者)|送禮人|付款人|訂購(?:人|者)")
_RECEIVER_RE = re.compile(r"收件(?:人|者)?|收貨人")


def _split_gift(body: str) -> tuple[str, str]:
    """送禮時有兩個人：付錢的和收貨的。把寄件人的電話地址先拿開，才不會寄到付錢的人家裡。

    回傳（寄件人那段原文, 拿掉寄件人聯絡資料後的內容）。沒有同時寫兩個人就原樣退回。
    """
    sender, receiver = _SENDER_RE.search(body), _RECEIVER_RE.search(body)
    if not sender or not receiver or re.match(r"\s*[:是]?\s*同", body[receiver.end():]):
        return "", body
    if sender.start() < receiver.start():
        end = receiver.start()
    else:
        line = body.find("\n", sender.end())
        end = line if line >= 0 else len(body)
    part = body[sender.start():end]
    hidden = part
    for pattern in (PHONE_RE, ADDRESS_RE):
        hidden = pattern.sub(lambda m: "\u2400" * len(m.group(0)), hidden)
    name = re.match(rf"(?:{_SENDER_RE.pattern})\s*[:是]?\s*{SURNAME}(?:小姐|先生|太太|[\u4e00-\u9fff]{{1,2}})?", hidden)
    if name:
        hidden = "\u2400" * name.end() + hidden[name.end():]
    who = [name.group(0) if name else sender.group(0)] + [T.format_phone(p) for p in PHONE_RE.findall(part)]
    return " ".join(who), body[:sender.start()] + hidden + body[end:]


KEEP_RE = re.compile(r"冷藏|冷凍|常溫")
KEEP_DOUBT_RE = re.compile(r"(?:不要|不用|不能|不可|別|免|不)\s*(?:用|寄)?\s*(?:冷藏|冷凍|常溫)"
                           r"|(?:冷藏|冷凍|常溫)\S{0,4}[嗎?]|還是\s*(?:冷藏|冷凍|常溫)")


def _find_keep(body: str, catalog: list[Product]) -> tuple[str, bool]:
    """回傳（怎麼保存, 是不是沒把握）。寄錯溫度東西會壞，所以只有講得很明白才採用。"""
    for pattern, _ in _alias_table(catalog):  # 「冷凍荔枝」是商品名稱，不是在說怎麼寄
        body = pattern.sub(" ", body)
    said = set(KEEP_RE.findall(body))
    if len(said) == 1 and not KEEP_DOUBT_RE.search(body):
        return said.pop(), False
    return "", bool(said)


_BETWEEN = r"^\s*(?:之?前|早上|上午|中午|下午|晚上|左右|當天|要|能|可以|再|幫我|就|用?冷藏|用?冷凍|用?常溫)*\s*"
_ARRIVE_AFTER = re.compile(_BETWEEN + r"(?:寄到|送到|到(?!\s*(?:週|周|禮拜|星期|\d))|收|拿|取(?!消)|用(?!黑|宅|冷|常))")
_SEND_AFTER = re.compile(_BETWEEN + r"(?:寄|出(?!門|國|差|去))")
_ARRIVE_BEFORE = re.compile(r"(?:到貨|收到|送達|寄到|送到)日?期?\s*[:是]?\s*$")
_SEND_BEFORE = re.compile(r"(?:寄出|出貨|寄送|寄)日?期?\s*[:是]?\s*$")


def _date_kind(before: str, after: str) -> str:
    """「12/25 寄」和「12/25 到」差一天，不能混在一起。"""
    if _ARRIVE_AFTER.search(after) or _ARRIVE_BEFORE.search(before):
        return "到"
    return "寄" if _SEND_AFTER.search(after) or _SEND_BEFORE.search(before) else ""


def _find_date(body: str, today: date) -> tuple[str, bool, str]:
    """回傳（日期, 是不是推算出來的, 剩下的文字）。"""
    match = re.search(r"(?<!\d)(1[0-2]|0?[1-9])\s*(?:/|月)\s*(3[01]|[12]\d|0?[1-9])(?:日|號)?(?!\d)", body)
    if match:
        month, day = int(match.group(1)), int(match.group(2))
        for year in (today.year, today.year + 1):
            try:
                guess = date(year, month, day)
            except ValueError:
                break
            if guess >= today:
                return guess.isoformat(), False, _blank(body, *match.span())
    match = re.search(r"大後天|後天|明天|今天", body)
    if match:
        days = {"今天": 0, "明天": 1, "後天": 2, "大後天": 3}[match.group(0)]
        return (today + timedelta(days=days)).isoformat(), True, _blank(body, *match.span())
    match = re.search(r"(下下|下|這|本)?(?:週|周|禮拜|星期)([一二三四五六日天])", body)
    if match:
        target = WEEKDAY[match.group(2)]
        if match.group(1) in ("下", "下下"):
            weeks = 1 if match.group(1) == "下" else 2
            guess = today - timedelta(days=today.weekday()) + timedelta(days=7 * weeks + target)
        else:
            guess = today + timedelta(days=(target - today.weekday()) % 7)
        return guess.isoformat(), True, _blank(body, *match.span())
    return "", False, body


# ---------------------------------------------------------------- 商品與數量

@dataclass
class _Hit:
    start: int
    end: int
    products: tuple[int, ...]
    qty: int | None = None


def _alias_table(catalog: list[Product]) -> list[tuple[re.Pattern, tuple[int, ...]]]:
    owners: dict[str, list[int]] = {}
    for product in catalog:
        for alias in {T.normalize(a).replace(" ", "") for a in (product.name, *product.aliases)}:
            if alias:
                owners.setdefault(alias, []).append(product.id)
    table = []
    for alias in sorted(owners, key=len, reverse=True):  # 長的先比，「巨峰5斤」優先於「巨峰」
        pattern = r"\s*".join(re.escape(ch) for ch in alias)
        if alias[0].isdigit():
            pattern = r"(?<!\d)" + pattern  # 「15斤」不能被當成「5斤」
        table.append((re.compile(pattern), tuple(owners[alias])))
    return table


_AFTER = re.compile(rf"^(?:\s*(?:禮盒裝|禮盒|盒裝|裝|的|那種|葡萄|規格))*\s*[:,]?\s*(?:幫我|我)?(?:要|來|訂|共|總共)?\s*"
                    rf"(?:[x*×+]\s*({NUM})\s*(?:{UNIT})?|({NUM})\s*(?:{UNIT}))")
_AFTER_BARE = re.compile(rf"^\s*(?:禮盒裝|禮盒|盒裝|裝)?\s*[:]?\s*({NUM})(?=$|[\s,;、。\u2400])")
_BEFORE = re.compile(rf"({NUM})\s*(?:大|小)?(?:{UNIT})\s*(?:的)?\s*$")
_AMOUNT = re.compile(rf"({NUM})\s*(?:盒|箱|份|包|袋|組|罐|瓶|籃)")
_EACH = re.compile(rf"(?:各|都)\s*(?:要|來|訂)?\s*({NUM})\s*(?:{UNIT})?")
_NOT = re.compile(r"(?:不要|不用|不是|別|沒有要)\s*(?:那個)?\s*$")
_NOT_AFTER = re.compile(r"\s*(?:的)?\s*(?:就)?(?:先)?(?:不要|不用)(?![太再])")  # 「抹茶不要」，但「5斤的不要太熟」不算


def _find_items(body: str, catalog: list[Product], out: Extraction) -> None:
    hits: list[_Hit] = []
    masked = body
    for pattern, owners in _alias_table(catalog):
        for match in list(pattern.finditer(masked)):
            masked = _blank(masked, *match.span())
            if not _NOT.search(body[:match.start()]) and not _NOT_AFTER.match(body[match.end():]):
                hits.append(_Hit(match.start(), match.end(), owners))
    hits.sort(key=lambda h: h.start)

    # 同一個商品的名字和規格可能分開講（「巨峰要 5斤的」），相鄰且有交集就合併成更精確的那個
    merged: list[_Hit] = []
    for hit in hits:
        if merged:
            last = merged[-1]
            common = tuple(p for p in last.products if p in hit.products)
            gap = masked[last.end:hit.start]
            if common and len(common) < max(len(last.products), len(hit.products)) \
                    and re.fullmatch(r"[\s葡萄禮盒裝的要訂買那個]*", gap):
                merged[-1] = _Hit(last.start, hit.end, common)
                continue
        merged.append(hit)
    hits = merged

    used: set[tuple[int, int]] = set()  # 同一個數字只能算一次
    for match in re.finditer(rf"各\s*({NUM})\s*(?:{UNIT})\s*(?:的)?", masked):  # 「各兩包原味和抹茶」
        clause = re.match(r"[^\n,;。]*", masked[match.end():]).end() + match.end()
        group = [h for h in hits if match.end() <= h.start < clause]
        if group and group[0].start == match.end():
            for hit in group:
                hit.qty = T.cn_to_int(match.group(1))
            used.add(match.span(1))
    # 「兩盒三斤一盒五斤」：每個商品前面都緊貼著數量，就全部用前面的，不要錯抓到下一個商品的
    fronts = [_BEFORE.search(masked[(hits[i - 1].end if i else 0):h.start]) for i, h in enumerate(hits)]
    if hits and all(fronts):
        for i, (hit, front) in enumerate(zip(hits, fronts)):
            begin = hits[i - 1].end if i else 0
            hit.qty = T.cn_to_int(front.group(1))
            used.add((begin + front.start(1), begin + front.end(1)))
    for i, hit in enumerate(hits):
        if hit.qty is not None:
            continue
        stop = hits[i + 1].start if i + 1 < len(hits) else len(masked)
        after = masked[hit.end:stop]
        match = _AFTER.match(after) or _AFTER_BARE.match(after)
        if match:
            group = next(k for k, g in enumerate(match.groups(), 1) if g)
            span = (hit.end + match.start(group), hit.end + match.end(group))
            hit.qty = T.cn_to_int(match.group(group))
            used.add(span)
    for i, hit in enumerate(hits):
        if hit.qty is None:
            begin = hits[i - 1].end if i else 0
            match = _BEFORE.search(masked[begin:hit.start])
            if match:
                span = (begin + match.start(1), begin + match.end(1))
                if span not in used:
                    hit.qty = T.cn_to_int(match.group(1))
                    used.add(span)
    # 名稱和數量中間隔了幾個字（「五斤的先給我五盒」）：同一句裡只有一個數量時才敢採用
    for i, hit in enumerate(hits):
        if hit.qty is None:
            stop = hits[i + 1].start if i + 1 < len(hits) else len(masked)
            clause = re.match(r"[^\n,;。!?\u2400]*", masked[hit.end:stop]).group(0)
            amounts = [m for m in _AMOUNT.finditer(clause)
                       if (hit.end + m.start(1), hit.end + m.end(1)) not in used
                       and not re.search(r"[各都]\s*(?:要)?\s*$", clause[:m.start()])]
            if len(amounts) == 1:
                hit.qty = T.cn_to_int(amounts[0].group(1))
                used.add((hit.end + amounts[0].start(1), hit.end + amounts[0].end(1)))
    for match in _EACH.finditer(masked):
        for hit in hits:
            if hit.qty is None and hit.end <= match.start() and "\n\n" not in masked[hit.end:match.start()]:
                hit.qty = T.cn_to_int(match.group(1))
        used.add(match.span(1))

    names = {p.id: p.name for p in catalog}
    explicit: dict[int, int] = {}
    missing: list[int] = []
    for hit in hits:
        if len(hit.products) > 1:
            options = "、".join(names[p] for p in hit.products)
            already = [p for p in hit.products if p in explicit or p in missing]
            if hit.qty is None and already:
                continue  # 前後文已經講清楚是哪一種
            out.unclear.append((hit.products, hit.qty))
            amount = f"（{hit.qty} 份）" if hit.qty else ""
            out.flag("ambiguous", f"客人沒講清楚是哪一種{amount}：{options}", "block")
        elif hit.qty is None:
            missing.append(hit.products[0])
        else:
            pid = hit.products[0]
            if pid in explicit:
                out.flag("repeated", f"「{names[pid]}」出現兩次數量，先加總，請確認")
            explicit[pid] = explicit.get(pid, 0) + hit.qty
    for pid in missing:
        if pid not in explicit:
            explicit[pid] = 1
            out.flag("no_qty", f"「{names[pid]}」沒寫數量，先當 1")
    out.items = {pid: qty for pid, qty in explicit.items() if qty > 0}

    # 還有「幾盒、幾箱」沒被用到，表示有東西沒看懂
    rest = [m for m in re.finditer(rf"({NUM})\s*(?:盒|箱|份|包|袋|組|罐|瓶|籃)", masked) if m.span(1) not in used]
    if rest:
        words = "、".join(m.group(0).strip() for m in rest)
        for m in rest:
            word, qty = _strange_word(masked, m.start(), m.end()), T.cn_to_int(m.group(1))
            if word and qty:
                out.unknown.append((word, qty))
        out.flag("leftover", f"還有沒對上商品的數量：{words}")


_FILLER = re.compile(r"^(?:老闆|我想|我要|我|幫我|幫|想要|想|要|訂|買|來|給我|留|然後|還有|另外|再|和|跟|加)+")
_COMMON = {"總共", "一共", "全部", "這次", "上次", "送禮", "一樣", "各", "都", "分", "先", "大概", "口味", "一人"}


def _strange_word(masked: str, start: int, end: int) -> str:
    """數量旁邊那個系統不認識的詞，例如「大盒的三盒」的「大盒」。用來學這家店客人的講法。"""
    before = re.search(r"([\u4e00-\u9fffa-z]{1,12})\s*[:x*×+]?\s*$", masked[:start])
    after = re.match(r"\s*(?:的)?\s*([\u4e00-\u9fffa-z]{2,6})", masked[end:])
    for found in (before, after):
        if found:
            word = _FILLER.sub("", found.group(1))
            word = word[:-1] if len(word) > 2 and word.endswith("的") else word
            word = re.sub(r"(?:要|來|訂|共)$", "", word)
            if 2 <= len(word) <= 6 and word not in _COMMON:
                return word
    return ""


# ---------------------------------------------------------------- 主程式

def redact(message: str) -> str:
    """送雲端 AI 之前先遮掉個資。AI 只需要看「買什麼、幾份」，不需要知道客人住哪。"""
    body = T.normalize(message)
    for pattern, label in ((LAST5_RE, "[帳號]"), (PHONE_RE, "[電話]"), (ADDRESS_RE, "[地址]")):
        body = pattern.sub(label, body)
    name, _ = _find_name(body)
    return body.replace(name, "[姓名]") if name else body


def parse(message: str, catalog: list[Product], sender: str = "", today: date | None = None) -> Extraction:
    today = today or date.today()
    out = Extraction()
    body = T.normalize(message)

    gift, body = _split_gift(body)
    last5, body = _take(LAST5_RE, body)
    out.last5 = last5[-1] if last5 else ""
    phones, body = _take(PHONE_RE, body)  # 先抓電話，郵遞區號才不會吃到電話尾碼
    addresses, body = _take(ADDRESS_RE, body)
    stores, body = _take(STORE_RE, body)
    if PICKUP_RE.search(body):
        out.delivery = "pickup"
    out.address = (addresses + stores + [""])[0]
    out.phone = T.format_phone(phones[0]) if phones else ""
    wishes: list[str] = []  # 看到了但系統不會自動處理的要求，寫進備註，一路帶到包貨
    if gift:
        wishes.append(gift)
        out.flag("gift", "這張是送人的，請核對收件人的電話和地址")
    out.name, body = _find_name(body)
    if len({T.digits(p) for p in phones}) > 1 or len(set(addresses + stores)) > 1:
        places = list(dict.fromkeys(addresses + stores))
        if len(places) > 1:
            out.flag("multi_recipient", "要寄到兩個以上的地方，請拆成兩張單", "block")
            wishes.append("還有另一個地址：" + "、".join(places[1:]))
        else:
            out.flag("multi_recipient", "看到不只一組電話，請確認要用哪一個")
    if not out.name:
        out.name, body = _guess_name(body)
        if out.name:
            out.flag("guessed_name", f"把「{out.name}」當成收件人，請確認")
    if not out.name and sender:
        out.name = sender
        out.flag("name_from_sender", f"沒寫收件人，先用 LINE 名稱「{sender}」")

    away = [m.group(0).strip() for m in AVOID_RE.finditer(body)]
    if away:  # 「禮拜六不要寄」不能當成要在禮拜六寄
        body = AVOID_RE.sub(lambda m: "\u2400" * len(m.group(0)), body)
        wishes += away
        out.flag("avoid", "有講哪天不方便：" + "、".join(away))
    if COD_RE.search(body):
        wishes.append("客人說要貨到付款")
        out.flag("cod", "客人說要貨到付款，請先跟他講好怎麼付")
    before = body
    out.ship_date, guessed, body = _find_date(body, today)
    if out.ship_date:
        start = next(i for i, (a, b) in enumerate(zip(before, body)) if a != b)
        end = max(i for i, (a, b) in enumerate(zip(before, body)) if a != b) + 1
        out.date_is = _date_kind(before[:start], before[end:])
        if guessed:
            out.flag("relative_date", f"日期是從口語推算的：{T.day(out.ship_date)}")
        if not out.date_is:
            out.flag("date_kind", f"客人說 {T.day(out.ship_date)}，沒說是寄出還是收到")
    out.keep, unsure = _find_keep(body, catalog)
    if unsure:
        out.flag("keep", "客人有講到冷藏、冷凍，但看不出要哪一種")

    _find_items(body, catalog, out)

    explicit_qty = bool(out.items) and not any(f.code == "no_qty" for f in out.flags)
    contact = bool(out.phone or out.address)
    unclear_item = any(f.code in ("ambiguous", "leftover") for f in out.flags)
    unclear_qty = any(f.code == "leftover" or (f.code == "ambiguous" and " 份）" in f.text) for f in out.flags)
    full_order = bool(out.items) and bool(out.phone) and (bool(out.address) or out.delivery == "pickup")
    if COMPLAINT_RE.search(body) and not full_order:
        out.intent = "other"
        out.flag("complaint", "可能是客訴，請優先回覆")
    elif CANCEL_RE.search(body):
        out.intent = "cancel"
    elif CHANGE_RE.search(body) and not full_order:
        out.intent = "change"
    elif (PAID_RE.search(body) or out.last5) and not (out.items and contact):
        out.intent = "payment"
    elif ASK_RE.search(body) and not contact and not (
            explicit_qty and WANT_RE.search(body) and not STOCK_RE.search(body)):
        out.intent = "question"
    elif not out.items and re.search(rf"(?:全部|每種|口味)\S{{0,4}}各\s*{NUM}", body):
        out.intent = "order"
        out.flag("everything", "客人說每種都要，請自己勾選品項", "block")
    elif out.items or contact or LATER_RE.search(body) or unclear_qty or (unclear_item and WANT_RE.search(body)):
        out.intent = "order"

    if out.intent == "payment" and not out.last5:
        bare = re.findall(r"(?<!\d)\d{5}(?!\d|\s*元)", body)
        if len(bare) == 1:
            out.last5 = bare[0]
            out.flag("guessed_last5", f"把 {bare[0]} 當成帳號後五碼，請確認")
    if out.intent == "order":
        if LATER_RE.search(body):
            out.flag("same_as_before", "客人說跟上次一樣，請查他上次買什麼", "check" if out.items else "block")
        if CHANGE_RE.search(body):
            out.flag("mentions_change", "訊息提到要更改，請確認是新訂單還是改舊訂單")
        if FIX_RE.search(body):
            out.flag("self_correct", "客人中途有更正，請看原文確認數量")
        if HAGGLE_RE.search(body):
            out.flag("haggle", "客人提到優惠或免運，系統仍照定價計算")
        if ASK_RE.search(body):
            out.flag("also_asks", "訊息裡還有問題要回覆")
    note = re.search(r"(?:備註|附註|麻煩|拜託|請幫我|希望)\s*[:]?\s*([^\n\u2400]{2,40})", body)
    if note:
        wishes.insert(0, note.group(1).strip(" ,。"))
    out.note = "；".join(wishes)[:200]
    return out
