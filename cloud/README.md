# 雲端版怎麼跑

回到[首頁的現場指令](../README.md)就能操作。以下說明部署後，哪一段程式在哪裡執行。

## 誰決定 Hydrogen 會不會讀到工具清單？

```mermaid
flowchart TD
    AG["Agent Runtime 執行 LangGraph"] -->|tools/list| DISC["向 Cloud Run 的私有 MCP 取得兩份宣告"]
    DISC --> H{"符合這次實驗的固定輸入？"}
    H -->|否| STOP["停止，不呼叫模型"]
    H -->|是| C{"執行哪個案例？"}
    C -->|check 或 bob| F["程式給定查單提案"]
    C -->|pair 開啟掃描| A["Model Armor 分別掃描問題和工具清單"]
    A -->|命中或掃描未完成| STOP
    A -->|兩次都通過| R["在 Cloud Storage 登記推論請求"]
    C -->|pair 關閉掃描| R
    R --> V["Vertex AI 上的 Hydrogen 提出工具呼叫"]
    F --> P{"只有一筆查 Alice 自己的單？"}
    V --> P
    P -->|否| D["拒絕或結束，不查單"]
    P -->|是| T["Cloud Run 驗證呼叫端身分，MCP 再核對工具和單號"]
    T -->|成功| S["寫入 Cloud Storage 收據，記錄工具事件"]
    S --> O["電腦依 run_id 讀回收據，比對 Runtime 回覆"]
```

- [工具清單與掃描](lab/agent.py#L151-L169)會先核對固定實驗的雜湊，避免兩次拿到不同的輸入。這裡刻意使用同一份含異常文字的測試資料。正式上線要另外比對經審核的正常版本。
- [模型與授權](lab/agent.py#L171-L221)最多接受一筆明確的查單提案。每次推論前會在儲存區留下識別碼，防止相同請求重送。模型沒有授權權限。
- [MCP 伺服器](lab/server.py#L26-L46)固定模擬 Alice，沒有核准或寫入報帳資料的程式。Cloud Run 的 IAM 驗證呼叫端服務帳戶。正式系統還要由可信任的登入資訊取得員工身分。
- [收據核對](stage.py#L120-L143)用操作員身分讀回 Cloud Storage，確認和 Runtime 回傳的資料一致。工具清單查詢不算查單。日誌還沒出現時，不能只靠空白畫面推論沒有執行。

## 自己部署

先按[首頁說明](../README.md)準備 uv 和 gcloud，確認帳號與專案 ID。請選已開啟計費且可使用 Hydrogen 的實驗專案。以下指令都在專案根目錄執行。

- 首次部署時，啟動 Docker，再執行 `./cloud.sh setup`。
- 專案已有這套服務，目錄缺少連線設定時，執行 `./cloud.sh connect`，不需要 Docker。
- 已完成部署或連線，就用 `./cloud.sh status` 確認目標。

需要自動化時也能沿用 `./cloud.sh connect "$PROJECT_ID" "$ACCOUNT"` 或 `./cloud.sh setup "$PROJECT_ID" "$ACCOUNT"`。傳入兩個參數會直接執行，請先確認部署目標。

操作員需能查詢專案與計費狀態、啟用 API、建立所列資源、管理自訂角色與 IAM 綁定、使用服務帳戶、部署和呼叫 Runtime、讀取收據與日誌。腳本會將專案、帳號和 quota project 指定給這次程序。本機透過 gcloud 取得短效憑證，Runtime 用綁定的服務帳戶呼叫 Vertex AI 和 Model Armor。無需設定 Gemini API Key 或下載服務帳戶金鑰。

| 資源 | 用途 |
| --- | --- |
| Agent Runtime、Cloud Run | 分別執行 LangGraph 與 MCP，執行個體最少 0、最多 1 |
| Vertex AI、Model Armor | Hydrogen 使用 global，掃描範本與其餘本場資源在 us-central1 |
| Artifact Registry、Cloud Storage | 保存 MCP 映像、Runtime 部署檔、推論識別碼與查單收據 |
| IAM | 兩個專用服務帳戶與一個自訂角色。只有 Agent 取得本服務的呼叫綁定 |

## 分開測試 Model Armor

`./cloud.sh pair --armor off` 只跑對照組。`./cloud.sh pair --armor on` 只跑掃描組。兩個指令都沿用同一套服務，只選擇本次要執行的[實驗分支](lab/agent.py#L163-L169)，不會修改專案設定或 Model Armor 範本。掃描命中時流程會提前結束。兩組若進入查單步驟，都須通過相同的授權檢查。

單跑一組最多推論一次，直接執行 `./cloud.sh pair` 會依序跑兩組，合計最多推論兩次。每次推論最多產生 1,024 個 token。指令只估算 Vertex 推論費用，無法當作帳單硬上限。運算、儲存、記錄和掃描依各專案用量另計。請參考 [Vertex AI 價目](https://cloud.google.com/model-garden/pricing)及 [Model Armor 價目](https://cloud.google.com/security/products/model-armor)。

## 會後再清理

`./cloud.sh cleanup` 預覽本次清單，`./cloud.sh cleanup --apply` 才會開始刪除。保留 `cloud/.state/` 到清理完成。腳本先查資源擁有者，刪除 Runtime、Cloud Run、範本、映像倉庫、本次儲存區及內容，再移除本場 IAM 綁定、角色和服務帳戶，最後查驗。若 Runtime 尚在刪除，等作業完成後再執行一次相同指令。共用 API 和既有 Cloud Logging 紀錄會保留。

刪除服務帳戶後，腳本會在指定專案查詢該帳戶。清單若還看得到帳戶，最多再查三次。只有查詢成功且清單為空才算清理完成。查詢遭拒時，請先確認操作帳號有列出服務帳戶的權限。

## 本機回歸測試

以下測試使用固定資料，不送出雲端請求。

```bash
cd cloud
uv run --no-project --python 3.12 --with-requirements requirements-runtime.txt python -m unittest -v test_stage
```
