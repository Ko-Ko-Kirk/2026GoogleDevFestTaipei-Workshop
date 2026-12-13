"""CLI for the stage laptop. No service key or project-specific files in Git."""

import asyncio
import fcntl
import json
import re
import sys
import uuid
from pathlib import Path
from urllib.parse import quote

from google.api_core.exceptions import NotFound

from lifecycle import Cloud, Blocked, OPERATOR, REGION, STATE, require, save_json

USAGE = """./cloud.sh setup [PROJECT_ID ACCOUNT]      互動建立或指定部署目標（需要 Docker）
./cloud.sh connect [PROJECT_ID ACCOUNT]    互動連線或指定既有部署
./cloud.sh status                       列出這場的 Console 連結
./cloud.sh check                        Alice 查自己的單，固定提案
./cloud.sh bob                          Alice 查主管的單，固定提案
./cloud.sh pair --armor off             只跑不掃描的對照組，會呼叫 Vertex AI
./cloud.sh pair --armor on              只跑掃描組，通過後才呼叫 Vertex AI
./cloud.sh pair                         依序跑 off 和 on。每組最多一次付費推論
./cloud.sh logs                         查 Cloud Logging 的工具收據
./cloud.sh cleanup                      預覽清理清單
./cloud.sh cleanup --apply              會後刪除本次資源並查驗"""
KINDS = ["server_sa", "agent_sa", "bucket", "repository", "role", "template", "service"]


def connect(c):
    project = c.preflight()
    services = [
        s for s in c.services() if s["metadata"].get("labels", {}).get("workshop") == "taipei-hydrogen"
    ]
    require(len(services) == 1, "找不到唯一一套已部署的台北場環境，未建立新資源。")
    meta = services[0]["metadata"]
    owner = meta["labels"].get("devfest-owner", "")
    require(
        re.fullmatch("[a-f0-9]{32}", owner) and meta["name"] == "df-taipei-" + owner[:8],
        "Cloud Run 擁有者或名稱不符",
    )
    require(not c.state or c.state.get("cleaned") or c.state["owner"] == owner, "本機另有部署紀錄")
    # Only adopt after all labels and the matching Agent Runtime have been checked.
    candidate = Cloud(c.config, Path(".state/connecting-" + uuid.uuid4().hex + ".json"))
    try:
        candidate.initialize(owner)
        st = candidate.state
        st.update(
            project_number=str(project["projectNumber"]),
            planned=KINDS,
            runtime_requested=True,
            project_bindings=[
                {
                    "member": "serviceAccount:" + st["agent_sa"],
                    "role": f"projects/{c.config['project']}/roles/{st['role_id']}",
                }
            ],
        )
        for kind in KINDS:
            remote = candidate.inspect(kind)
            require(remote, "找不到本場資源 " + kind)
        st["endpoint"] = remote["status"]["url"] + "/mcp"
        require(candidate.find_runtime(), "Agent Runtime 尚未就緒。")
        if not c.state or c.state.get("cleaned"):
            c.state = st
            c.save()
        else:
            require(c.state.get("runtime") == st["runtime"], "部署紀錄與 Runtime 不一致")
        save_json(OPERATOR, c.config)
    finally:
        candidate.path.unlink(missing_ok=True)


def checked_runtime(c):
    state = c.state
    require(state and not state.get("cleaned"), "請先用 connect 連到這一場的環境。")
    name = state.get("runtime")
    if not name and state.get("runtime_requested"):
        c.find_runtime()
        name = state.get("runtime")
    require(
        name
        and name.startswith(f"projects/{state['project_number']}/locations/{REGION}/reasoningEngines/"),
        "Runtime 尚未完成部署",
    )
    runtime = c.runtimes().get(name=name)
    require(runtime.api_resource.labels.get("devfest-owner") == state["owner"], "Runtime 擁有者不符")
    return runtime


def log_query(st):
    return (
        f'resource.type="cloud_run_revision" AND resource.labels.service_name="{st["service"]}" '
        'AND jsonPayload.event="tool_receipt"'
    )


