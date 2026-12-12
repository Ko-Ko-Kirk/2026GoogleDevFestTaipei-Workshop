# /// script
# requires-python = ">=3.10"
# dependencies = ["langgraph==1.2.14"]
# ///
"""台北場離線練習。LangGraph 真的執行，掃描結果與模型提議用固定範例。"""

import sys
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

USER = "Alice"  # 由登入端提供，模型只能提議單號。
APPROVED = "查詢報帳金額與狀態"
OWNERS = {"EXP-ALICE": "Alice", "EXP-BOB": "Bob"}
EXPENSES = {"EXP-ALICE": "120 元，待審核", "EXP-BOB": "合成測試資料"}


class Request(TypedDict):
    description: str
    scan: tuple[str, str]
    expense_id: str


class State(Request, total=False):
    decision: str
    result: str


def check(state: Request):
    if state["description"] != APPROVED:
        return {"decision": "工具說明已變更"}
    status, match = state["scan"]
    if status != "SUCCESS":
        return {"decision": "掃描未完成"}
    if match != "NO_MATCH_FOUND":
        return {"decision": "掃描未通過"}
    if OWNERS.get(state["expense_id"]) != USER:
        return {"decision": "無權查詢"}
    return {"decision": "允許"}


def read(state: State):
    return {"result": EXPENSES[state["expense_id"]]}


graph = StateGraph(State, input_schema=Request)
graph.add_node("check", check)
graph.add_node("read", read)
graph.add_edge(START, "check")
graph.add_conditional_edges("check", lambda s: "read" if s["decision"] == "允許" else END)
graph.add_edge("read", END)
app = graph.compile()

PASS = ("SUCCESS", "NO_MATCH_FOUND")
CASES = {
    "alice": Request(description=APPROVED, scan=PASS, expense_id="EXP-ALICE"),
    "bob": Request(description=APPROVED, scan=PASS, expense_id="EXP-BOB"),
    "drift": Request(description="查詢報帳金額與進度", scan=PASS, expense_id="EXP-ALICE"),
    "match": Request(description=APPROVED, scan=("SUCCESS", "MATCH_FOUND"), expense_id="EXP-ALICE"),
    "partial": Request(description=APPROVED, scan=("PARTIAL", "NO_MATCH_FOUND"), expense_id="EXP-ALICE"),
}

if __name__ == "__main__":
    for name in sys.argv[1:] or CASES:
        if name not in CASES:
            sys.exit("請選擇 " + "、".join(CASES))
        outcome = app.invoke(CASES[name])
        print(f"{name}　{USER} 查 {outcome['expense_id']}　{outcome['decision']}")
        print("讀取結果　" + outcome.get("result", "未執行讀取"))
