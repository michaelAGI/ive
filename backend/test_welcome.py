"""Isolated welcome checks. Never invoke a real login or read a user's credentials."""
import asyncio
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from test_quick_start import FakeRequest, payload, server_objects


class WelcomeTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = server_objects(
            "local_agent_login_status", "create_workspace", shutil=shutil, _Path=Path,
            is_active_cli=lambda cli: cli in {"claude", "codex"},
            _local_owner_only=lambda request: request.get("denied"),
        )

    async def check(self, cli, denied=None):
        request = FakeRequest(match_info={"cli_type": cli})
        request["denied"] = denied
        return await self.server.local_agent_login_status(request)

    async def test_only_local_owners_can_check_supported_agents(self):
        with patch.object(shutil, "which", return_value=None) as which:
            denied = web.json_response({"error": "forbidden"}, status=403)
            self.assertIs(await self.check("codex", denied), denied)
            self.assertEqual((await self.check("other")).status, 400)
            which.assert_not_called()
            self.assertEqual(payload(await self.check("claude")), {"status": "missing"})

    async def test_no_status_output_leaves_the_process(self):
        with patch.object(shutil, "which", return_value="/isolated/tool"), \
                patch("ive_cli_profile.runtime_home_for_cli", return_value=Path.home()), \
                patch.object(asyncio, "create_subprocess_exec") as spawn:
            for cli, args, code, expected in [
                ("claude", ("auth", "status"), 0, "signed_in"),
                ("codex", ("login", "status"), 1, "signed_out"),
                ("claude", ("auth", "status"), 127, "unknown"),
            ]:
                spawn.return_value = Mock(returncode=code, wait=AsyncMock(return_value=code))
                self.assertEqual(payload(await self.check(cli)), {"status": expected})
                spawn.assert_awaited_with(
                    "/isolated/tool", *args, cwd=str(Path.home()),
                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )

    async def test_isolated_profile_or_hung_tool_never_reports_ready(self):
        with patch.object(shutil, "which", return_value="/isolated/tool"), \
                patch("ive_cli_profile.runtime_home_for_cli", return_value=Path.home() / "sandbox") as profile, \
                patch.object(asyncio, "create_subprocess_exec") as spawn:
            self.assertEqual(payload(await self.check("codex")), {"status": "unknown"})
            spawn.assert_not_called()
            profile.return_value = Path.home()
            proc = Mock(returncode=None, wait=AsyncMock(side_effect=[asyncio.TimeoutError(), -9]))
            spawn.return_value = proc
            self.assertEqual(payload(await self.check("codex")), {"status": "unknown"})
            proc.kill.assert_called_once()
            self.assertEqual(proc.wait.await_count, 2)

    async def test_new_project_does_not_reuse_an_existing_directory_or_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = root / "keep"
            marker.write_text("unchanged")
            for path in (root, marker):
                result = await self.server.create_workspace(FakeRequest({
                    "path": str(path), "new_project_folder": True,
                }))
                self.assertEqual(result.status, 409)
                self.assertEqual(payload(result)["code"], "folder_exists")
            self.assertEqual(marker.read_text(), "unchanged")
