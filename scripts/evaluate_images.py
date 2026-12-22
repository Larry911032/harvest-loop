"""圖片評測：python scripts/evaluate_images.py [--verbose]

需要：pip install playwright && playwright install chromium，並安裝中文字型。
用瀏覽器畫出不同樣式的對話與轉帳畫面，再壓成低品質 JPEG（模擬通訊軟體壓縮），看讀出來跟原本一不一樣。

畫面是自己排版的，不是真的 LINE 或銀行 App 截圖，所以只能當作最低限度的檢查。
"""

from __future__ import annotations

import html
import io
import os
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from evaluate import TODAY, load, squash  # noqa: E402

from harvestloop import vision  # noqa: E402
from harvestloop.parser import parse  # noqa: E402

THEMES = [("#8cabd9", "#111", "#fff", "#8de055"), ("#1b1b1b", "#eee", "#333", "#3f7d2b"), ("#ffffff", "#111", "#e9e9eb", "#cfe3ff")]


def chat_page(name: str, body: str, theme: tuple, size: int) -> str:
    back, ink, bubble, mine = theme
    return f"""<meta charset=utf8><style>body{{margin:0;padding:10px 0;width:390px;background:{back};color:{ink};
    font:{size}px 'Noto Sans CJK TC','Microsoft JhengHei',sans-serif}} .r{{display:flex;align-items:flex-end;padding:6px 8px;gap:6px}}
    i{{width:34px;height:34px;border-radius:50%;background:#aaa;align-self:flex-start;flex:none}} small{{font-size:12px}}
    p{{margin:2px 0;background:{bubble};border-radius:14px;padding:8px 12px;max-width:245px;white-space:pre-wrap;overflow-wrap:anywhere}}
    em{{font:11px sans-serif;opacity:.7;flex:none}} .m{{justify-content:flex-end}} .m p{{background:{mine}}}</style>
    <div class=r><i></i><div><small>{html.escape(name)}</small><p>{html.escape(body)}</p></div><em>下午2:05</em></div>
    <div class="r m"><em>下午2:09</em><p>好的 我看一下</p></div>"""


def slip_page(rows: list[tuple[str, str]], title: str, style: int) -> str:
    inner = "".join(f"<div><span>{a}</span><b>{b}</b></div>" for a, b in rows)
    way = "display:block" if style == 1 else "display:flex;justify-content:space-between"
    return f"""<meta charset=utf8><style>body{{margin:0;width:390px;background:{('#f4f4f4', '#fff', '#16202c')[style]};
    color:{('#111', '#111', '#eee')[style]};font:16px 'Noto Sans CJK TC','Microsoft JhengHei',sans-serif}} h2{{text-align:center;margin:0;padding:26px 0 8px}}
    .c{{margin:14px;padding:6px 16px;border-radius:12px;background:{('#fff', '#f7f7f7', '#22303f')[style]}}}
    .c div{{{way};padding:10px 0}} span{{opacity:.65}} b{{display:{'block' if style == 1 else 'inline'}}}</style><h2>{title}</h2><div class=c>{inner}</div>"""


def random_slip(rng: random.Random) -> tuple[str, dict]:
    amount, last5, mine = rng.choice([600, 900, 1950, 2700, 12800]) + rng.randrange(0, 50) * 10, f"{rng.randrange(10**5):05d}", "78900"
    day, serial = rng.randrange(1, 28), f"{rng.randrange(10**9, 10**10)}"
    source = rng.choice([f"****-****-{last5}", f"00123456{last5}", f"(999) 0012-345-{last5}"])
    date = rng.choice([f"2026/12/{day:02d} 14:31:08", f"115/12/{day:02d}", f"2026-12-{day:02d} 09:12"])
    rows = [(rng.choice(["轉帳金額", "交易金額"]), rng.choice([f"NT$ {amount:,}", f"{amount:,} 元", f"TWD {amount:,}.00"])),
            (rng.choice(["轉出帳號", "扣款帳號"]), source), (rng.choice(["轉入帳號", "收款帳號"]), f"000123456{mine}"),
            (rng.choice(["交易時間", "交易日期"]), date), ("手續費", "NT$ 0"), ("交易序號", serial)]
    first, rest = rows[:1], rows[1:]
    rng.shuffle(rest)
    want = {"amount": amount, "last5": last5, "to_last5": mine, "day": f"2026-12-{day:02d}"}
    return slip_page(first + rest, rng.choice(["轉帳成功", "交易結果：成功", "匯款完成"]), rng.randrange(3)), want


def main() -> None:
    from PIL import Image
    from playwright.sync_api import sync_playwright
    rng, verbose = random.Random(2026), "--verbose" in sys.argv
    cases = [(c, cats[c["catalog"]]) for split in ("dev", "round1", "round2") for cats, rows in [load(split)]
             for c in rows if c["intent"] == "order"]
    count = {"對話": 0, "切對": 0, "品項同": 0, "電話同": 0, "地址同": 0, "姓名同": 0, "全同": 0, "轉帳": 0, "金額對": 0, "後五碼對": 0, "收款帳號對": 0, "日期對": 0, "全對": 0}
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv("CHROME_PATH") or None)

        def shoot(page_html: str) -> bytes:
            page = browser.new_context(viewport={"width": 390, "height": 200}, device_scale_factor=rng.choice([1.5, 2, 3])).new_page()
            page.set_content(page_html)
            raw = Image.open(io.BytesIO(page.screenshot(full_page=True))).convert("RGB")
            page.context.close()
            out = io.BytesIO()
            raw.save(out, "JPEG", quality=rng.choice([50, 65, 80]))
            return vision.clean(out.getvalue())[0]

        for case, catalog in cases:
            count["對話"] += 1
            picture = vision.read(shoot(chat_page("小美", case["text"], rng.choice(THEMES), rng.choice([15, 16, 18]))))
            seen = "\n".join(m.text for m in picture.messages)
            a, b = (parse(t, catalog, "小美", TODAY) for t in (case["text"], seen))
            right = {"切對": len(picture.messages) == 1, "品項同": a.items == b.items, "電話同": a.phone == b.phone,
                     "地址同": squash(a.address) == squash(b.address), "姓名同": a.name == b.name}
            for key, ok in right.items():
                count[key] += ok
            same = all(right.values())
            count["全同"] += same
            if verbose and not same:
                print(f"對話 {case['id']} {[k for k, ok in right.items() if not ok]} {[m.text for m in picture.messages]}")
        for _ in range(60):
            page_html, want = random_slip(rng)
            count["轉帳"] += 1
            slip = vision.read(shoot(page_html)).slip
            right = {k: bool(slip) and getattr(slip, k) == v for k, v in want.items()}
            for name, key in (("金額對", "amount"), ("後五碼對", "last5"), ("收款帳號對", "to_last5"), ("日期對", "day")):
                count[name] += right[key]
            count["全對"] += all(right.values())
            if verbose and not all(right.values()):
                print(f"轉帳 {want}\n  → {slip}")
    print("　".join(f"{k} {v}" for k, v in count.items()))


if __name__ == "__main__":
    main()
