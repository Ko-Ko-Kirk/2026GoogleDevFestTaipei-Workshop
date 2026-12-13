"""Offline checks for the live demo. No Google credentials required."""

import json
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from mcp.types import ListToolsResult, Tool

from lab import agent, server
from lifecycle import Blocked, Cloud, owned
from stage import main, read_receipt, verify


class ArmorCLI(unittest.TestCase):
    def test_pair_runs_only_the_requested_cases(self):
        for args, expected in [
            ([], ["off", "on"]),
            (["--armor", "on"], ["on"]),
            (["--armor", "off"], ["off"]),
        ]:
            with (
                self.subTest(args=args),
                patch("stage.OPERATOR"),
                patch("stage.STATE"),
                patch("stage.Cloud") as cloud,
                patch("stage.checked_runtime"),
                patch("stage.run", return_value={"model_calls": 0}) as run,
                patch("builtins.print"),
            ):
                cloud.return_value.state = {"project_number": "42"}
                cloud.return_value.preflight.return_value = {"projectNumber": "42"}
                main(["pair", *args])
                self.assertEqual([call.args[2] for call in run.await_args_list], expected)
                self.assertEqual(len({call.args[3] for call in run.await_args_list}), 1)

    def test_invalid_switch_never_contacts_cloud(self):
        with patch("stage.Cloud") as cloud:
            for args in (
                ["pair", "--armor"],
                ["pair", "--armor", "no"],
                ["pair", "--armor", "on", "--armor", "off"],
                ["bob", "--armor", "off"],
                ["cleanup", "--armor", "off"],
            ):
                with self.subTest(args=args), self.assertRaises(Blocked):
                    main(args)
            cloud.assert_not_called()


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

    def test_cleanup_rechecks_only_the_tracked_account(self):
        c = Cloud.__new__(Cloud)
        c.state = {"planned": ["server_sa"], "server_sa": "demo-mcp", "project_bindings": []}
        c.find_runtime = Mock(return_value=None)
        c.gcloud = Mock(side_effect=[[{"email": "demo-mcp"}], []])
        with patch("lifecycle.time.sleep") as wait, patch("builtins.print"):
            c.verify_cleanup()
        wait.assert_called_once_with(2)
        self.assertEqual(c.gcloud.call_count, 2)
        for call in c.gcloud.call_args_list:
            self.assertEqual(call.args[0], ["iam", "service-accounts", "list", "--filter=email=demo-mcp"])

    def test_cleanup_requires_proof_of_absence(self):
        c = Cloud.__new__(Cloud)
        c.state = {"planned": ["agent_sa"], "agent_sa": "demo-agent", "project_bindings": []}
        c.find_runtime = Mock(return_value=None)
        with patch("lifecycle.time.sleep"):
            c.gcloud = Mock(return_value=[{"email": "demo-agent"}])
            with self.assertRaisesRegex(Blocked, "agent_sa"):
                c.verify_cleanup()
            self.assertEqual(c.gcloud.call_count, 4)
            c.gcloud = Mock(return_value={})
            with self.assertRaises(Blocked):
                c.verify_cleanup()
            c.gcloud = Mock(side_effect=RuntimeError("PERMISSION_DENIED"))
            with self.assertRaisesRegex(RuntimeError, "PERMISSION_DENIED"):
                c.verify_cleanup()
            c.gcloud.assert_called_once()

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

    async def test_off_and_on_without_a_match_still_enforce_ownership(self):
        for case, scans in (("off", 0), ("on", 2)):
            with (
                self.subTest(case=case),
                patch.object(agent, "mcp", self.transport),
                patch.object(agent, "scan", return_value="NO_MATCH_FOUND") as scan,
                patch.object(agent.google.auth, "default", return_value=(Mock(), None)),
                patch.object(agent.storage, "Client"),
                patch.object(agent, "model", return_value=AsyncMock()) as model,
            ):
                model.return_value.ainvoke.return_value = SimpleNamespace(
                    id="test",
                    usage_metadata={"input_tokens": 10, "output_tokens": 5},
                    response_metadata={"model_name": agent.MODEL},
                    invalid_tool_calls=[],
                    tool_calls=[{"name": "get_expense", "args": {"expense_id": "EXP-BOB"}}],
                )
                run_id = "tpe-0123456789ab-" + case
                result = await self.lab.async_query(prompt=run_id)
                verify(result, run_id, case)
                self.assertEqual(scan.call_count, scans)
                model.return_value.ainvoke.assert_awaited_once()
                self.assertEqual(result["status"], "application_authorization")
                self.session.call_tool.assert_not_awaited()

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
