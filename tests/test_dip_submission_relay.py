import ast
import asyncio
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from dip_signing_support import signed_worker_env


@unittest.skipUnless(os.getenv('UNICARE_SDK_ROOT'), 'requires explicit SDK checkout')
class DIPSubmissionRelayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sdk = Path(os.environ['UNICARE_SDK_ROOT']).resolve()
        self.service = sdk.parents[1]/'services/platform/data_api'
        self.enterContext(patch.object(sys, 'path', [str(sdk), str(sdk.parents[1]), str(self.service), *sys.path]))
        from app.projections import dip_submission_entry
        from unicare_sdk.data.semantics.dip_test_release import CONFIG_KEYS
        self.module = dip_submission_entry
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = {key: 'test' for key in CONFIG_KEYS}
        config.update(DIP_OPENCHS_URL='http://127.0.0.1:8888', DIP_OPENCHS_ARTIFACT_HASH='a'*64)
        env, _, _ = signed_worker_env(directory, config)
        self.env = env | {'DIP_SUBMISSION_RELAY_ENABLED': 'true',
                          'DIP_SUBMISSION_DATABASE_URL': 'postgresql+asyncpg://test@localhost/test',
                          'NATS_URL': 'nats://localhost:4222'}

    async def test_disabled_needs_no_connections_or_signature(self):
        with patch.object(self.module, 'create_async_engine') as create:
            await self.module.run_dip_submission_relay({})
            with self.assertRaises(ValueError):
                await self.module.run_dip_submission_relay({'DIP_SUBMISSION_RELAY_ENABLED': 'invalid'})
            create.assert_not_called()

    async def test_invalid_signature_and_source_settings_fail_before_connection(self):
        for change in ({'DIP_TEST_KEY_ID': 'wrong'}, {'DIP_SUBMISSION_DATABASE_URL': 'sqlite:///test'},
                       {'DIP_SUBMISSION_RELAY_POLL_SECONDS': 'nan'}, {'DIP_SUBMISSION_RELAY_POLL_SECONDS': '0'},
                       {'DIP_SUBMISSION_RELAY_POLL_SECONDS': '61'}, {'NATS_URL': ''}):
            with self.subTest(change=next(iter(change))), patch.object(self.module, 'create_async_engine') as create:
                with self.assertRaises(ValueError):
                    await self.module.run_dip_submission_relay(self.env | change)
                create.assert_not_called()

    async def test_connection_failure_closes_engine_and_does_not_expose_secret(self):
        engine = SimpleNamespace(dispose=AsyncMock())
        with patch.object(self.module, 'create_async_engine', return_value=engine), \
             patch.dict(sys.modules, {'nats': SimpleNamespace(connect=AsyncMock(side_effect=RuntimeError('SECRET-DSN')))}), \
             self.assertLogs(self.module.log, level='ERROR') as logs:
            with self.assertRaises(RuntimeError) as error:
                await self.module.run_dip_submission_relay(self.env, stop_event=asyncio.Event())
        self.assertNotIn('SECRET', str(error.exception))
        self.assertNotIn('SECRET', ''.join(logs.output))
        engine.dispose.assert_awaited_once()

    async def test_transient_database_error_retries_and_stop_interrupts_poll(self):
        stopped = asyncio.Event()
        calls = []
        async def relay(_):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError('SECRET-SQL')
            stopped.set()
            return False
        box = SimpleNamespace(producer=SimpleNamespace(release=SimpleNamespace(check_time=Mock())), relay_once=relay)
        with self.assertLogs(self.module.log, level='ERROR') as logs:
            await asyncio.wait_for(self.module.relay_loop(box, None, stopped, .01), 1)
        self.assertEqual(len(calls), 2)
        self.assertNotIn('SECRET', ''.join(logs.output))

    async def test_expiry_exits_instead_of_polling_forever(self):
        box = SimpleNamespace(producer=SimpleNamespace(release=SimpleNamespace(
            check_time=Mock(side_effect=ValueError('expired')))), relay_once=AsyncMock())
        with self.assertRaises(ValueError):
            await self.module.relay_loop(box, None, asyncio.Event(), .01)
        box.relay_once.assert_not_awaited()

    async def test_cancellation_propagates_during_delivery(self):
        entered = asyncio.Event()
        async def relay(_):
            entered.set()
            await asyncio.Event().wait()
        box = SimpleNamespace(producer=SimpleNamespace(release=SimpleNamespace(check_time=Mock())), relay_once=relay)
        task = asyncio.create_task(self.module.relay_loop(box, None, asyncio.Event(), .01))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_actual_worker_dispatch_selects_source_relay(self):
        tree = ast.parse((self.service/'worker.py').read_text())
        node = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'run_worker')
        namespace = {'os': os}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'worker.py', 'exec'), namespace)
        with patch.object(self.module, 'run_dip_submission_relay', new_callable=AsyncMock) as run:
            await namespace['run_worker']('dip_submission_relay')
            run.assert_awaited_once_with(os.environ)
