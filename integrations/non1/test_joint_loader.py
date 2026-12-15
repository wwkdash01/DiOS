"""Preflight native selectors against installed packages without starting a Worker."""

from contextlib import redirect_stderr
import io
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import qualify_non1_joint


def cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases(item)
        else:
            yield item.id()


class LoaderTests(unittest.TestCase):
    def invoke(self, *selection):
        with tempfile.TemporaryDirectory() as directory:
            args = ["qualify_non1_joint.py", "--suite", "workforce-registry", "--output", directory,
                    "--native-image", "fixture:unused", *selection]
            with patch.object(sys, "argv", args), patch.object(sys, "path", sys.path.copy()), patch.dict(os.environ):
                qualify_non1_joint.main()

    def test_native_selection(self):
        with patch.object(unittest.TextTestRunner, "run", side_effect=StopIteration) as run:
            with self.assertRaises(StopIteration):
                self.invoke()
        ids = list(cases(run.call_args.args[0]))
        self.assertEqual(len(ids), len(set(ids)))
        for selector in (
            "test_management.NativeManagementTests.check_actual_container_process_session_and_artifact",
            "test_employee_lifecycle.FiveNativeEmployees.check_five_independent_processes",
            "test_workitem_joint_native.WorkItemNativeTests.test_duplicate_triggers_retry_two_implementations_compensation_and_human_close",
        ):
            self.assertIn(selector, ids)

    def test_invalid_method_stops_before_any_execution(self):
        errors = io.StringIO()
        with patch.object(unittest.TextTestRunner, "run") as run, redirect_stderr(errors):
            with self.assertRaises(SystemExit) as error:
                self.invoke("--test", "test_management.ManagementTests",
                            "--test", "test_management.ManagementTests.missing_method")
        self.assertEqual(error.exception.code, 2)
        self.assertIn("missing_method", errors.getvalue())
        run.assert_not_called()
