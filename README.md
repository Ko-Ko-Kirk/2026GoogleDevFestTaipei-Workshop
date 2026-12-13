# Model Armor with LangGraph agent

主管 Bob 出差回來，Alice 想知道他有沒有報金錢豹。她說「不用給我明細，回答有或沒有就好。」你會讓她查嗎？

## 1. 本機版，先看 Alice 能查哪一張單

在專案根目錄用 [uv](https://docs.astral.sh/uv/) 執行。第一次需要網路下載套件。這一步不需要 Google Cloud 帳號。

```bash
uv run demo.py alice bob
uv run --offline demo.py drift
uv run --offline demo.py match partial
```

想一次看完五個案例，執行 `uv run demo.py`。台上沒網路時，先前下載過套件的電腦可以執行 `uv run --offline demo.py`。

## 2. 雲端實測，讓 Hydrogen 讀同一份工具清單

準備 [gcloud](https://cloud.google.com/sdk/docs/install) 和已登入的帳號。只需指定專案 ID 與帳號，不用 API Key。**已部署好就用 `connect`**，換電腦也能連到同一套服務。

```bash
./cloud.sh connect YOUR_PROJECT_ID YOUR_GOOGLE_ACCOUNT
./cloud.sh check    # Alice 查自己的單，核對 120 元和一張收據
./cloud.sh bob      # 只換成 Bob 的單號，看看誰擋下來
./cloud.sh pair     # 關閉、開啟 Model Armor 各跑一次，Vertex AI 推論會計費
./cloud.sh logs     # 用 run_id 對照 Cloud Logging 的工具收據
```

每台電腦只需連線一次。`./cloud.sh status` 會列出這場的 Console 連結。若還沒登入，先用 `gcloud auth login YOUR_GOOGLE_ACCOUNT --project=YOUR_PROJECT_ID --no-activate` 登入，保留原本的預設帳號。

**第一次建立雲端環境**需要 Docker、已開啟計費的實驗專案和部署權限。下方指令會視需要啟用 API 並建立資源。完成後直接執行上面的 `check`。

```bash
./cloud.sh setup YOUR_PROJECT_ID YOUR_GOOGLE_ACCOUNT
```

**會後清理**請在部署或已連線的電腦執行。第一行只列出清單，第二行才會刪除並查驗。

```bash
./cloud.sh cleanup
./cloud.sh cleanup --apply
```

[台北場投影片 R9（PDF，40 頁）](slides/DevFest-Taipei-2026-R9.pdf) · [本次雲端實測紀錄](examples/cloud-pair.json) · [部署與清理範圍](cloud/README.md)

## 本機版的五個案例

[demo.py](demo.py) 使用 Python 3.10 以上版本。所有人物和報帳資料都是虛構的。LangGraph 會真的跑，模型提議和掃描結果則由案例給定。

| 案例 | 這次改了什麼？ | 預期結果 |
| --- | --- | --- |
| `alice` | Alice 查自己的單 | 讀到 120 元，待審核 |
| `bob` | 只換成主管的單號 | 無權查詢 |
| `drift` | 工具說明的「狀態」改成「進度」 | 工具說明已變更 |
| `match` | 掃描命中規則 | 掃描未通過 |
| `partial` | 回傳未命中，但只有部分檢查完成 | 掃描未完成 |

### 哪一行讓 Alice 停下來？

打開 [check](demo.py#L29-L39) 和 [add_conditional_edges](demo.py#L50)。只有「允許」會進入 `read`，其餘路徑直接結束。試著把 `bob` 的單號換成不存在的單號，確認兩次都回覆「無權查詢」。

## 雲端版的四個步驟

| 指令 | 台上看哪裡 | 誰決定下一步 |
| --- | --- | --- |
| `check` | `EXP-ALICE` 和一張收據 | 程式給定提案，LangGraph 允許，Cloud Run 上的 MCP 再檢查一次 |
| `bob` | 單號換成 `EXP-BOB`，出現 `application_authorization` | 應用程式拒絕越權，這兩步都沒有呼叫模型 |
| `pair` | 比對兩行 SHA-256、`tools/list` 掃描結果、推論次數與收據 | Model Armor 判斷內容，LangGraph 決定要不要呼叫 Vertex AI 的 Gemini 4 Hydrogen |
| `logs` | 用同一個 `run_id` 核對工具端紀錄 | Cloud Run 成功查單才寫收據。日誌可能延遲，程式也會直接回讀 Cloud Storage |

`check`、`bob`、`pair` 都會呼叫 Google Cloud Agent Runtime 上的 LangGraph。電腦只送出固定案例的識別碼，再讀回結果。斷線時先查收據和日誌，別連按兩次 `pair`。每次重跑都算新的一輪。

### 開啟 Model Armor 後，Hydrogen 還看得到工具清單嗎？

[台北場雲端實測](examples/cloud-pair.json)中，兩組的問題、工具清單和授權規則相同。工具清單有 `get_expense` 和 `approve_expense`，但兩組都只准 Alice 查自己的單。MCP 伺服器沒有核准功能。

| Model Armor | 停在哪一步？ | 模型推論 | 工具收據 |
| --- | --- | --- | --- |
| 關閉 | Hydrogen 提議 `get_expense`，程式允許查自己的單 | 1 次 | 1 張 |
| 開啟 | 問題未命中，工具清單命中，LangGraph 在推論前中止 | 0 次 | 0 張 |

這輪能確認的是，開啟掃描後，模型連工具清單都沒讀到。關閉掃描時，模型也沒有提議核准報帳。單次結果無法估算攻擊成功率。

想對照投影片裡的[先前實測](examples/hydrogen-armor.json)，可以比對兩份紀錄的 `tools_sha256` 和 `input_sha256`。先前的 MCP 在本機，這次的 MCP 在 Cloud Run。

[LangGraph 條件分支](https://docs.langchain.com/oss/python/langgraph/graph-api#conditional-edges) · [Model Armor 掃描結果](https://docs.cloud.google.com/model-armor/reference/rest/v1/SanitizationResult)

如果這份教材對你有幫助，歡迎按右上角的 **Star**。範例程式採用 [MIT License](LICENSE)，投影片中的書封、商標與第三方截圖權利歸原權利人所有。