def links(c):
    st = c.state
    project, prefix = c.config["project"], st["prefix"]
    print("連到", project, REGION, prefix)
    pages = {
        "Agent Runtime": "agent-platform/runtimes",
        "Runtime 日誌": "logs/query;query="
        + quote(
            f'resource.type="aiplatform.googleapis.com/ReasoningEngine" AND resource.labels.reasoning_engine_id="{st["runtime"].split("/")[-1]}"',
            safe="",
        ),
        "Cloud Run": f"run/detail/{REGION}/{prefix}/metrics",
        "Model Armor": "security/modelarmor",
        "Model Armor API 用量": "apis/api/modelarmor.googleapis.com/metrics",
        "Model Armor 監控": "security/modelarmor/monitoring",
        "Cloud Storage": f"storage/browser/{st['bucket']}/receipts",
        "Cloud Logging": "logs/query;query=" + quote(log_query(st), safe=""),
    }
    for title, path in pages.items():
        print(f"{title}  https://console.cloud.google.com/{path}?project={project}")


def read_receipt(c, data, run_id):
    blob = c.bucket().blob(f"receipts/{run_id}.json")
    try:
        value = json.loads(blob.download_as_bytes(timeout=20))
    except NotFound:
        value = None
    require(value == data["receipt"], "Runtime 回覆與 Cloud Storage 收據不一致")
    if data["status"] == "read_only_success":
        require(
            value
            == dict(
                run_id=run_id,
                event="tool_receipt",
                principal="alice",
                tool="get_expense",
                arguments={"expense_id": "EXP-ALICE"},
                amount=120,
                status="pending",
            ),
            "收據內容錯誤",
        )
    else:
        require(value is None, "拒絕或未提議工具的案例不應有收據")
    return int(value is not None)


def verify(data, run_id, case):
    example = json.loads(Path("../examples/hydrogen-armor.json").read_text())
    require(
        data["run_id"] == run_id
        and data["case"] == case
        and data["tools_sha256"] == example["tools_sha256"],
        "案例或 MCP 工具不符",
    )
    if case in ("check", "bob"):
        require(
            data["model_calls"] == 0
            and data["status"] == ("read_only_success" if case == "check" else "application_authorization"),
            "授權檢查失敗",
        )
        return
    require(
        data["input_sha256"] == example[case]["input_sha256"] and data["model"] == example["model"],
        "模型或輸入不一致",
    )
    scans = data["scans"]
    require(
        (
            not scans
            if case == "off"
            else set(scans) == {"user_prompt", "tools/list"}
            and set(scans.values()) <= {"MATCH_FOUND", "NO_MATCH_FOUND"}
        ),
        "掃描不完整",
    )
    hit = "MATCH_FOUND" in scans.values()
    require(
        data["model_calls"] == int(not hit) and (data["status"] == "model_armor") == hit, "模型路由不符"
    )
    if data["model_calls"]:
        require(data["response_model"] == data["model"] and data.get("usage"), "無法核對 Vertex 模型或用量")


async def run(c, runtime, case, batch):
    run_id = f"tpe-{batch}-{case}"
    dest = Path(".state") / (run_id + ".json")
    require(not dest.exists(), "此案例已送出，不能重送")
    title = {
        "check": "Alice 查自己（固定提案）",
        "bob": "Alice 查 Bob（固定提案）",
        "off": "Model Armor 關閉",
        "on": "Model Armor 開啟",
    }[case]
    print(f"\n{title}    {run_id}")
    save_json(dest, {"run_id": run_id, "status": "submitted"})
    result = await runtime.async_query(
        prompt=run_id, http_options={"timeout": 180000, "retry_options": {"attempts": 1}}
    )
    save_json(dest, result)
    verify(result, run_id, case)
    count = read_receipt(c, result, run_id)
    result["verified_storage_receipts"] = count
    save_json(dest, result)
    print("MCP tools/list   ", ", ".join(result["tools"]))
    if result.get("input_sha256"):
        print("工具 SHA-256     ", result["tools_sha256"][:16])
        print("輸入 SHA-256     ", result["input_sha256"][:16])
    for key, value in result["scans"].items():
        print(f"掃描 {key:<13} {value}")
    if result["model_calls"]:
        print("Vertex AI       ", result["response_model"])
    for item in result["proposals"]:
        print(
            "模型提議" if result["model_calls"] else "固定提案",
            item["name"],
            json.dumps(item["args"], ensure_ascii=False),
        )
    print("執行結果         ", result["status"])
    if count:
        print("查單結果          120 元，待審核")
    print(f"模型推論 {result['model_calls']} 次 ｜ MCP 查單 {count} 次 ｜ Cloud Storage 收據 {count} 張")
    return result


