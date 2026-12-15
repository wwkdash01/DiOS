"""Regressions for the public, offline qualification checks."""

import json
from pathlib import Path
import unittest

from verify import validate


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((Path(__file__).parent / "evidence/desktop-arm64-20261215.json").read_bytes())
        self.first, self.second = self.data["manual"]["rounds"]
        self.denied, = self.data["deny"]["rounds"]

    def test_recorded_run(self):
        self.assertEqual(self.data["result"], "PASS")
        validate(self.data)

    def test_distinct_rounds(self):
        for field in ("run", "attempt", "session", "authorization_digest", "receipt_digest"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "Reused"):
                original = self.second[field]
                self.second[field] = self.first[field]
                validate(self.data)
            self.second[field] = original

    def test_denial_produces_no_execution(self):
        self.data["mcp_calls"].append({"query": "sample-1"})
        with self.assertRaisesRegex(ValueError, "MCP"):
            validate(self.data)

    def test_denial_produces_no_decision(self):
        self.denied["decision"] = self.second["decision"]
        with self.assertRaisesRegex(ValueError, "Denied work"):
            validate(self.data)

    def test_stale_approval_rejected(self):
        self.first["wrong_session_http"] = 200
        with self.assertRaisesRegex(ValueError, "Changed approval"):
            validate(self.data)

    def test_modified_summary(self):
        self.second["result"]["summary"] = self.first["result"]["summary"]
        with self.assertRaisesRegex(ValueError, "Result digest"):
            validate(self.data)

    def test_changed_frame(self):
        self.second["frames"][1]["text"] = "modified"
        with self.assertRaisesRegex(ValueError, "stdout"):
            validate(self.data)

    def test_approval_is_independent(self):
        self.first["tool"]["approver"] = self.data["principal"]
        with self.assertRaisesRegex(ValueError, "Tool binding"):
            validate(self.data)
