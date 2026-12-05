"""Pruebas de regresión para foto -> factura sin confirmación innecesaria y descarga APK."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from facturador import app as panel, permisos
from facturador.automation import TicketAutomation
from facturador.db import Store
from facturador.models import Action, Target
from facturador.runner import Runner
from test_core import FakeContext, FakePage, PROFILE, RECEIPT
from test_ticket_automation import extracted


def click(name, risk='normal', role='button'):
    return Action(kind='click', target=Target(by='role', role=role, name=name, exact=True),
                  value=None, reason='paso', risk=risk)


class FakeFrame:
    parent_frame = None

    def __init__(self, text, url='https://estacionamientos.fibrauno.mx/facturar'):
        self.text, self.url = text, url

    async def evaluate(self, _script, *_args):
        return self.text


class ClosableFakePage(FakePage):
    async def close(self):
        return None


class DirectReadyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        self.plan = Mock()
        self.plan.status.return_value = {'status': 'ready'}
        self.runner = Runner(self.store, self.plan)
        self.worker = TicketAutomation(self.store, self.runner, self.plan, lambda: PROFILE)
        self.worker.configure(True)

    def add(self, name='ticket.txt', text='TICKET SIN LOGO'):
        path = self.root / name
        path.write_text(text, encoding='utf-8')
        return self.store.add(str(path), name, 'archivo: ' + name)[0]['id']

    async def test_complete_photo_with_minor_uncertainties_goes_directly_to_ready(self):
        key = self.add('samara.txt', 'TOTAL 250.00')
        with patch('facturador.automation.AI.extract', return_value=extracted(
                provider='samara', merchant='Samara', amount='250.00', date='2026-12-01',
                ticket_number='SAM-998877', payment_code='04', payment_evidence='TARJETA CREDITO',
                uncertainties=['No se distingue la hora del ticket.', 'Imagen ligeramente borrosa.'])):
            await self.worker.step()
        row = self.store.get(key)
        self.assertEqual(row['status'], 'ready', row['message'])
        with patch.object(self.runner, 'run', new_callable=AsyncMock) as run:
            await self.worker.step()
            await asyncio.gather(*self.runner.job_tasks.values())
            run.assert_awaited_once()

    async def test_chat_upload_complete_photo_enters_ready_and_queues_automatically(self):
        path = self.root / 'chat-ticket.txt'
        path.write_text('TOTAL 120.00', encoding='utf-8')
        key, created = self.store.add_chat_bundle([(str(path), 'digest-1', 'chat-ticket.txt')], request_id='req-1')
        self.assertTrue(created)
        self.store.queue_chat_job(key)
        with patch('facturador.automation.AI.extract', return_value=extracted(
                provider='capufe', merchant='CAPUFE', amount='120.00', date='2026-12-01',
                ticket_number='CAP-123456', payment_code='01', payment_evidence='Efectivo',
                uncertainties=['El código QR está arrugado.'])):
            await self.worker.chat_step(wait=True)
        self.assertEqual(self.store.get(key)['status'], 'ready')
        with patch.object(self.runner, 'run', new_callable=AsyncMock) as run:
            await self.worker.chat_step(wait=True)
            await asyncio.gather(*self.runner.job_tasks.values())
            run.assert_awaited_once()
        self.assertEqual(self.store.get(key)['status'], 'queued')

    async def test_critical_amount_mismatch_still_routes_to_review(self):
        key = self.add('conflicto.txt', 'CAPUFE\nTOTAL 100.00')
        with patch('facturador.automation.AI.extract', return_value=extracted(
                provider='capufe', merchant='CAPUFE', amount='100.00',
                uncertainties=['El importe impreso no coincide con el subtotal.'])):
            await self.worker.step()
        row = self.store.get(key)
        self.assertEqual(row['status'], 'review')
        self.assertIn('no coincide', row['message'])


class RunnerRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        self.runner = Runner(self.store)

    async def asyncTearDown(self):
        await self.runner.close()
        self.tmp.cleanup()

    async def test_search_screen_confirm_does_not_mark_committed_while_full_fiscal_screen_does(self):
        ref = RECEIPT.ticket_number or RECEIPT.billing_codes[0]
        search_only = f'Buscar ticket\nRFC: {PROFILE.rfc}\nFolio: {ref}\nTotal: {RECEIPT.amount}'
        full_fiscal = (f'{search_only}\nRazón Social: {PROFILE.name}\n'
                       f'Régimen: {PROFILE.regime}\nUso CFDI: {PROFILE.cfdi_use}\nCP: {PROFILE.postal_code}')
        self.assertFalse(await self.runner.generic_confirm_is_issue(
            Mock(frames=[FakeFrame(search_only)]), PROFILE, RECEIPT))
        self.assertTrue(await self.runner.generic_confirm_is_issue(
            Mock(frames=[FakeFrame(full_fiscal)]), PROFILE, RECEIPT))

    async def test_enviar_on_search_screen_does_not_commit_emission(self):
        ref = RECEIPT.ticket_number or RECEIPT.billing_codes[0]
        search_text = f'Buscar ticket\nRFC: {PROFILE.rfc}\nTicket: {ref}\nImporte: {RECEIPT.amount}'
        key = self.store.add('vips.png', 'vips')[0]['id']
        self.store.save_receipt(key, RECEIPT, ready=True)

        page = ClosableFakePage(success=False)
        self.runner.context = FakeContext(page)

        model = Mock(next_action=Mock(side_effect=[
            click('Enviar'),
            Action(kind='done', target=None, value=None, reason='Fin', risk='normal'),
            Action(kind='done', target=None, value=None, reason='Fin', risk='normal'),
            Action(kind='done', target=None, value=None, reason='Fin', risk='normal'),
        ]))
        with patch('facturador.runner.AI', return_value=model), \
             patch.object(self.runner, 'visible_text', AsyncMock(return_value=search_text)), \
             patch('facturador.runner.SELF_HELP_LIMIT', 0), \
             patch('facturador.runner.MAX_QUESTIONS', 0):
            self.runner.schedule(key, PROFILE, auto_issue=True)
            await asyncio.wait_for(self.runner.job_tasks[key], 5)
        self.assertFalse(self.store.get(key)['issue_attempted'])
        self.assertEqual(page.clicks, 1)

    async def test_auto_issue_and_emitir_sin_pedir_permiso_after_captcha_on_generic_portal(self):
        self.assertIn('emitir_sin_pedir_permiso', permisos.PERMISOS)
        self.assertFalse(permisos.permitido(self.root, 'pedir_por_whatsapp'))
        self.assertFalse(permisos.permitido(self.root, 'pedir_por_correo'))
        permisos.guardar(self.root, 'emitir_sin_pedir_permiso', True)

        ref = RECEIPT.ticket_number or RECEIPT.billing_codes[0]
        full_text = f'RFC: {PROFILE.rfc}\nFolio: {ref}\nTotal: {RECEIPT.amount}\nFactura emitida'
        key = self.store.add('portal.png', 'portal')[0]['id']
        self.store.save_receipt(key, RECEIPT, ready=True)

        page = ClosableFakePage(success=True)
        page.body = 'Verifica que eres humano: No soy un robot'
        self.runner.context = FakeContext(page)

        model = Mock(next_action=Mock(side_effect=[
            click('Facturar'),
            Action(kind='done', target=None, value=None, reason='Emitida', risk='normal'),
        ]))
        with patch('facturador.runner.AI', return_value=model), \
             patch.object(self.runner, 'visible_text', AsyncMock(return_value=full_text)), \
             patch.object(self.runner, 'recover', AsyncMock(return_value=True)):
            self.runner.schedule(key, PROFILE, auto_issue=False)
            task = self.runner.job_tasks[key]
            async with asyncio.timeout(4):
                while self.runner.pending.get(key, {}).get('kind') != 'captcha':
                    await asyncio.sleep(0.01)
            # User solves CAPTCHA and returns control.
            page.body = 'Formulario listo'
            self.store.mark_human_exposed(key)
            self.runner.explicit_approval.add(key)
            self.runner.decide(key, 'reobserve')
            await asyncio.wait_for(task, 5)
        self.assertTrue(self.store.get(key)['issue_attempted'])
        self.assertTrue(self.store.get(key)['human_exposed'])
        self.assertEqual(page.clicks, 1)

    async def test_captcha_still_pauses(self):
        key = self.store.add('cap.png', 'cap')[0]['id']
        self.store.save_receipt(key, RECEIPT, ready=True)

        page = ClosableFakePage(success=False)
        page.body = 'Verifica que eres humano'
        self.runner.context = FakeContext(page)

        self.runner.schedule(key, PROFILE, auto_issue=True)
        task = self.runner.job_tasks[key]
        async with asyncio.timeout(4):
            while self.runner.pending.get(key, {}).get('kind') != 'captcha':
                await asyncio.sleep(0.01)
        self.assertEqual(self.runner.pending[key]['kind'], 'captcha')
        await self.runner.stop(key)
        await asyncio.gather(task, return_exceptions=True)


class ApkRouteTests(unittest.TestCase):
    def test_download_apk_route_and_state_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = panel.create_app(root)
            with TestClient(app) as client:
                self.assertFalse(client.get('/api/state').json()['apk_available'])
                self.assertEqual(client.get('/descargar/FACTURAI.apk').status_code, 404)
                apk_dir = root / 'apk'
                apk_dir.mkdir(parents=True)
                (apk_dir / 'FACTURAI.apk').write_bytes(b'PK\x03\x04FAKEAPK')
                self.assertTrue(client.get('/api/state').json()['apk_available'])
                resp = client.get('/descargar/FACTURAI.apk')
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.content, b'PK\x03\x04FAKEAPK')
                self.assertEqual(resp.headers['content-type'], 'application/vnd.android.package-archive')


if __name__ == '__main__':
    unittest.main()
