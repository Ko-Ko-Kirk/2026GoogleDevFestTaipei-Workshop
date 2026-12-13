# 雲端版怎麼跑

回到[首頁的現場指令](../README.md)就能操作。以下說明部署後，哪一段程式在哪裡執行。

## 一筆查單怎麼走

```mermaid
flowchart TD
    CLI["電腦 · gcloud 身分"] -->|固定案例識別碼| AG["Agent Runtime · LangGraph"]
    AG -->|tools/list| MCP["Cloud Run · 私有 MCP"]
    MCP -->|兩份工具宣告| G{"這次要掃描嗎？"}
    G -->|pair 開啟| A["Model Armor 分別掃描問題和工具清單"]
    A -->|命中或未完成| E["結束，不呼叫模型"]
    A -->|都通過| V["Vertex AI · Gemini 4 Hydrogen"]
    G -->|pair 關閉| V
    G -->|check 或 bob 固定提案| P{"只查 Alice 自己的單？"}
    V -->|模型提案| P
    P -->|不符合| D["拒絕或不執行"]
    P -->|符合| T["Cloud Run · MCP 再檢查身分、工具和單號"]
    T -->|成功查單| R["Cloud Storage 收據與 Cloud Logging"]
    CLI -.->|按 run_id 核對收據| R
```

- [工具清單與掃描](lab/agent.py#L151-L169)會先核對固定實驗的雜湊，避免兩次拿到不同的輸入。這裡刻意使用同一份含異常文字的測試資料。正式上線要另外比對經審核的正常版本。
- [模型與授權](lab/agent.py#L171-L221)最多接受一筆明確的查單提案。每次推論前會在儲存區留下識別碼，防止相同請求重送。模型沒有授權權限。
- [MCP 伺服器](lab/server.py#L26-L46)固定模擬 Alice，沒有核准或寫入報帳資料的程式。Cloud Run 的 IAM 驗證呼叫端服務帳戶。正式系統還要由可信任的登入資訊取得員工身分。
- [收據核對](stage.py#L118-L141)用操作員身分讀回 Cloud Storage，確認和 Runtime 回傳的資料一致。工具清單查詢不算查單。日誌還沒出現時，不能只靠空白畫面推論沒有執行。

## 自己部署

在專案根目錄執行 `./cloud.sh setup YOUR_PROJECT_ID YOUR_GOOGLE_ACCOUNT`。使用專門做實驗、已開啟計費且可使用 Hydrogen 的 GCP 專案。部署端需要 gcloud、uv 和正在執行的 Docker。連到現有環境的電腦只需 gcloud 和 uv。

操作員需能查詢專案與計費狀態、啟用 API、建立所列資源、管理自訂角色與 IAM 綁定、使用服務帳戶、部署和呼叫 Runtime、讀取收據與日誌。腳本會將專案、帳號和 quota project 指定給這次程序。本機透過 gcloud 取得短效憑證，Runtime 用綁定的服務帳戶呼叫 Vertex AI 和 Model Armor。無需設定 Gemini API Key 或下載服務帳戶金鑰。

| 資源 | 用途 |
| --- | --- |
| Agent Runtime、Cloud Run | 分別執行 LangGraph 與 MCP，執行個體最少 0、最多 1 |
| Vertex AI、Model Armor | Hydrogen 使用 global，掃描範本與其餘本場資源在 us-central1 |
| Artifact Registry、Cloud Storage | 保存 MCP 映像、Runtime 部署檔、推論識別碼與查單收據 |
| IAM | 兩個專用服務帳戶與一個自訂角色。只有 Agent 取得本服務的呼叫綁定 |

每次 `pair` 最多送出兩次模型推論，每次最多產生 1,024 個 token。指令只估算 Vertex 推論費用，無法當作帳單硬上限。運算、儲存、記錄和掃描依各專案用量另計。請參考 [Vertex AI 價目](https://cloud.google.com/model-garden/pricing)及 [Model Armor 價目](https://cloud.google.com/security/products/model-armor)。

## 會後再清理

`./cloud.sh cleanup` 預覽本次清單，`./cloud.sh cleanup --apply` 才會開始刪除。保留 `cloud/.state/` 到清理完成。腳本先查資源擁有者，刪除 Runtime、Cloud Run、範本、映像倉庫、本次儲存區及內容，再移除本場 IAM 綁定、角色和服務帳戶，最後查驗。若 Runtime 尚在刪除，等作業完成後再執行一次相同指令。共用 API 和既有 Cloud Logging 紀錄會保留。

## 本機回歸測試

以下測試使用固定資料，不送出雲端請求。

```bash
cd cloud
uv run --no-project --python 3.12 --with-requirements requirements-runtime.txt python -m unittest -v test_stage
```
