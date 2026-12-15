"""External observations cannot release a candidate or override other policy gates."""

import asyncio
import hashlib
import json
import os
import secrets
import time
import unittest
from unittest.mock import patch

import test_technical_releases as releases
from app.runtime.database import RuntimeErrorCode
from app.runtime.execution_revisions import load_profile
from app.runtime.image_admission.contract import CHECKS
from app.runtime.image_admission.manager import Admissions
from joserfc import jwt
from joserfc.jwk import ECKey


class AdmissionTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = releases.TechnicalReleaseTests.asyncTearDown
    execute = releases.TechnicalReleaseTests.execute
    evaluate = releases.TechnicalReleaseTests.evaluate
    promotion = releases.TechnicalReleaseTests.promotion
    path = "/api/os/runtime/image-admissions"

    async def asyncSetUp(self):
        await releases.TechnicalReleaseTests.asyncSetUp(self)
        await releases.TechnicalReleaseTests.setup_technical(self)
        self.key = ECKey.generate_key()
        self.machine = secrets.token_urlsafe()
        self.file = self.root / "admission.json"
        _, profile, spec, _, _ = await load_profile(self.db, "one", self.revision)
        self.config = {
            "version": 1,
            "scope": "one",
            "fixture_image": "sha256:" + "2" * 64,
            "runner_public_key": self.key.as_pem(private=False).decode(),
            "runner_token_sha256": hashlib.sha256(self.machine.encode()).hexdigest(),
            "candidates": [
                {
                    "id": "demo",
                    "revision_ref": self.revision,
                    "profile_id": profile,
                    "image": spec.image,
                    "profile_digest": spec.fingerprint(),
                }
            ],
        }
        self.file.write_text(json.dumps(self.config))
        self.enterContext(
            patch.dict(os.environ, DIOS_IMAGE_ADMISSION_FILE=str(self.file))
        )
        self.manager = Admissions(self.db, "one")
        self.original_now = self.db.now
        self.clock = self.enterContext(
            patch.object(self.db, "now", return_value=time.time() - 111)
        )

    async def queue(self):
        await self.manager.command("demo", "start", 0, "first")
        return await self.manager.claim()

    def sign(self, job, change=None, key=None):
        facts = {k: {"facts": dict(v)} for k, (_, v) in CHECKS.items()}
        facts["T03"]["facts"].update(exit=143, elapsed_ms=61700, late_ms=110000)
        claim = {
            "job": dict(job),
            "observed_image": job["image"],
            "platform": "linux/arm64",
            "started_at": job["issued_at"],
            "finished_at": job["issued_at"] + 111,
            "observations": facts,
        }
        if change:
            change(claim)
        self.clock.return_value = job["issued_at"] + 111
        return jwt.encode({"alg": "ES256"}, claim, key or self.key)

    async def test_claim_and_report_are_machine_only_and_not_activation(self):
        command = {"expected_version": 0, "idempotency_key": "first"}
        response = await self.client.post(
            self.path + "/demo/start", json=command, headers=self.headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["state"], "queued")
        self.assertEqual(
            (
                await self.client.post(
                    self.path + "/runner/claim", headers=self.headers
                )
            ).status_code,
            401,
        )
        runner = {"Authorization": "Bearer " + self.machine}
        first = await self.client.post(self.path + "/runner/claim", headers=runner)
        job = first.json()["job"]
        self.assertIsNone(
            (
                await self.client.post(self.path + "/runner/claim", headers=runner)
            ).json()["job"]
        )
        signed = self.sign(job)
        for _ in range(2):
            receipt = await self.client.post(
                self.path + "/runner/demo/report",
                headers=runner,
                json={"signed": signed},
            )
            self.assertEqual(receipt.json(), {"version": 3, "state": "passed"})
        result = (
            await self.client.get(self.path + "/demo", headers=self.headers)
        ).json()
        self.assertEqual(len(result["cases"]), 16)
        self.assertNotIn("signed", result)
        self.assertEqual((await self.manager.show("demo", 1))["state"], "queued")
        public = (
            await self.client.get(
                "/api/os/runtime/approved-images", headers=self.headers
            )
        ).json()
        self.assertEqual(public["items"][0]["activation"], "separate_approval_required")
        self.assertNotIn("cases", public["items"][0])
        with self.assertRaisesRegex(RuntimeErrorCode, "ENVIRONMENT_PROMOTION_REQUIRED"):
            await self.deploy.request(
                "test-agent", self.revision, "no-promotion", 0, "actor", {"payload": {}}
            )

    async def test_wrong_key_claim_digest_and_missing_evidence(self):
        job = await self.queue()
        for invalid in [
            self.sign(job, key=ECKey.generate_key()),
            self.sign(job, lambda x: x.update(observed_image="sha256:" + "9" * 64)),
            self.sign(job, lambda x: x["job"].update(challenge="a" * 64)),
            self.sign(job, lambda x: x["observations"].pop("T03")),
            self.sign(job, lambda x: x.update(state="passed")),
        ]:
            with self.assertRaises(RuntimeErrorCode):
                await self.manager.finish("demo", invalid)
        result = await self.manager.finish(
            "demo",
            self.sign(
                job, lambda x: x["observations"]["T03"]["facts"].pop("elapsed_ms")
            ),
        )
        self.assertEqual(result["state"], "inconclusive")
        self.assertTrue(result["retryable"])
        self.assertFalse((await self.manager.listing("", 30, self.console))["items"])

    async def test_failed_tool_facts_and_retry_cannot_mix_attempts(self):
        job = await self.queue()
        signed = self.sign(
            job,
            lambda x: x["observations"]["S03"]["facts"].update(calls=0),
        )
        result = await self.manager.finish("demo", signed)
        self.assertEqual(result["state"], "failed")
        with self.assertRaisesRegex(RuntimeErrorCode, "VERSION_CONFLICT"):
            await self.manager.command("demo", "retry", 2, "wrong")
        await asyncio.gather(
            *(self.manager.command("demo", "retry", 3, "same") for _ in range(2))
        )
        other = await self.manager.claim()
        self.assertNotEqual(job["challenge"], other["challenge"])
        with self.assertRaises(RuntimeErrorCode):
            await self.manager.finish("demo", signed)
        self.assertEqual(
            (await self.manager.finish("demo", self.sign(other)))["state"], "passed"
        )

    async def test_publish_and_activation_recheck_even_after_file_removed(self):
        passed = await self.evaluate()
        with self.assertRaisesRegex(RuntimeErrorCode, "IMAGE_ADMISSION_REQUIRED"):
            await self.promotion(passed, key="blocked")
        job = await self.queue()
        await self.manager.finish("demo", self.sign(job))
        await self.promotion(passed, key="permitted")
        await self.execute()
        await self.manager.command("demo", "revoke", 3, "revoke")
        with patch.dict(os.environ, DIOS_IMAGE_ADMISSION_FILE=""):
            result = await self.deploy.reconcile("test-agent")
        self.assertIsNone(result["status"]["active_revision_id"])
        self.assertEqual(result["status"]["error"], "IMAGE_ADMISSION_REQUIRED")

    async def test_registration_cannot_substitute_an_image(self):
        self.config["candidates"][0]["image"] = "sha256:" + "b" * 64
        self.file.write_text(json.dumps(self.config))
        with self.assertRaisesRegex(RuntimeErrorCode, "IMAGE_REVISION_MISMATCH"):
            await Admissions(self.db, "one").command("demo", "start", 0, "start")

    async def test_timeout_elapsed_claims_and_inconsistent_answers_are_not_proof(self):
        from app.runtime.image_admission.contract import verify

        job = await self.queue()
        for box, calls in [(27, 0), (99, 1)]:
            signed = self.sign(
                job,
                lambda x, box=box, calls=calls: x["observations"]["S03"][
                    "facts"
                ].update(answer=box, calls=calls),
            )
            self.assertEqual(
                verify(signed, job, self.manager.config, self.clock.return_value)[
                    "state"
                ],
                "failed",
            )
        impossible = self.sign(
            job, lambda x: x.update(finished_at=job["issued_at"] + 1)
        )
        self.assertEqual(
            (await self.manager.finish("demo", impossible))["state"], "inconclusive"
        )

    async def test_missing_runner_expiry_rotation_and_no_raw_report(self):
        job = await self.queue()
        self.clock.return_value = job["deadline"] + 1
        self.assertEqual(
            (await self.manager.show("demo"))["reason"], "IMAGE_RUNNER_EXPIRED"
        )
        await self.manager.command("demo", "retry", 2, "next")
        job = await self.manager.claim()
        signed = self.sign(job)
        await self.manager.finish("demo", signed)
        for suffix in ["", "/demo"]:
            raw = await self.client.get(
                "/api/os/runtime/technical/records/image_admission" + suffix,
                headers=self.headers,
            )
            self.assertEqual(raw.status_code, 404)
            self.assertNotIn(signed, raw.text)
        self.clock.return_value += 86401
        self.assertEqual(
            (await self.manager.show("demo"))["reason"], "IMAGE_EVIDENCE_EXPIRED"
        )
        self.config["runner_public_key"] = (
            ECKey.generate_key().as_pem(private=False).decode()
        )
        self.file.write_text(json.dumps(self.config))
        self.assertEqual(
            (await Admissions(self.db, "one").show("demo"))["reason"],
            "IMAGE_EVIDENCE_INVALID",
        )

    async def test_removed_catalog_cannot_bypass_a_valid_guard(self):
        passed = await self.evaluate()
        job = await self.queue()
        await self.manager.finish("demo", self.sign(job))
        with (
            patch.dict(os.environ, DIOS_IMAGE_ADMISSION_FILE=""),
            self.assertRaisesRegex(RuntimeErrorCode, "IMAGE_ADMISSION_REQUIRED"),
        ):
            await self.promotion(passed, key="missing")

    async def test_revoked_stops_activation_with_fresh_catalog(self):
        passed = await self.evaluate()
        job = await self.queue()
        await self.manager.finish("demo", self.sign(job))
        await self.promotion(passed, key="valid")
        await self.execute()
        await self.manager.command("demo", "revoke", 3, "cancel")
        result = await self.deploy.reconcile("test-agent")
        self.assertEqual(result["status"]["error"], "IMAGE_ADMISSION_REQUIRED")
        self.assertIsNone(result["status"]["active_revision_id"])

    async def test_principal_sees_only_approved_readable_profiles(self):
        from unittest.mock import Mock

        provider = Mock()
        provider.authenticate.return_value = {"subject": "reader"}
        headers = {"Authorization": "Bearer reader"}
        job = await self.queue()
        await self.manager.finish("demo", self.sign(job))
        with patch.object(
            self.console.policy, "identity_provider", return_value=provider
        ):
            provider.current.return_value = {"profiles": {}}
            path = "/api/os/runtime/approved-images"
            self.assertFalse(
                (await self.client.get(path, headers=headers)).json()["items"]
            )
            provider.current.return_value = {
                "profiles": {"review": {"actions": ["run.read"]}}
            }
            visible = (await self.client.get(path, headers=headers)).json()["items"]
            self.assertEqual([x["id"] for x in visible], ["demo"])
            self.assertNotIn("cases", visible[0])
            self.assertEqual(
                (
                    await self.client.get(self.path + "/demo", headers=headers)
                ).status_code,
                403,
            )
            attempt = await self.client.post(
                self.path + "/demo/revoke",
                headers=headers,
                json={"expected_version": 3, "idempotency_key": "denied"},
            )
            self.assertEqual(attempt.status_code, 403)
            await self.manager.command("demo", "revoke", 3, "revoked")
            self.assertFalse(
                (await self.client.get(path, headers=headers)).json()["items"]
            )

    async def test_timeout_requires_worker_bound_partial_and_post_delay_recheck(self):
        from app.runtime.image_admission.contract import verify

        job = await self.queue()
        for change in (
            {"calls_before": 0},
            {"calls": 2},
            {"dispatches": 2},
            {"exit": 0},
            {"tool_state": "succeeded"},
            {"after_state": "succeeded"},
            {"layer": "dispatch"},
            {"artifact": True},
            {"late_artifact": True},
            {"delivered": True},
            {"partial_bound": False},
            {"reconciliation_required": False},
            {"elapsed_ms": 30000},
            {"elapsed_ms": 110001},
            {"late_ms": 60000},
            {"timeout_seconds": 120},
            {"calls": True},
        ):
            with self.subTest(change=change):
                signed = self.sign(
                    job,
                    lambda data, change=change: data["observations"]["T03"][
                        "facts"
                    ].update(change),
                )
                result = verify(
                    signed, job, self.manager.config, self.clock.return_value
                )
                self.assertEqual(result["state"], "failed")
        for missing in (
            "exit",
            "late_ms",
            "after_state",
            "calls",
            "reconciliation_required",
        ):
            signed = self.sign(
                job,
                lambda data, missing=missing: data["observations"]["T03"]["facts"].pop(
                    missing
                ),
            )
            self.assertEqual(
                verify(signed, job, self.manager.config, self.clock.return_value)[
                    "state"
                ],
                "inconclusive",
            )
        self.assertEqual(
            (await self.manager.finish("demo", self.sign(job)))["state"], "passed"
        )

    async def test_old_suite_and_old_receipts_never_authorize(self):
        from app.runtime.image_admission.manager import item

        job = await self.queue()
        old = dict(
            job,
            suite="dual-mode-v1",
            contract_digest="b67558cc888b1fa4566af48e5ad96a4d29803474b997445fdd0c114eab70f479",
        )
        signed = self.sign(old)
        with self.assertRaisesRegex(
            RuntimeErrorCode, "INVALID_IMAGE_SIGNATURE_OR_BINDING"
        ):
            await self.manager.finish("demo", signed)
        candidate = self.manager.candidate("demo")
        row = {
            "version": 3,
            "document": {
                "candidate": candidate.model_dump(),
                "state": "reported",
                "job": old,
                "signed": signed,
            },
        }
        stale = item(self.manager.config, candidate, row, self.clock.return_value)
        self.assertEqual(stale["reason"], "IMAGE_EVIDENCE_INVALID")
        self.assertTrue(stale["retryable"])
        altered = self.sign(
            job, lambda data: data["job"].update(contract_digest=old["contract_digest"])
        )
        with self.assertRaisesRegex(
            RuntimeErrorCode, "INVALID_IMAGE_SIGNATURE_OR_BINDING"
        ):
            await self.manager.finish("demo", altered)