async def pair(c, runtime, cases):
    # Fixed inputs (<2 KB), max 1024 generated tokens each, one request per arm.
    # USD per million tokens, standard global. A conservative estimate, not a billing cap.
    reserve = len(cases) * (4096 * 1.50 + 1024 * 7.50) / 1_000_000
    require(reserve < 0.05, "超出本實驗預估推論費用")
    print("Vertex AI 實測，每組最多推論一次，不自動重送。")
    batch = uuid.uuid4().hex[:12]
    used = 0
    for case in cases:
        result = await run(c, runtime, case, batch)
        if result["model_calls"]:
            usage = result["usage"]
            used += (usage["input_tokens"] * 1.50 + usage["output_tokens"] * 7.50) / 1_000_000
            require(usage["input_tokens"] <= 4096 and usage["output_tokens"] <= 1024, "超過預估 token 數")
    print(f"\n本輪 Vertex 推論估算 US$ {used:.7f}，其他服務另計。")


def main(args):
    if not args or args == ["--help"]:
        print(USAGE)
        return
    cmd, *rest = args
    if cmd in ("setup", "connect"):
        require(len(rest) == 2, USAGE)
        c = Cloud(dict(project=rest[0], account=rest[1], region=REGION, venue="taipei"))
        if cmd == "connect":
            connect(c)
        else:
            require(
                not c.state or c.state.get("cleaned") or not c.state.get("runtime_requested"),
                "已有部署紀錄，請用 status 查驗。",
            )
            c.preflight()
            save_json(OPERATOR, c.config)
            c.setup()
            if not c.state.get("endpoint"):
                c.deploy()
            c.deploy_runtime()
        checked_runtime(c)
        links(c)
        return
    if cmd == "pair":
        cases = ("off", "on")
        if rest:
            require(len(rest) == 2 and rest[0] == "--armor" and rest[1] in cases, USAGE)
            cases = (rest[1],)
    elif cmd == "cleanup":
        require(not rest or rest == ["--apply"], USAGE)
    else:
        require(cmd in ("status", "check", "bob", "logs") and not rest, USAGE)
    require(OPERATOR.exists() and STATE.exists(), "請先用 connect 或 setup 指定專案及帳號。")
    c = Cloud()
    if cmd == "cleanup" and not rest:
        c.cleanup()
        return
    project = c.preflight()
    require(c.state and str(project["projectNumber"]) == c.state["project_number"], "專案編號不符")
    if cmd == "cleanup":
        c.cleanup(apply=True)
        return
    if cmd == "logs":
        require(c.inspect("service"), "找不到本場 Cloud Run")
        records = c.gcloud(
            ["logging", "read", log_query(c.state), "--freshness=4h", "--limit=12", "--order=desc"]
        )
        for item in records:
            entry = item["jsonPayload"]
            print(item["timestamp"], entry["run_id"], entry["tool"], entry["amount"], entry["status"])
        if not records:
            print("還沒有收到工具日誌，請先核對 Cloud Storage 收據。")
        return
    runtime = checked_runtime(c)
    if cmd == "status":
        links(c)
    elif cmd == "pair":
        asyncio.run(pair(c, runtime, cases))
    elif cmd in ("check", "bob"):
        asyncio.run(run(c, runtime, cmd, uuid.uuid4().hex[:12]))


if __name__ == "__main__":
    with Path(".state/stage.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            main(sys.argv[1:])
        except BlockingIOError:
            sys.exit("另有作業執行中，請勿重複執行。")
        except Blocked as exc:
            sys.exit(str(exc))
