"""Pruebas unitarias y de integración para el conector Antigravity CLI."""
from __future__ import annotations

import base64
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from facturador import uso_ia
from facturador.ai import AI
from facturador.antigravity_plan import (
    AGY_MODELS,
    AntigravityPlan,
    DEFAULT_EFFORT,
    DEFAULT_MODEL,
    _antigravity_google_choice,
    _extract_login_url,
    antigravity_effort,
    best_antigravity_model,
)
from facturador.auth import PlanError
from facturador.ia_ajustes import AjustesIA, ia_router
from facturador.models import Extraction, PortalSearch
from facturador.proveedores_ia import SelectorIA

SAMPLE_PNG_B64 = base64.b64encode(b'\x89PNG\r\n\x1a\nFAKEPNGDATA').decode('ascii')
IMAGE = {'type': 'input_image', 'image_url': f'data:image/png;base64,{SAMPLE_PNG_B64}', 'detail': 'high'}
IMAGE_JPG = {'type': 'input_image', 'image_url': 'data:image/jpeg;base64,/9j/AAAA', 'detail': 'high'}
TEXT = {'type': 'input_text', 'text': 'Ticket de prueba'}
REPLY = {
    'is_receipt': True, 'provider': 'capufe', 'merchant': 'CAPUFE', 'amount': '50.00',
    'date': '2026-11-21', 'ticket_number': '0000042', 'billing_codes': [], 'billing_url': None,
    'payment_code': '01', 'payment_evidence': 'Pago en efectivo', 'details': '',
    'uncertainties': [], 'issuer_rfc': None, 'merchant_whatsapp': None, 'merchant_email': None,
}
MODELS_OUT = '\n'.join([
    'Available models:',
    '  gemini-4-argon-high',
    '  gemini-4-neon-high',
    '  gemini-4-neon-xhigh',
])


class HelperTests(unittest.TestCase):
    def test_model_priority_and_effort(self):
        self.assertEqual(DEFAULT_MODEL, 'gemini-4-neon-xhigh')
        self.assertEqual(DEFAULT_EFFORT, 'xhigh')
        self.assertEqual(AGY_MODELS[0], 'gemini-4-neon-xhigh')
        self.assertEqual(best_antigravity_model(MODELS_OUT), 'gemini-4-neon-xhigh')
        self.assertEqual(best_antigravity_model('gemini-4-hydrogen-high\ngemini-4-carbon-high'), 'gemini-4-carbon-high')
        self.assertEqual(best_antigravity_model('sin modelos'), '')
        self.assertEqual(antigravity_effort('gemini-4-neon-xhigh'), 'xhigh')
        self.assertEqual(antigravity_effort('gemini-4-neon-high'), 'high')

    def test_login_menu_and_url_extraction(self):
        menu = 'Select login method:\n> 1. Google OAuth\n  2. Exit\n'
        self.assertTrue(_antigravity_google_choice(f'\x1b[32m{menu}\x1b[0m'))
        self.assertFalse(_antigravity_google_choice('Select login method:\n  1. Google OAuth\n'))

        wrapped = (
            'Open this URL:\n'
            '\x1b]8;;https://accounts.google.com/o/oauth2/v2/auth?client_id=abc&scope=openid\x07'
            'https://accounts.google.com/o/oauth2/v2/auth?client_id=abc\n'
            '\x1b]8;;\x07\n'
        )
        self.assertEqual(
            _extract_login_url(wrapped),
            'https://accounts.google.com/o/oauth2/v2/auth?client_id=abc&scope=openid',
        )
        self.assertEqual(_extract_login_url('https://evil.example/oauth'), '')


class AntigravityPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.settings = AjustesIA(self.root, {})
        self.plan = AntigravityPlan(self.settings)
        self.addCleanup(self.plan.close)

    def _completed(self, args, stdout='', stderr='', returncode=0):
        return subprocess.CompletedProcess(args, returncode, stdout=stdout, stderr=stderr)

    def test_disconnected_without_local_auth(self):
        st = self.plan.status()
        self.assertEqual(st['status'], 'disconnected')
        self.assertEqual(st['model'], 'gemini-4-neon-xhigh')
        self.assertEqual(st['effort'], 'xhigh')
        with self.assertRaises(PlanError) as raised:
            self.plan.infer('x', [TEXT], Extraction)
        self.assertEqual(raised.exception.status, 'disconnected')

    def test_infer_decodes_images_writes_schema_and_parses_usage(self):
        seen = {}

        def fake_run(cmd, **kwargs):
            if cmd[1] == 'models':
                return self._completed(cmd, stdout=MODELS_OUT)
            cwd = Path(kwargs['cwd'])
            seen['cmd'] = cmd
            seen['env'] = kwargs['env']
            seen['images'] = sorted(p.name for p in cwd.iterdir() if p.name.startswith('img_'))
            seen['schema'] = json.loads((cwd / 'schema.json').read_text(encoding='utf-8'))
            return self._completed(
                cmd,
                stdout=json.dumps({
                    'status': 'SUCCESS',
                    'model': 'gemini-4-neon-xhigh',
                    'structured_output': REPLY,
                    'stats': {'input_tokens': 1500, 'output_tokens': 120},
                }),
            )

        (self.plan.home / '.gemini').mkdir(parents=True)
        (self.plan.home / '.gemini' / 'oauth_creds.json').write_text('{}', encoding='utf-8')

        with patch('facturador.antigravity_plan.subprocess.run', side_effect=fake_run):
            parsed, usage = self.plan.infer_measured('Extrae el ticket', [IMAGE_JPG, IMAGE, TEXT], Extraction)

        self.assertEqual(parsed.ticket_number, '0000042')
        self.assertEqual(usage, {
            'model': 'gemini-4-neon-xhigh',
            'effort': 'xhigh',
            'input_tokens': 1500,
            'output_tokens': 120,
        })
        self.assertEqual(seen['images'], ['img_0.jpg', 'img_1.png'])
        self.assertFalse(seen['schema']['additionalProperties'])
        self.assertIn('img_0.jpg, img_1.png', seen['cmd'][2])
        self.assertIn('read_file', seen['cmd'][2])
        self.assertIn('--model', seen['cmd'])
        self.assertEqual(seen['cmd'][seen['cmd'].index('--model') + 1], 'gemini-4-neon-xhigh')
        self.assertEqual(seen['cmd'][seen['cmd'].index('--effort') + 1], 'xhigh')
        self.assertEqual(seen['cmd'][seen['cmd'].index('--output-format') + 1], 'json')
        self.assertIn('--disable-slash-commands', seen['cmd'])
        self.assertIn('--dangerously-skip-permissions', seen['cmd'])
        self.assertEqual(seen['cmd'][seen['cmd'].index('--print-timeout') + 1], '180s')
        self.assertEqual(seen['env']['HOME'], str(self.plan.home))
        self.assertEqual(seen['env']['GEMINI_FORCE_FILE_STORAGE'], 'true')
        self.assertNotIn('SSH_CONNECTION', seen['env'])

    def test_web_search_returns_tuple_for_discover_portal_and_selector(self):
        (self.plan.home / '.gemini').mkdir(parents=True)
        (self.plan.home / '.gemini' / 'oauth_creds.json').write_text('{}', encoding='utf-8')
        billing = 'https://facturas.cafe.example.mx/emitir'
        evidence = 'https://cafe.example.mx/facturacion'

        def fake_run(cmd, **_kwargs):
            if cmd[1] == 'models':
                return self._completed(cmd, stdout=MODELS_OUT)
            return self._completed(
                cmd,
                stdout=json.dumps({
                    'status': 'SUCCESS',
                    'response': json.dumps({'billing_url': billing, 'evidence_url': evidence}),
                    'sources': [evidence],
                    'usage': {'input_tokens': 400, 'output_tokens': 60},
                }),
            )

        self.settings.choose('antigravity')
        selector = SelectorIA(self.root, environ={})
        self.addCleanup(selector.close)
        with patch('facturador.antigravity_plan.subprocess.run', side_effect=fake_run):
            found = AI(selector).discover_portal('Café Ejemplo')
        self.assertEqual(found, (billing, evidence))

        db = sqlite3.connect(self.root / 'facturador.sqlite')
        try:
            row = db.execute('SELECT provider, model, effort, input_tokens, output_tokens, outcome FROM ai_usage').fetchone()
        finally:
            db.close()
        self.assertEqual(row, ('antigravity', 'gemini-4-neon-xhigh', 'xhigh', 400, 60, 'ok'))

    def test_cli_errors_map_to_plan_errors_without_leaking_secrets(self):
        (self.plan.home / '.gemini').mkdir(parents=True)
        (self.plan.home / '.gemini' / 'oauth_creds.json').write_text('{}', encoding='utf-8')
        self.plan._auth_cache = (1e12, True)

        cases = [
            ('429 Resource exhausted retry-after: 45', 1, 'limit', 45),
            ('401 unauthorized token expired sk-secret-xyz', 1, 'disconnected', 0),
            ('unknown model gemini-nope', 1, 'model', 0),
            ('print_timeout reached', 1, 'transient', 0),
        ]
        for stderr, rc, expected_status, expected_retry in cases:
            self.plan._save_state({'connected': True, 'model': DEFAULT_MODEL})
            self.plan._auth_cache = (1e12, True)
            with patch('facturador.antigravity_plan.subprocess.run',
                       return_value=self._completed(['agy'], stderr=stderr, returncode=rc)), \
                 patch('facturador.antigravity_plan.time.sleep'):
                with self.assertRaises(PlanError) as raised:
                    self.plan.infer_measured('x', [TEXT], Extraction)
            self.assertEqual(raised.exception.status, expected_status)
            self.assertEqual(raised.exception.retry_after, expected_retry)
            self.assertNotIn('sk-secret-xyz', str(raised.exception))

    def test_pty_login_flow_and_code_submission(self):
        fake_pty = types.SimpleNamespace(openpty=lambda: (101, 102))
        fake_termios = types.SimpleNamespace(ECHO=8, TCSANOW=0, tcgetattr=lambda _fd: [0, 0, 0, 8], tcsetattr=lambda *_a: None)
        writes = []
        chunks = [
            b'Select login method:\n> 1. Google OAuth\n',
            b'\x1b]8;;https://accounts.google.com/o/oauth2/auth?code_challenge=abc\x07link\x1b]8;;\x07\n',
            b'',
        ]
        proc = MagicMock()
        proc.poll.return_value = None

        def fake_read(_fd, _n):
            return chunks.pop(0) if chunks else b''

        def fake_write(_fd, data):
            writes.append(data)
            return len(data)

        connected = {'yes': False}

        def fake_run(cmd, **_kwargs):
            if cmd[1] == 'models' and connected['yes']:
                return self._completed(cmd, stdout=MODELS_OUT)
            return self._completed(cmd, stderr='not logged in', returncode=1)

        with patch.dict(sys.modules, {'pty': fake_pty, 'termios': fake_termios}), \
             patch('facturador.antigravity_plan.subprocess.Popen', return_value=proc) as popen, \
             patch('facturador.antigravity_plan.subprocess.run', side_effect=fake_run), \
             patch('facturador.antigravity_plan.os.read', side_effect=fake_read), \
             patch('facturador.antigravity_plan.os.write', side_effect=fake_write), \
             patch('facturador.antigravity_plan.os.close'):
            res = self.plan.start()
            self.assertTrue(res['pending'])
            self.assertEqual(popen.call_args.kwargs['env']['SSH_CONNECTION'], '127.0.0.1 22 127.0.0.1 22')
            for _ in range(20):
                st = self.plan.login_status()
                if st.get('login_url'):
                    break
            self.assertIn('https://accounts.google.com/o/oauth2/auth', st['login_url'])
            self.assertIn(b'\r', writes)
            connected['yes'] = True
            done = self.plan.submit_code('4/0AUTH_CODE_PRUEBA')
            self.assertTrue(done['connected'])
            self.assertIn(b'4/0AUTH_CODE_PRUEBA\r', writes)
            self.assertEqual(self.plan.status()['status'], 'ready')

        with patch('facturador.antigravity_plan.subprocess.run',
                   return_value=self._completed(['agy'], returncode=0)):
            self.assertTrue(self.plan.disconnect())
        self.assertEqual(self.plan.status()['status'], 'disconnected')

    def test_routes_in_ia_router(self):
        selector = SelectorIA(self.root, environ={})
        self.addCleanup(selector.close)
        app = FastAPI()

        @app.exception_handler(ValueError)
        async def invalid(_req, exc):
            return PlainTextResponse(str(exc), status_code=422)

        app.include_router(ia_router(self.root, selector))
        client = TestClient(app)

        status = client.get('/api/ia').json()
        ids = [p['id'] for p in status['proveedores']]
        self.assertIn('antigravity', ids)

        chosen = client.put('/api/ia/proveedor', json={'proveedor': 'antigravity'}).json()
        self.assertEqual(chosen['activo'], 'antigravity')

        with patch.object(selector.providers['antigravity'], 'start', return_value={'connected': False, 'pending': True}):
            self.assertTrue(client.post('/api/ia/antigravity/login').json()['pending'])
        with patch.object(selector.providers['antigravity'], 'login_status',
                          return_value={'connected': False, 'pending': True, 'login_url': 'https://accounts.google.com/o/oauth2/auth'}):
            self.assertIn('accounts.google.com', client.get('/api/ia/antigravity/login').json()['login_url'])
        with patch.object(selector.providers['antigravity'], 'submit_code', return_value={'connected': True, 'pending': False}):
            self.assertTrue(client.post('/api/ia/antigravity/login/code', json={'code': 'abc-123'}).json()['connected'])
        self.assertEqual(client.post('/api/ia/antigravity/login/code', json={'code': 'bad\ncode'}).status_code, 422)
        with patch.object(selector.providers['antigravity'], 'disconnect', return_value=True):
            self.assertTrue(client.post('/api/ia/antigravity/disconnect').json()['disconnected'])


if __name__ == '__main__':
    unittest.main()
