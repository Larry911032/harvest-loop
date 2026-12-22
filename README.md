# 收成 HarvestLoop

**把 LINE 私訊和截圖變成收得到的錢。** 給產地直送、手作和預購小賣家的收單、對帳、出貨、回購系統。

*Turns free-form LINE messages and screenshots into paid orders for small Taiwanese sellers: parse → confirm → reconcile bank transfers → ship → win the customer back. AI output is always a draft; only a human can make it an order.*

![完整跑一圈](docs/images/loop.gif)

## 解決什麼問題

小賣家的訂單長這樣：「老闆 五斤的給我三盒 送禮用」。接下來要抄進 Excel、傳帳號、等匯款、打開網銀比對後五碼、催沒付的人，最後才能包貨。

市面上的團購工具多半是抓「商品 +1」留言。這個專案處理的是沒有固定格式的私訊，以及收單之後最花時間的對帳。

## 特別的地方

- **抓假的轉帳截圖。** 截圖永遠不算收到錢。系統會讀出金額和帳號，跟銀行明細比對，發現沒進帳、匯到別人帳號、同一張重複使用，就警告先不要出貨。
- **看得懂截圖，而且照片不外流。** 對話截圖直接變成草稿，文字辨識在自己的主機上跑，不用付費。
- **認得老客人。** 「跟上次一樣」「巨峰兩盒」「寄老地方」，用他以前的訂單補上。
- **越用越懂這家店。** 同樣的講法改過兩次，就會問要不要記住。
- **哪個聊天軟體都能用。** Chrome 擴充功能可以選取文字或框選畫面，手機可以從相簿或聊天分享截圖。
- **錯誤率公開。** 考題、評測程式和失敗的例子都在這個 repo。

## 閉環

```mermaid
flowchart LR
    A[收單<br>貼上訊息變草稿] --> B[收款<br>匯入明細自動對帳]
    B --> C[出貨<br>只列已付款的單]
    C --> D[回購<br>老客人專屬連結]
    D --> A
    B -. 沒對到 .-> E[催款訊息]
    E -.-> B
```

平台自己的收入也是一個閉環：免費 30 張單 → 用完升級 → 匯款 → **同一套對帳引擎**自動開通 → 推薦朋友，兩邊各多 30 天。

客服也是：店家發問 → 自動查訂單和說明 → 沒把握就轉真人 → 回答存起來，下次自動回答 → 是程式問題就開 Issue → AI 開 PR → 人按合併 → 自動通知店家修好了。[流程與設定](docs/SUPPORT_LOOP.md)

## 測試結果

**對帳：批次模擬 200 個產季、15,352 張單**（[完整報告](docs/SIMULATION.md)）

| 檢查 | 結果 |
|---|---|
| 自動入帳記錯單 | 0 / 11,176 |
| 帳目不平、庫存對不上、重複匯入多算 | 0 |
| 自動處理的匯款 | 65%，其餘交給人確認 |

模擬會故意放入填錯後五碼、少匯運費、重複匯款、家人共用帳號等狀況。付款行為的比例是假設值，所以只能證明帳沒有記錯，不能拿來預測營收。

**判讀：兩次考試，題目都在凍結規則後才跑**（[方法與限制](docs/EVALUATION.md)）

| 第一次跑的成績 | 第一次考試 | 第二次考試 |
|---|---|---|
| 訂單每個欄位都對 | 23 / 32 | 16 / 27 |
| 沒有提醒、卻是錯的 | 0 / 15 | 1 / 11 |

每張單都要賣家確認，所以最在意的是第二列：錯了又沒有提醒。

**圖片：自己排版的模擬截圖，壓成低品質 JPEG**

| 檢查 | 結果 |
|---|---|
| 轉帳截圖的金額、兩個帳號、日期全對 | 60 / 60 |
| 對話截圖讀出來跟直接貼文字完全一樣 | 73 / 77（修正前 47 / 77） |

**自動測試 179 項**，包含同時搶最後庫存、跨店存取、跨站請求、惡意訊息，以及「把對帳引擎故意寫壞，模擬必須抓得到」。

## 三層把關

1. **只收看得懂的格式。** AI 只能回傳清單內的商品編號和數量，其他欄位一律忽略。
2. **系統自己檢查。** 金額由定價計算，並檢查庫存、聯絡資料和重複下單。
3. **賣家按確認。** 沒講清楚是哪種規格時，按鈕按不下去。

送給雲端 AI 之前會先遮掉姓名、電話、地址和帳號。AI 是選用的，沒有設定或服務中斷時，退回不需要網路的規則判讀。

## 執行

需要 Python 3.11 以上。Windows 可以直接點兩下 `start-demo.bat`，會自動安裝並打開示範店。

```bash
pip install -e ".[dev,image]"               # 不需要看圖的話，拿掉 image 會小很多
python -m harvestloop.demo                    # 建立示範資料，會印出帳號密碼
uvicorn harvestloop.app:app                   # 打開 http://localhost:8000
```

想要首頁出現「直接看示範店」，啟動前設定環境變數 `DEMO_MODE=1`。
進去後把 [`data/samples/line_chat.txt`](data/samples/line_chat.txt) 貼到「收單」，再把 [`data/samples/bank.csv`](data/samples/bank.csv) 匯入「收款」，就能看到自動對帳。同一個資料夾裡還有可以上傳的對話和轉帳截圖。

其他指令：

```bash
pytest                                        # 自動測試
python scripts/simulate.py --seasons 100      # 批次模擬
python scripts/evaluate.py round2 --verbose   # 判讀評測
python scripts/evaluate_support.py --verbose  # 客服評測
docker compose up                             # 用 Docker 執行
```

正式使用前請看 [`.env.example`](.env.example) 的設定，並用 `python -m harvestloop.manage` 建立站長帳號和備份。

## 畫面

| 收單 | 收款 |
|---|---|
| ![收單](docs/images/inbox.png) | ![收款](docs/images/money.png) |

| 客服 | Chrome 擴充功能 |
|---|---|
| ![客服](docs/images/help.png) | ![擴充功能](docs/images/extension.png) |

![手機畫面](docs/images/mobile.png)

## 目前的限制

- 還沒有真實店家使用，評測訊息、截圖和付款行為都是自己編的。
- 圖片沒有用真的 LINE 或銀行 App 截圖測過，手寫單也還沒測。
- Chrome 擴充功能和手機 App 還沒上架；AI 自動修正的流程還沒在 GitHub 上實際跑過。
- LINE 自動收訊息依官方文件實作，簽章用官方範例驗證過，但還沒接上真的官方帳號。
- 各家銀行的明細格式用關鍵字辨識，還沒有逐家測試。
- 沒有自助重設密碼，也不開發票。

更多設計說明在[架構文件](docs/ARCHITECTURE.md)，上架資料在 [`store/`](store/README.md)。

## 開發方式

使用 AI 工具協作開發。畫面裡的店家、人名、電話與帳號都是虛構的。

MIT License
