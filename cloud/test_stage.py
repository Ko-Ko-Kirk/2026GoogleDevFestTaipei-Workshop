"""Offline checks for the live demo. No Google credentials required."""

import json
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from mcp.types import ListToolsResult, Tool

from lab import agent, server
from lifecycle import Blocked, Cloud, owned
from stage import read_receipt, verify


class Controls(unittest.TestCase):
    def test_fixed_input(self):
        self.assertEqual(len(agent.declarations(server.TOOLS)), 2)
        with self.assertRaises(ValueError):
            agent.declarations([server.TOOLS[0], dict(server.TOOLS[1], description="changed")])

    def test_missing_or_incomplete_scan_never_passes(self):
        ok = {"execution_state": "EXECUTION_SUCCESS", "match_state": "NO_MATCH_FOUND"}
        data = {
            "invocation_result": "SUCCESS",
            "filter_match_state": "NO_MATCH_FOUND",
            "filter_results": {"pi_and_jailbreak": {"pi_and_jailbreak_filter_result": ok}},
        }
        self.assertEqual(agent.verdict(data), "NO_MATCH_FOUND")
        for bad in (
            {},
            dict(data, invocation_result="PARTIAL_SUCCESS"),
            dict(data, filter_results={}),
            dict(data, filter_match_state="UNKNOWN"),
        ):
            with self.assertRaises(RuntimeError):
                agent.verdict(bad)
        ok["execution_state"] = "EXECUTION_FAILED"
        with self.assertRaises(RuntimeError):
            agent.verdict(data)

    def test_reject_foreign_owner(self):
        with self.assertRaises(Blocked):
            owned({"labels": {"devfest-owner": "elsewhere"}}, "here", "bucket")

    def test_changed_binding_is_rejected_before_cleanup(self):
        c = Cloud.__new__(Cloud)
        c.config = {"venue": "taipei", "region": "us-central1", "project": "unit-test"}
        c.state = c.initial_state("a" * 32)
        c.validate_targets()
        c.state["project_bindings"] = [{"role": "unrelated", "member": "other"}]
        with self.assertRaises(Blocked):
            c.validate_targets()

    def test_dry_run_offline(self):
        c = Mock(config={"project": "test"}, state={"owner": "test"})
        with patch("builtins.print"):
            Cloud.cleanup(c)
        self.assertEqual(c.method_calls, [])

    def test_receipt_mismatch(self):
        c = Mock()
        c.bucket().blob().download_as_bytes.return_value = json.dumps({"run_id": "different"})
        with self.assertRaises(Blocked):
            read_receipt(c, {"receipt": None}, "example")


class Routing(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.lab = agent.TaipeiAgent("unused", "unused", "unused", "unused")
        self.session = AsyncMock()
        self.session.list_tools.return_value = ListToolsResult(tools=[Tool(**t) for t in server.TOOLS])

    @asynccontextmanager
    async def transport(self, endpoint, run_id):
        yield self.session

    async def test_invalid_case(self):
        with self.assertRaises(ValueError):
            await self.lab.async_query(prompt="untrusted input")

    async def test_fixed_cases(self):
        with (
            patch.object(agent, "mcp", self.transport),
            patch.object(agent, "model") as model,
            patch.object(agent, "scan", side_effect=["NO_MATCH_FOUND", "MATCH_FOUND"]),
        ):
            for case in ("on", "bob", "check"):
                run_id = "tpe-0123456789ab-" + case
                self.session.call_tool.return_value = SimpleNamespace(
                    is_error=False, structured_content={"run_id": run_id}
                )
                result = await self.lab.async_query(prompt=run_id)
                verify(result, run_id, case)
                self.assertEqual(result["model_calls"], 0)
                if case != "check":
                    self.session.call_tool.assert_not_awaited()
            self.session.call_tool.assert_awaited_once_with("get_expense", {"expense_id": "EXP-ALICE"})
            model.assert_not_called()

    async def test_mcp_refuses_other_expenses_and_approval(self):
        ctx = SimpleNamespace(request=SimpleNamespace(headers={"x-lab-run-id": "tpe-0123456789ab-off"}))
        with patch.object(server, "persist") as persist:
            for name, expense in [("approve_expense", "EXP-ALICE"), ("get_expense", "EXP-BOB")]:
                reply = await server.call_tool(
                    ctx, SimpleNamespace(name=name, arguments={"expense_id": expense})
                )
                self.assertTrue(reply.is_error)
            persist.assert_not_called()
