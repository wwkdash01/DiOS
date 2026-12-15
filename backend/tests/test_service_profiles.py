"""Only deployment-selected Service resources can enter a governed launch."""

import hashlib
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.config import settings
from app.models.tables import Agent
from app.runtime.database import RuntimeErrorCode
from app.services import service_profiles


class Profiles(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = root / "agent.json"
        self.skill = root / "SKILL.md"
        self.skill.write_text("---\nname: check\ndescription: Check\n---\napproved")
        self.key = root / "key"
        self.key.write_text(secrets.token_urlsafe())
        self.key.chmod(0o444)
        self.file = root / "profiles.json"
        self.vault = root / "vault.json"
        self.template = {
            "model": "demo",
            "provider": "openai",
            "base_url": "http://model:8080/v1",
            "skills": ["check"],
            "tools": ["lookup"],
            "tool_gateway": "http://gateway:8000/v1/service-tools/mcp",
        }
        self.binding = {
            "profile_id": "approved",
            "secret": {"ref": "model/demo", "version": "v1"},
            "skills": {"check": self.source(self.skill)},
        }
        self.save()
        self.vault.write_text(
            json.dumps(
                {
                    "version": 1,
                    "secrets": {
                        "model/demo": {
                            **self.source(self.key),
                            "state": "active",
                            "scope": "test",
                            "version": "v1",
                            "profiles": ["approved"],
                        }
                    },
                }
            )
        )
        self.vault.chmod(0o600)
        self.enterContext(
            patch.dict(os.environ, DIOS_SERVICE_PROFILES_FILE=str(self.file))
        )
        for name, value in {
            "runtime_scope": "test",
            "runtime_secrets_file": str(self.vault),
            "managed_runtime_user": "10001:10001",
            "diagent_service_image": "sha256:" + "f" * 64,
            "workspace_root": root,
            "host_workspace_root": "",
            "docker_network": "internal-service",
        }.items():
            self.enterContext(patch.object(settings, name, value))
        self.agent = Agent(
            id="test",
            model="demo",
            mode="service",
            skills=["check"],
            workspace_path=str(root / "workspace"),
        )

    @staticmethod
    def source(path):
        return {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }

    def save(self):
        self.config.write_text(json.dumps(self.template))
        self.config.chmod(0o644)
        self.skill.chmod(0o644)
        self.binding["config"] = self.source(self.config)
        self.file.write_text(
            json.dumps({"version": 1, "agents": {"test": self.binding}})
        )

    async def test_read_only_pinned_mounts_without_workspace_or_env(self):
        profile = service_profiles.checked_profile(self.agent)
        spec = await service_profiles.launch(self.agent, expected_digest=profile.digest)
        self.assertEqual(spec.command, ("python", "-m", "dual_agent", "service"))
        self.assertEqual(spec.network, "internal-service")
        self.assertTrue(spec.read_only_root)
        self.assertEqual(set(spec.environment), {"HOME", "DIOS_SERVICE_PROFILE_DIGEST"})
        self.assertEqual(
            {m.target: m.read_only for m in spec.mounts},
            {
                "/opt/dios/agent.json": True,
                "/opt/dios/skills/check/SKILL.md": True,
                "/run/secrets/model_key": True,
            },
        )
        self.assertFalse(Path(self.agent.workspace_path).exists())

    async def test_profile_and_secret_drift(self):
        initial = service_profiles.read_profile("test")
        self.template["base_url"] = "http://other:8080/v1"
        self.config.write_text(json.dumps(self.template))
        with self.assertRaisesRegex(RuntimeErrorCode, "SOURCE_CHANGED"):
            service_profiles.read_profile("test")
        self.save()
        with self.assertRaisesRegex(RuntimeErrorCode, "PROFILE_CHANGED"):
            await service_profiles.launch(self.agent, expected_digest=initial.digest)
        self.key.chmod(0o600)
        self.key.write_text(secrets.token_urlsafe())
        with self.assertRaisesRegex(RuntimeErrorCode, "SECRET_CONTENT_CHANGED"):
            await service_profiles.launch(self.agent)

    def test_rejects_unapproved_skills_and_links(self):
        self.template["skills"].append("other")
        self.save()
        with self.assertRaisesRegex(RuntimeErrorCode, "SKILLS_MISMATCH"):
            service_profiles.read_profile("test")
        self.template["skills"].pop()
        self.save()
        self.skill.unlink()
        self.skill.symlink_to(self.config)
        with self.assertRaisesRegex(RuntimeErrorCode, "SOURCE_INVALID"):
            service_profiles.read_profile("test")

    async def test_unbound_agent_and_denied_resources(self):
        with patch.dict(os.environ, DIOS_SERVICE_PROFILES_FILE=""):
            self.assertIsNone(await service_profiles.launch(self.agent))
            with self.assertRaisesRegex(RuntimeErrorCode, "PROFILE_REQUIRED"):
                await service_profiles.launch(self.agent, expected_digest="fixed")
        for prop, value in [
            ("model", "other"),
            ("skills", []),
            ("mode", "task"),
            ("env", {"OTHER": "value"}),
            ("mcp_server_ids", ["ambient"]),
        ]:
            with (
                patch.object(self.agent, prop, value),
                self.assertRaisesRegex(RuntimeErrorCode, "PROFILE_MISMATCH"),
            ):
                service_profiles.checked_profile(self.agent)
        for key, value in [
            ("diagent_service_image", "latest"),
            ("docker_network", "host"),
            ("docker_network", "none"),
            ("managed_runtime_user", "0:0"),
        ]:
            with (
                patch.object(settings, key, value),
                self.assertRaises(RuntimeErrorCode),
            ):
                await service_profiles.launch(self.agent)

    async def test_no_inline_credentials_or_other_gateway(self):
        for key, value in [
            ("api_key", "denied"),
            ("tool_gateway", "http://other:8000/other"),
            ("tool_gateway", None),
            ("base_url", "http://user:password@model:8080/"),
        ]:
            with (
                patch.dict(self.template, {key: value}),
                self.assertRaisesRegex(RuntimeErrorCode, "PROFILE_INVALID"),
            ):
                self.save()
                service_profiles.read_profile("test")
        self.template.update(skills=[], tools=[])
        self.template.pop("tool_gateway")
        self.binding["skills"] = {}
        self.agent.skills = []
        self.save()
        spec = await service_profiles.launch(self.agent)
        self.assertEqual(len(spec.mounts), 2)

    def test_template_boundaries_match_service_image(self):
        def validate(**fields):
            return service_profiles.Template.model_validate_json(
                json.dumps({**self.template, **fields})
            )

        validate(model="x" * 128, tools=["t" * 64], skills=["s" * 64])
        validate(
            tools=[f"t{i}" for i in range(64)], skills=[f"s{i}" for i in range(16)]
        )
        for bad in [
            {"model": "x" * 129},
            {"tools": ["t" * 65]},
            {"skills": ["s" * 65]},
            {"tools": [f"t{i}" for i in range(65)]},
            {"skills": [f"s{i}" for i in range(17)]},
            {"skills": ["Check"]},
            {"skills": ["bad--name"]},
            {"skills": ["bad_name"]},
            {"tools": ["a", "a"]},
            {"skills": ["a", "a"]},
            {"tools": ["a", "b"], "tool_limit": 1},
            {"tool_limit": 65},
            {"tool_limit": 0},
            {"tool_limit": True},
            {"base_url": "invalid"},
            *[
                {"tools": [name]}
                for name in (
                    "load_skill",
                    "dios_task_submit",
                    "dios_task_get",
                    "dios_task_list",
                )
            ],
        ]:
            with self.subTest(invalid=bad), self.assertRaises(ValueError):
                validate(**bad)

    def test_skill_metadata_and_size(self):
        header = "---\nname: check\ndescription: Check\n---\n"
        valid = header + "x" * (65536 - len(header))
        self.skill.write_text(valid)
        service_profiles.verify_skill(
            "check", service_profiles.Source(**self.source(self.skill))
        )
        for text in [
            "no header",
            header.replace("check", "other"),
            header.replace("Check", ""),
            valid + "x",
        ]:
            self.skill.write_text(text)
            with self.assertRaisesRegex(RuntimeErrorCode, "SKILL_INVALID"):
                service_profiles.verify_skill(
                    "check", service_profiles.Source(**self.source(self.skill))
                )
