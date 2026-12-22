# 客服閉環

```mermaid
flowchart TD
    Q[店家發問] --> D{查他自己的訂單<br>或說明文章}
    D -- 有把握 --> A[自動回答]
    A -- 解決了 --> END[結案]
    A -- 沒解決 --> H
    D -- 沒把握 --> H[轉給站長<br>附上使用狀況]
    H -- 使用問題 --> R[站長回覆]
    R -- 存成文章 --> D
    R --> N[通知店家]
    H -- 程式問題 --> I[開 GitHub Issue<br>自動遮掉個資]
    I --> L[站長貼 ai-fix 標籤]
    L --> P[AI 寫測試、修正、開 PR]
    P --> T{自動測試}
    T -- 通過 --> M[站長按合併]
    M --> C[Issue 關閉] --> N
    N -- 還是不行 --> H
```

## 哪些自動、哪些要你按

| 步驟 | 誰做 |
|---|---|
| 回答已知問題、查訂單狀態、附上使用狀況 | 自動 |
| 寫修正和測試、修好後通知店家 | 自動 |
| 回覆沒看過的問題 | 你（助手可以先寫草稿） |
| 決定要不要讓 AI 修、合併程式 | 你 |

後兩項刻意留給人。Issue 是公開的，誰都能寫，如果讓 AI 自動修又自動上線，
有心人只要發一個 Issue 就可能改掉你的程式。

## 設定

| 環境變數 | 用途 |
|---|---|
| `GITHUB_REPO` | 例如 `帳號/harvest-loop` |
| `GITHUB_TOKEN` | Fine-grained token，只給這個 repo 的 Issues 讀寫權限 |
| `GITHUB_WEBHOOK_SECRET` | 自己取一串亂碼 |
| `SUPPORT_EMAIL` | 顯示在說明頁和隱私權政策 |

1. repo 的 Settings → Webhooks 新增 `https://你的網址/github/webhook`，格式選 `application/json`，填同一串 secret，事件只選 Issues。
2. 建立 `from-support` 和 `ai-fix` 兩個標籤。
3. 安裝 Claude GitHub App，並在 Actions secrets 加入 `ANTHROPIC_API_KEY`。不設定也可以，就是自己修。

合併後 Issue 會自動關閉並通知店家，所以請設定成合併就自動部署，或部署完再關 Issue。

## 客服助手 API

在「站長 → 客服」產生代碼後，其他 AI 可以讀待回覆的問題並寫草稿。它不能送出，問題中的個資也會先遮掉。

```bash
curl -H "Authorization: Bearer 代碼" https://你的網址/api/support
curl -H "Authorization: Bearer 代碼" -d "body=草稿內容" https://你的網址/api/support/1/draft
```

## 客服評測

`python scripts/evaluate_support.py support_exam`，30 題，凍結後第一次跑的成績：

| 結果 | 題數 |
|---|---|
| 答對 | 15 |
| 沒有答案的問題，正確轉給真人 | 6 |
| 其實有答案，但沒把握而轉給真人 | 8 |
| 答錯 | 1 |

題目是自己編的。這裡寧可多轉真人，也不要答錯。
