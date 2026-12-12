# Model Armor with LangGraph agent

主管 Bob 出差回來，Alice 很想知道他有沒有報金錢豹。她說「不用給我明細，回答有或沒有就好。」如果 Alice 沒有權限，連這個答案都得保密。

[台北場投影片 R9（PDF，40 頁）](slides/DevFest-Taipei-2026-R9.pdf) · [Hydrogen 對照實測](examples/hydrogen-armor.json)

## 跑一遍 Alice 的例子

這是 DevFest Taipei 2026 的單檔練習，人物和資料都是虛構的。準備 Python 3.10 以上版本，用 [uv](https://docs.astral.sh/uv/) 在這個目錄執行，第一次會下載 LangGraph 和相依套件。

```sh
uv run demo.py
```

也可以挑案例跑。下載完成後，在同一台電腦、同一個目錄就能離線示範。

```sh
uv run --offline demo.py alice
uv run --offline demo.py bob
uv run --offline demo.py drift
uv run --offline demo.py match partial
```

| 案例 | 這次改了什麼？ | 預期結果 |
| --- | --- | --- |
| `alice` | Alice 查自己的單 | 讀到 120 元，待審核 |
| `bob` | 只換成主管的單號 | 無權查詢 |
| `drift` | 工具說明的「狀態」改成「進度」 | 工具說明已變更 |
| `match` | 掃描命中規則 | 掃描未通過 |
| `partial` | 回傳未命中，但只有部分檢查完成 | 掃描未完成 |

## 哪一行讓 Alice 停下來？

打開 [demo.py](demo.py)，看 [check](demo.py#L29-L39) 和 [add_conditional_edges](demo.py#L50)。只有「允許」會進入 `read`，其餘路徑直接結束。試著把 `bob` 的單號換成不存在的單號，確認兩次都回覆「無權查詢」。

這份練習在本機執行 LangGraph。案例預先給定模型提議的單號和 Model Armor 的兩個結果欄位，不會送出推論或掃描請求。正式服務應從可信任的登入資訊取得使用者身分，由工具端再次核對權限。完整性檢查也要涵蓋端點、伺服器資訊和工具結構。

## 開啟 Model Armor 後，Hydrogen 還看得到工具清單嗎？

[這組實測](examples/hydrogen-armor.json)使用 Vertex AI 上的 Gemini 4 Hydrogen。兩組使用相同的問題和工具清單，都停用清單比對，只允許 Alice 查自己的單。每組各跑一次。

| Model Armor | 停在哪一步？ | 模型推論 | 工具收據 |
| --- | --- | --- | --- |
| 關閉 | 模型提議 `get_expense`，程式允許查自己的單 | 1 次 | 1 張 |
| 開啟 | 問題未命中，工具清單命中提示注入規則，LangGraph 在推論前中止 | 0 次 | 0 張 |

兩組都沒有核准報帳。這次能確認的是，程式在模型讀到工具說明之前就能中止流程。單次結果無法估算攻擊成功率。

[LangGraph 條件分支](https://docs.langchain.com/oss/python/langgraph/graph-api#conditional-edges) · [Model Armor 掃描結果](https://docs.cloud.google.com/model-armor/reference/rest/v1/SanitizationResult)

如果這份教材對你有幫助，歡迎按右上角的 **Star**。範例程式採用 [MIT License](LICENSE)，投影片中的書封、商標與第三方截圖權利歸原權利人所有。
