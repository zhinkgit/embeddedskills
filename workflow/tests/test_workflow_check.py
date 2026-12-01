"""workflow 只读 check 规划与诊断单测。"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "workflow_under_test", ROOT / "workflow" / "scripts" / "workflow.py"
)
workflow = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(workflow)


class WorkflowCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write_json(self, path: Path, value: dict):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def run_workflow(self, *args: str) -> dict:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = workflow.main([*args, "--workspace", str(self.workspace)])
        self.assertEqual(code, 0)
        return json.loads(output.getvalue())

    def check_step(self, payload: dict) -> dict:
        return next(step for step in payload["details"]["steps"] if step["stage"] == "check")

    def test_plan_emits_read_only_codecheck_command(self):
        with mock.patch.object(workflow.shutil, "which", return_value=sys.executable):
            payload = self.run_workflow("plan")
        stages = [item["stage"] for item in payload["details"]["steps"]]
        self.assertLess(stages.index("check"), stages.index("build"))
        step = self.check_step(payload)
        self.assertEqual(step["status"], "ready")
        self.assertEqual(step["action"], "check")
        self.assertEqual(step["fail_on"], "warning")
        command = step["commands"][0]["argv"]
        self.assertIn("codecheck.py", command[1])
        self.assertEqual(command[2], "check")
        self.assertIn("--fail-on", command)
        self.assertEqual(command[command.index("--fail-on") + 1], "warning")
        self.assertFalse((self.workspace / ".embeddedskills").exists())

    def test_cli_fail_on_overrides_workflow_and_codecheck_config(self):
        self.write_json(
            self.workspace / ".embeddedskills" / "config.json",
            {"workflow": {"check_fail_on": "error"}, "codecheck": {"fail_on": "none"}},
        )
        with mock.patch.object(workflow.shutil, "which", return_value=sys.executable):
            step_cfg = self.check_step(self.run_workflow("plan"))
            step_cli = self.check_step(self.run_workflow("plan", "--check-fail-on", "none"))
        self.assertEqual(step_cfg["fail_on"], "error")
        self.assertEqual(step_cli["fail_on"], "none")

    def test_codecheck_config_fail_on_used_when_workflow_unset(self):
        self.write_json(
            self.workspace / ".embeddedskills" / "config.json",
            {"codecheck": {"action": "format", "fail_on": "error"}},
        )
        with mock.patch.object(workflow.shutil, "which", return_value=sys.executable):
            step = self.check_step(self.run_workflow("plan"))
        self.assertEqual(step["status"], "ready")
        self.assertEqual(step["action"], "format")
        self.assertEqual(step["fail_on"], "error")

    def test_invalid_configured_fail_on_blocks_check(self):
        self.write_json(
            self.workspace / ".embeddedskills" / "config.json",
            {"workflow": {"check_fail_on": "warn"}},
        )
        step = self.check_step(self.run_workflow("plan"))
        self.assertEqual(step["status"], "blocked")
        self.assertTrue(any("check_fail_on" in item for item in step["requires"]))

    def test_missing_codecheck_script_blocks_check(self):
        missing = self.workspace / "missing-codecheck.py"
        with mock.patch.object(workflow, "codecheck_script", return_value=missing):
            step = self.check_step(self.run_workflow("plan"))
        self.assertEqual(step["status"], "blocked")
        self.assertTrue(any("codecheck 脚本" in item for item in step["requires"]))

    def test_missing_analyzers_blocks_check_and_surfaces_in_diagnose(self):
        with mock.patch.object(workflow.shutil, "which", return_value=None):
            plan_step = self.check_step(self.run_workflow("plan"))
            diag = self.run_workflow("diagnose")
        self.assertEqual(plan_step["status"], "blocked")
        self.assertTrue(any("clang-format" in item for item in plan_step["requires"]))
        self.assertTrue(any("clang-tidy" in item for item in plan_step["requires"]))
        issues = {issue["stage"] for issue in diag["details"]["issues"]}
        self.assertIn("check", issues)

    def test_scan_action_does_not_require_clang_tools(self):
        with mock.patch.object(workflow.shutil, "which", return_value=None):
            step = self.check_step(self.run_workflow("plan", "--check-action", "scan"))
        self.assertEqual(step["status"], "ready")
        self.assertEqual(step["action"], "scan")
        self.assertNotIn("--fail-on", step["commands"][0]["argv"])


if __name__ == "__main__":
    unittest.main()
