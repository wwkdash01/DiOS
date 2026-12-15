"""MCP client coverage for public admission and deployment observations."""

import json
import unittest
from urllib.parse import parse_qs, urlsplit

import test_platform as fixtures
from dios_platform_mcp import approvals, controls, images


async def full_discovery(f):
    f.binding["controls"] = sorted(controls.NAMES | approvals.NAMES | {images.NAME})
    # Discovery deliberately has no signing key or authority to approve.
    f.binding["approval"] = {}
    f.save()
    async with f.session() as client:
        return (await client.list_tools()).model_dump(by_alias=True, exclude_none=True)


class ImageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        f = self.f = fixtures.PlatformTests()
        f.addCleanup = self.addCleanup
        f.addAsyncCleanup = self.addAsyncCleanup
        await f.asyncSetUp()
        self.row = dict(
            id="one",
            profile_id="p",
            revision_ref="rev",
            image="sha256:" + "1" * 64,
            profile_digest="a" * 64,
            version=3,
            state="passed",
            activation="separate_approval_required",
            platform="linux/arm64",
            finished_at=10,
            cases=["private"],
            signed="private",
            runner_token="private",
        )
        original = f.respond
        self.count = 0
        self.change = False

        def respond(url):
            path = urlsplit(url)
            if path.path == "/api/os/runtime/approved-images":
                self.count += 1
                params = parse_qs(path.query)
                if self.change and self.count > 1:
                    return 200, dict(items=[], next_after=None)
                if "after" in params:
                    return 200, dict(items=[dict(self.row, id="two")], next_after=None)
                return 200, dict(
                    items=[self.row],
                    next_after="one" if params.get("limit") == ["1"] else None,
                )
            return original(url)

        f.respond = respond

    async def test_visible_pointer_and_page(self):
        f = self.f
        async with f.session():
            await f.call("list_approved_images", error="CONTROL_NOT_GRANTED")
            f.binding["controls"] = [images.NAME]
            f.save()
            first = await f.call("list_approved_images", dict(limit=1))
            self.assertEqual(
                first["items"][0]["deployment_observation"],
                dict(state="ready", reason="ACTIVE_BINDING_MATCHES"),
            )
            self.row["revision_ref"] = "other"
            next_page = await f.call(
                "list_approved_images", dict(limit=1, after=first["next_after"])
            )
            self.assertIsNone(next_page["next_after"])
            self.assertEqual(
                next_page["items"][0]["deployment_observation"]["reason"],
                "DIFFERENT_ACTIVE_REVISION",
            )
            self.row.update(revision_ref="rev", profile_digest="b" * 64)
            mismatch = await f.call("list_approved_images")
            self.assertEqual(
                mismatch["items"][0]["deployment_observation"]["reason"],
                "PROFILE_DIGEST_MISMATCH",
            )

    async def test_closed_inputs_revocation_and_recheck(self):
        f = self.f
        f.binding["controls"] = [images.NAME]
        f.save()
        async with f.session():
            for args in (
                dict(url="bad"),
                dict(after="../internal"),
                dict(limit=51),
                dict(action="revoke"),
                dict(version=1),
            ):
                await f.call("list_approved_images", args, "INVALID_ARGUMENTS")
            self.assertEqual(self.count, 0)
            self.change = True
            await f.call("list_approved_images", error="ADMISSIONS_CHANGED")
            self.change = False
            self.row["profile_id"] = "other"
            await f.call("list_approved_images", error="ADMISSION_NOT_VISIBLE")
            self.row["state"] = "failed"
            await f.call("list_approved_images", error="ADMISSION_MISMATCH")

    async def test_full_discovery(self):
        result = await full_discovery(self.f)
        self.assertEqual(len(result["tools"]), 13)
        self.assertTrue(
            next(x for x in result["tools"] if x["name"] == images.NAME)["annotations"][
                "readOnlyHint"
            ]
        )

        if __name__ == "__main__":
            print(json.dumps(result, indent=2))


if __name__ == "__main__":
    unittest.main(defaultTest="ImageTests.test_full_discovery")
