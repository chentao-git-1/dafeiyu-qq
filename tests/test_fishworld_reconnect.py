"""Application-level FishWorld MCP recovery checks with an offline transport."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import anyio
import httpx
from mcp.types import CallToolResult, TextContent, Tool

import data.plugins

stage = Path(sys.argv.pop(1))
data.plugins.__path__ = [str(stage), *data.plugins.__path__]
from data.plugins.astrbot_plugin_fishworld import mcp_recovery
from data.plugins.astrbot_plugin_fishworld.core import StateStore
from data.plugins.astrbot_plugin_fishworld.main import FishWorldPlugin
from astrbot.core.agent.mcp_client import MCPClient, MCPTool
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.provider import func_tool_manager as ftm


class Reconnect(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = MCPClient()
        self.client._server_name = 'fish-world'
        self.client._mcp_server_config = {'active': True}
        self.client.tools = [Tool(name=name, inputSchema={'type': 'object'})
                             for name in ('world_do', 'world_now')]
        self.tools = {tool.name: MCPTool(tool, self.client, 'fish-world') for tool in self.client.tools}
        self.runtime = NS(client=self.client, shutdown_event=asyncio.Event(),
                          lifecycle_task=asyncio.get_running_loop().create_future())
        self.runtimes = {'fish-world': self.runtime}
        manager = NS(mcp_server_runtime_view=self.runtimes, get_func=self.tools.get)
        self.plugin = FishWorldPlugin(NS(get_llm_tool_manager=lambda: manager),
                                      {'enabled': True, 'watch_key': 'fwr_fixture'})
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.plugin.store = StateStore(Path(directory.name)/'state.json', time.time())
        self.plugin.store.data['binding'] = {'umo': 'qq:private:fixture', 'group_id': ''}
        self.plugin.next_fetch = self.plugin.next_delivery = float('inf')
        self.addAsyncCleanup(self.plugin.terminate)
        self.clock = 1000.0
        clock = patch.object(mcp_recovery, 'time', NS(monotonic=lambda: self.clock))
        clock.start()
        self.addCleanup(clock.stop)
        self.context = ContextWrapper(context=None, tool_call_timeout=3)

    async def poll(self):
        await self.plugin.check()
        task = self.plugin.mcp_recovery.task
        if task is not None:
            await task

    async def test_failed_write_is_never_replayed_and_new_read_works_after_recovery(self):
        # The old session may already have accepted this action before losing its response.
        old_call = AsyncMock(side_effect=anyio.ClosedResourceError())
        self.client.session = NS(call_tool=old_call)
        state = CallToolResult(content=[TextContent(type='text', text='fixture world state')])
        new_call = AsyncMock(return_value=state)
        healthy_session = NS(call_tool=new_call,
                             list_tools=AsyncMock(return_value=NS(tools=self.client.tools)))
        upstream_restored = False

        async def connect(config, name):
            self.assertEqual(name, 'fish-world')
            if not upstream_restored:
                request = httpx.Request('POST', 'https://fish.example.invalid')
                raise httpx.HTTPStatusError('502 Bad Gateway', request=request,
                                            response=httpx.Response(502, request=request))
            self.client.session = healthy_session
            self.client._connection_task = asyncio.get_running_loop().create_future()
            self.addCleanup(self.client._connection_task.cancel)

        handshake = AsyncMock(side_effect=connect)
        with patch.object(self.client, 'connect_to_server', handshake):
            with self.assertRaises(httpx.HTTPStatusError):
                await self.tools['world_do'].call(self.context, action='buy fixture')
            self.assertIsNone(self.client.session)
            self.assertEqual(handshake.await_count, 1)

            await self.poll()
            self.assertEqual(handshake.await_count, 2)
            # This fixture is a transient 502, not a quota or credential failure.
            self.clock += 3
            await self.poll()
            self.assertEqual(handshake.await_count, 2)
            self.clock += 1
            await self.poll()
            self.assertEqual(handshake.await_count, 3)
            upstream_restored = True
            self.clock += 7
            await self.poll()
            self.assertEqual(handshake.await_count, 3)
            self.clock += 1
            await self.poll()
            self.assertEqual(handshake.await_count, 4)
            new_call.assert_not_awaited()
            self.assertEqual(await self.tools['world_now'].call(self.context), state)
            for _ in range(3):
                self.clock += 300
                await self.poll()
            self.assertEqual(handshake.await_count, 4)

        self.assertEqual([call.kwargs['name'] for call in old_call.await_args_list], ['world_do'])
        self.assertEqual([call.kwargs['name'] for call in new_call.await_args_list], ['world_now'])

    async def test_overlapping_ticks_share_a_single_handshake(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        async def reconnect():
            entered.set()
            await release.wait()
            self.client.session = object()
            self.client._connection_task = asyncio.get_running_loop().create_future()
            self.addCleanup(self.client._connection_task.cancel)
        with patch.object(self.client, '_reconnect', new=AsyncMock(side_effect=reconnect)) as handshake:
            await self.plugin.check()
            await asyncio.wait_for(entered.wait(), timeout=1)
            await asyncio.gather(*(self.plugin.check() for _ in range(6)))
            self.assertEqual(handshake.await_count, 1)
            release.set()
            await self.poll()
            await self.poll()
            handshake.assert_awaited_once()

    async def test_discovery_failure_and_replacement_session_have_different_retry_behavior(self):
        partial = object()
        complete = object()
        owner = asyncio.get_running_loop().create_future()
        self.addCleanup(owner.cancel)

        async def fail_after_connect():
            self.client.session = partial
            self.client._connection_task = owner
            raise RuntimeError('fixture tool discovery failed')

        with patch.object(self.client, '_reconnect', new=AsyncMock(side_effect=fail_after_connect)) as handshake:
            await self.poll()
            self.assertIs(self.client.session, partial)
            self.clock += 30
            await self.poll()
            self.assertEqual(handshake.await_count, 2, 'an incomplete handshake still needs repair')

            # Native recovery or an administrator replaced the session on the same client.
            self.client.session = complete
            new_owner = asyncio.get_running_loop().create_future()
            self.client._connection_task = new_owner
            self.addCleanup(new_owner.cancel)
            self.clock += 1
            await self.poll()
            self.assertEqual(self.plugin.mcp_recovery.failures, 0)
            self.assertEqual(self.plugin.mcp_recovery.retry_at, 0)
            self.clock += 300
            await self.poll()
            self.assertEqual(handshake.await_count, 2, 'leave the healthy replacement untouched')
            self.assertIs(self.client.session, complete)

    async def test_healthy_disabled_stopping_and_unregistered_clients_are_untouched(self):
        other = MCPClient()
        other.tools = self.client.tools
        self.runtimes['other'] = NS(client=other, shutdown_event=asyncio.Event(),
                                    lifecycle_task=self.runtime.lifecycle_task)
        with patch.object(self.client, '_reconnect', new_callable=AsyncMock) as handshake, \
                patch.object(other, '_reconnect', new_callable=AsyncMock) as unrelated:
            self.client.session = object()
            owner = asyncio.get_running_loop().create_future()
            self.client._connection_task = owner
            await self.poll()
            self.client.session = None
            owner.cancel()
            self.client._connection_task = None
            self.plugin.store.data['paused'] = True
            await self.poll()
            self.plugin.store.data['paused'] = False
            self.plugin.config['enabled'] = False
            await self.poll()
            self.plugin.config['enabled'] = True
            self.client.active = False
            await self.poll()
            self.client.active = True
            self.runtime.shutdown_event.set()
            await self.poll()
            del self.runtimes['fish-world']
            await self.poll()
            handshake.assert_not_awaited()
            unrelated.assert_not_awaited()


class StartupRecovery(unittest.IsolatedAsyncioTestCase):
    """Real AstrBot lifecycle, synthetic configuration and in-process handshake only."""
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(ftm, "get_astrbot_data_path", return_value=str(root)))
        self.manager = ftm.FunctionToolManager()
        self.config = root / "mcp_server.json"
        self.entry = {"active": True, "url": "https://fixture.invalid/mcp"}
        self.configure({"fish-world": self.entry})
        ready = asyncio.get_running_loop().create_future()
        ready.set_result(None)
        self.provider = NS(_mcp_init_task=ready, llm_tools=self.manager)
        context = NS(get_llm_tool_manager=lambda: self.provider.llm_tools, provider_manager=self.provider)
        self.plugin = FishWorldPlugin(context, {"enabled": True, "watch_key": "fwr_fixture"})
        self.plugin.store = StateStore(root/"state.json", time.time())
        self.plugin.store.data["binding"] = {"umo": "qq:private:fixture", "group_id": ""}
        self.plugin.next_fetch = self.plugin.next_delivery = float("inf")
        self.recovery = self.plugin.mcp_recovery
        self.clock = 1000.
        self.enterContext(patch.object(mcp_recovery, "time", NS(monotonic=lambda: self.clock, time=time.time)))
        self.names = ["world_now", "world_do", *(f"fixture_{i}" for i in range(9))]
        self.tools = [Tool(name=n, inputSchema={"type":"object"}) for n in self.names]
        self.dispatch = AsyncMock(side_effect=AssertionError("recovery must not invoke a tool"))
        self.discover = AsyncMock(return_value=NS(tools=self.tools))
        self.handshakes = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()

        async def connect(client, cfg, name):
            self.handshakes.append((name, cfg))
            self.entered.set()
            await self.release.wait()
            client.session = NS(list_tools=self.discover, call_tool=self.dispatch)

        self.enterContext(patch.object(MCPClient, "_do_connect", connect))
        self.addAsyncCleanup(self.manager.disable_mcp_server, "fish-world")
        self.addAsyncCleanup(self.plugin.terminate)

    def configure(self, servers):
        self.config.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")

    async def poll(self):
        await self.plugin.check()
        if self.recovery.task is not None:
            await asyncio.wait_for(asyncio.shield(self.recovery.task), 3)

    async def test_missing_after_real_manager_startup_failure(self):
        original = self.config.read_bytes()
        with patch.object(MCPClient, "connect_to_server", AsyncMock(side_effect=ConnectionError("fixture"))):
            summary = await self.manager.init_mcp_clients()
        self.assertEqual(summary.failed, ["fish-world"])
        self.assertNotIn("fish-world", self.manager.mcp_server_runtime_view)
        self.assertIsNone(self.manager.get_func("world_now"))
        await self.poll()
        self.assertEqual(self.handshakes, [("fish-world", self.entry)])
        self.assertEqual([tool.name for tool in self.manager.func_list], self.names)
        self.assertIs(self.recovery.client, self.manager.get_func("world_now").mcp_client)
        self.assertTrue(self.recovery.refresh)
        self.recovery.refresh = False
        await self.poll()
        self.assertFalse(self.recovery.refresh)
        self.assertEqual(self.config.read_bytes(), original)
        self.discover.assert_awaited_once()
        self.dispatch.assert_not_awaited()

    async def test_untouched_missing_disabled_and_unrelated_services(self):
        with patch.object(ftm, "get_astrbot_data_path", return_value=str(self.config.parent/"missing")):
            await self.poll()
            self.assertFalse((self.config.parent/"missing").exists())
        for entry in (None, {}, dict(self.entry, active=False), dict(self.entry, active="false")):
            self.clock += 31
            self.configure({"unrelated": self.entry, "fish-world": entry})
            before = self.config.read_bytes()
            await self.poll()
            self.assertEqual(self.config.read_bytes(), before)
        self.clock += 31
        self.configure({"unrelated": self.entry, "fish-world": self.entry})
        self.plugin.config["enabled"] = False
        await self.poll()
        self.plugin.config["enabled"] = True
        self.plugin.store.data["paused"] = True
        await self.poll()
        self.plugin.store.data["paused"] = False
        self.plugin.store.data["binding"] = None
        await self.poll()
        self.assertFalse(self.handshakes)

    async def test_framework_initialization_and_existing_runtime_are_not_raced(self):
        ready = self.provider._mcp_init_task
        pending = asyncio.get_running_loop().create_future()
        self.provider._mcp_init_task = None
        await self.poll()
        self.provider._mcp_init_task = pending
        await self.poll()
        pending.cancel()
        await self.poll()
        self.provider._mcp_init_task = ready
        self.manager._mcp_starting.add("fish-world")
        await self.poll()
        self.manager._mcp_starting.clear()
        self.assertFalse(self.handshakes)
        self.release.clear()
        task = asyncio.create_task(self.manager.enable_mcp_server("fish-world", self.entry))
        await asyncio.wait_for(self.entered.wait(), 2)
        await self.plugin.check()
        self.assertIsNone(self.recovery.task)
        self.release.set()
        await task
        await self.poll()
        self.assertEqual(len(self.handshakes), 1)
        self.assertIs(self.recovery.client, self.manager.mcp_client_dict["fish-world"])

    async def test_one_handshake_across_ticks_and_cleanup_after_success(self):
        self.release.clear()
        await self.plugin.check()
        task = self.recovery.task
        await asyncio.wait_for(self.entered.wait(), 2)
        await asyncio.gather(*(self.plugin.check() for _ in range(5)))
        self.assertIs(self.recovery.task, task)
        self.assertEqual(len(self.handshakes), 1)
        self.assertFalse(self.recovery.refresh)
        self.release.set()
        await task
        client = self.recovery.client
        self.assertTrue(self.recovery.refresh)
        await self.recovery.close()
        self.assertNotIn("_run_connection", vars(client))
        self.assertIs(self.manager.mcp_client_dict["fish-world"], client)
        self.dispatch.assert_not_awaited()

    async def test_unbind_or_close_cancels_our_pending_lifecycle(self):
        self.release.clear()
        await self.plugin.check()
        await asyncio.wait_for(self.entered.wait(), 2)
        runtime = self.manager.mcp_server_runtime_view["fish-world"]
        task = self.recovery.task
        self.plugin.store.data["binding"] = None
        await self.plugin.check()
        await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(task.cancelled())
        self.assertTrue(runtime.lifecycle_task.done())
        self.assertNotIn("fish-world", self.manager.mcp_server_runtime_view)
        self.assertFalse(self.recovery.refresh)
        self.plugin.store.data["binding"] = {"umo":"qq:private:second", "group_id":""}
        self.entered.clear()
        await self.plugin.check()
        await asyncio.wait_for(self.entered.wait(), 2)
        await self.recovery.close()
        self.assertNotIn("fish-world", self.manager.mcp_server_runtime_view)
        self.assertNotIn("fish-world", self.manager._mcp_starting)
        self.assertFalse(self.manager.func_list)
        self.dispatch.assert_not_awaited()

    async def test_disable_or_rebind_while_connecting_never_adopts_the_result(self):
        for change in ("config", "binding"):
            self.configure({"fish-world":self.entry})
            self.clock += 31
            self.release.clear()
            self.entered.clear()
            await self.plugin.check()
            await asyncio.wait_for(self.entered.wait(), 2)
            if change == "config":
                self.configure({"fish-world":dict(self.entry,active=False)})
            else:
                self.plugin.store.data["binding"] = dict(self.plugin.store.data["binding"])
            self.release.set()
            await self.recovery.task
            self.assertIsNone(self.recovery.client)
            self.assertFalse(self.recovery.refresh)
            self.assertNotIn("fish-world", self.manager.mcp_server_runtime_view)
            self.assertFalse(self.manager.func_list)

    async def test_admin_runtime_wins_without_being_stopped(self):
        enable = self.manager.enable_mcp_server
        async def concurrent(name, cfg, **kwargs):
            await enable(name, cfg)
            await enable(name, cfg, **kwargs)
        with patch.object(self.manager, "enable_mcp_server", concurrent):
            await self.poll()
        runtime = self.manager.mcp_server_runtime_view["fish-world"]
        self.assertFalse(runtime.shutdown_event.is_set())
        await self.poll()
        self.assertIs(self.recovery.client, runtime.client)
        self.assertEqual(len(self.handshakes), 1)

    async def test_binding_change_before_start_and_before_adoption(self):
        await self.plugin.check()
        self.plugin.store.data["paused"] = True
        await self.recovery.task
        self.assertFalse(self.handshakes)
        self.plugin.store.data["paused"] = False
        enabled = asyncio.Event()
        real = self.manager.enable_mcp_server
        async def hold(*args, **kwargs):
            await real(*args, **kwargs)
            enabled.set()
            await asyncio.Event().wait()
        with patch.object(self.manager, "enable_mcp_server", hold):
            await self.plugin.check()
            await asyncio.wait_for(enabled.wait(), 2)
            self.plugin.store.data["binding"] = {"umo":"qq:private:replacement", "group_id":""}
            await self.plugin.check()
            self.assertIsNone(self.recovery.client)
            await self.recovery.close()
        self.assertNotIn("fish-world", self.manager.mcp_server_runtime_view)
        self.assertFalse(self.manager.func_list)
        self.assertFalse(self.recovery.refresh)

    async def test_dial_failure_quota_backoff_and_incomplete_discovery(self):
        with patch.object(MCPClient, "_do_connect", AsyncMock(side_effect=TimeoutError("fixture-only"))), \
                patch.object(mcp_recovery.logger, "warning") as warning:
            await self.poll()
            self.assertNotIn("fixture-only", str(warning.call_args_list))
        self.assertEqual(self.recovery.retry_at, self.clock + 4)
        self.assertNotIn("fish-world", self.manager.mcp_server_runtime_view)
        self.clock += 3
        await self.poll()
        self.assertFalse(self.handshakes)
        self.clock += 1
        request = httpx.Request("GET", self.entry["url"])
        refusal = httpx.HTTPStatusError("fixture", request=request,
            response=httpx.Response(429, request=request, headers={"Retry-After":"90"}))
        self.discover.side_effect = refusal
        await self.poll()
        self.assertEqual(self.recovery.retry_at, self.clock + 90)
        self.clock += 89
        await self.poll()
        self.discover.assert_awaited_once()
        self.clock += 1
        self.discover.side_effect = None
        self.discover.return_value = NS(tools=[])
        await self.poll()
        self.assertNotIn("fish-world", self.manager.mcp_server_runtime_view)
        self.assertFalse(self.recovery.refresh)
        self.assertEqual(self.recovery.failures, 3)
        self.clock = self.recovery.retry_at
        self.discover.return_value = NS(tools=self.tools)
        await self.poll()
        self.assertTrue(self.recovery.refresh)
        self.assertEqual((self.recovery.failures, self.recovery.retry_at), (0,0))
        self.dispatch.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
