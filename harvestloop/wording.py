"""給客人的訊息。系統只負責寫好，由賣家自己貼到 LINE 送出。

刻意不自動發送：不花 LINE 訊息費，也不會半夜誤催客人。
"""

from __future__ import annotations

from . import text as T


def confirmed(shop: dict, order: dict, link: str) -> str:
    lines = "、".join(f"{line['name']}×{line['qty']}" for line in order["lines"])
    extra = "，".join(x for x in (order["keep"], T.day_label(order)) if x)  # 讓客人自己也核對一次
    return (f"{order['name']}您好，訂單 {order['code']} 已成立：{lines}，{extra + '，' if extra else ''}"
            f"含運共 {order['total']:,} 元。\n匯款帳號：{shop['bank_name']} {shop['bank_account']}\n"
            f"匯款後請點這裡填後五碼，也可以看訂單進度：\n{link}")


def reminder(order: dict, link: str) -> str:
    return (f"{order['name']}您好，跟您確認訂單 {order['code']}，還有 {order['due']:,} 元還沒對到款項。\n"
            f"如果已經匯了，麻煩點這裡填一下帳號後五碼：\n{link}\n還沒匯也沒關係，要取消跟我說一聲就好。")


def shipped(order: dict) -> str:
    number = f"，單號 {order['tracking']}" if order["tracking"] else ""
    return f"{order['name']}您好，訂單 {order['code']} 已經出貨囉{number}。收到後有任何問題都可以跟我說。"


def rebuy(shop: dict, name: str, link: str) -> str:
    return (f"{name}您好，我是{shop['name']}。新的一批準備好了，您是老客人，先跟您說。\n"
            f"想訂的話點這裡，資料都幫您留著，選數量就好：\n{link}\n不想再收到通知，頁面最下面可以取消。")
