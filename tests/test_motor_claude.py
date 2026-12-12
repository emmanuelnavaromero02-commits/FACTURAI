"""Motor Claude Code: el servicio real del contenedor con un Claude Code simulado, y el adaptador de FACTURAI.

Sin red ni Docker: el servicio corre en 127.0.0.1 con un `claude` falso (un script de Python que contesta como
`claude -p --output-format stream-json`), y el adaptador le habla por HTTP local, igual que en la máquina.
"""
from __future__ import annotations

import asyncio
import importlib.util
import ipaddress
import json
import os
import re
import sqlite3
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

import httpx

from facturador import motor_claude
from facturador.auth import ChatGPTPlan, PlanError
from facturador.chat import ChatAnswer
from facturador.models import Extraction, Plan, PortalSearch, WebAnswer
from facturador.motor_claude import MotorClaude
from facturador.proveedores_ia import SelectorIA
from facturador.uso_ia import en_tarea, en_ticket

RAIZ = Path(__file__).resolve().parent.parent
INFRA = RAIZ / 'infra' / 'motor-claude'
LLAVE = 'llave-de-prueba-del-motor-0123456789abcdefghijklmnop'
PLAN = {'steps': [{'kind': 'fill', 'target': {'by': 'field', 'name': '3', 'role': None, 'exact': True},
                   'value': 'A-000123', 'reason': 'Folio del ticket', 'risk': 'normal', 'notes': 'Portal de prueba'}]}
TEXTO = {'type': 'input_text', 'text': '{"url": "https://facturacion.ejemplo.mx", "campos": ["#3 text «Folio»"]}'}
IMAGEN = {'type': 'input_image', 'image_url': 'data:image/jpeg;base64,/9j/AAAA', 'detail': 'high'}

FALSO = r'''
import json, os, sys, time
from pathlib import Path
control = json.loads(Path(os.environ['FALSO_CONTROL']).read_text(encoding='utf-8'))
args = sys.argv[1:]
if args[:2] == ['auth', 'status']:
    print(json.dumps({'loggedIn': not control.get('sin_sesion'), 'authMethod': 'claude.ai'}))
    sys.exit(0)
registro = Path(os.environ['FALSO_REGISTRO'])
vistas = json.loads(registro.read_text(encoding='utf-8')) if registro.exists() else []
vistas.append({'args': args, 'entrada': sys.stdin.read(), 'cwd': os.getcwd(), 'archivos': sorted(os.listdir('.')),
               'acceso': sorted(k for k in ('CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_API_KEY') if k in os.environ)})
registro.write_text(json.dumps(vistas), encoding='utf-8')
falla = control.get('falla', '')
if falla == 'sesion_perdida' and '--resume' in args:
    print(json.dumps({'type': 'result', 'subtype': 'error_during_execution', 'is_error': True,
                      'result': 'No conversation found with session ID: 1234'}))
    sys.exit(1)
if falla in ('sin_sesion', 'limite'):
    texto = {'sin_sesion': 'Invalid API key · Please run /login', 'limite': 'Claude AI usage limit reached'}[falla]
    print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': True, 'result': texto}))
    sys.exit(1)
if falla == 'vueltas':
    print(json.dumps({'type': 'result', 'subtype': 'error_max_turns', 'is_error': True}))
    sys.exit(1)
if falla == 'lento':
    time.sleep(float(control.get('segundos', 3)))
print(json.dumps({'type': 'system', 'subtype': 'init', 'session_id': 'x', 'tools': ['Read']}))
print(json.dumps({'type': 'assistant', 'message': {'content': [
    {'type': 'tool_use', 'id': 'b1', 'name': 'WebSearch', 'input': {'query': 'portal de facturación'}},
    {'type': 'tool_use', 'id': 'b2', 'name': 'Read', 'input': {'file_path': 'ticket-1.jpg'}}]}}))
print(json.dumps({'type': 'user', 'message': {'content': [
    {'type': 'tool_result', 'tool_use_id': 'b1',
     'content': 'Links: [{"title": "Portal", "url": "https://facturacion.ejemplo.mx/tickets"}]'},
    {'type': 'tool_result', 'tool_use_id': 'b2', 'content': 'https://no-es-fuente.ejemplo.mx/leido'}]}}))
print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 3,
                  'structured_output': control.get('salida', {}),
                  'usage': {'input_tokens': 900, 'output_tokens': 70}, 'modelUsage': {'claude-opus-5-5': {}}}))
'''


def cargar_servicio():
    spec = importlib.util.spec_from_file_location('motor_claude_servicio_prueba', INFRA / 'servicio.py')
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


class ConServicio(unittest.TestCase):
    """El servicio real del motor en 127.0.0.1, con su carpeta y un Claude Code simulado."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.servicio = s = cargar_servicio()
        home = self.base / 'home'
        home.mkdir()
        s.HOME, s.TRAMITES, s.SUELTAS = home, home / 'tramites', home / 'sueltas'
        secretos = self.base / 'secretos'
        secretos.mkdir()
        s.LLAVE, s.TOKEN, s.LLAVE_API = secretos / 'llave', secretos / 'token', secretos / 'api'
        s.LLAVE.write_text(LLAVE + '\n', encoding='ascii')
        s.SECRETO = s.leer_secreto(s.LLAVE)
        falso = self.base / 'claude_falso.py'
        falso.write_text(FALSO, encoding='utf-8')
        self.control_archivo = self.base / 'control.json'
        self.registro = self.base / 'registro.json'
        self.control(salida=PLAN)
        s.CLAUDE = [sys.executable, str(falso)]
        s.ENTORNO_BASE = {**os.environ, 'PYTHONIOENCODING': 'utf-8', 'PYTHONUTF8': '1',
                          'FALSO_CONTROL': str(self.control_archivo), 'FALSO_REGISTRO': str(self.registro)}
        self.http = s.servir('127.0.0.1', 0)
        hilo = threading.Thread(target=self.http.serve_forever, daemon=True)
        hilo.start()
        self.addCleanup(hilo.join, 5)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.url = f'http://127.0.0.1:{self.http.server_address[1]}'
        self.llave_archivo = self.base / 'llave-facturai'
        self.llave_archivo.write_text(LLAVE, encoding='ascii')

    def control(self, **datos):
        self.control_archivo.write_text(json.dumps(datos), encoding='utf-8')

    def vistas(self) -> list[dict]:
        return json.loads(self.registro.read_text(encoding='utf-8')) if self.registro.exists() else []

    def pedir(self, ruta, cuerpo=None, llave=LLAVE, metodo='POST'):
        encabezados = {'Authorization': 'Bearer ' + llave} if llave else {}
        with httpx.Client(trust_env=False, timeout=60) as cliente:
            return cliente.request(metodo, self.url + ruta, json=cuerpo, headers=encabezados)

    def adaptador(self, **extra) -> MotorClaude:
        env = {'FACTURADOR_MOTOR': 'claude', 'FACTURADOR_MOTOR_CLAUDE_URL': self.url,
               'FACTURADOR_MOTOR_CLAUDE_LLAVE': str(self.llave_archivo), **extra}
        motor = MotorClaude(env)
        self.addCleanup(motor.close)
        return motor


class ServicioDelMotor(ConServicio):
    def test_sin_llave_correcta_no_atiende(self):
        self.assertEqual(self.pedir('/consulta', {'tramite': 't'}, llave='').status_code, 401)
        self.assertEqual(self.pedir('/consulta', {'tramite': 't'}, llave='otra-' + LLAVE).status_code, 401)
        self.assertEqual(self.pedir('/estado', llave='otra-' + LLAVE, metodo='GET').status_code, 401)
        self.assertEqual(self.pedir('/otra', {}).status_code, 404)
        self.assertEqual(self.vistas(), [])
        # Una llave corta o con espacios no se acepta como llave.
        corto = self.base / 'corta'
        corto.write_text('abc', encoding='ascii')
        self.assertEqual(self.servicio.leer_secreto(corto), '')
        corto.write_text('a' * 40 + ' b', encoding='ascii')
        self.assertEqual(self.servicio.leer_secreto(corto), '')

    def test_un_tramite_es_una_conversacion_con_herramientas_y_sin_terminal(self):
        abierto = self.pedir('/abrir', {'tramite': 'ticket-1', 'dominios': ['facturacion.ejemplo.mx', 'Operador.MX.',
                                                                            'http://malo', '10.0.0.1'],
                                        'contenido': [{'tipo': 'imagen', 'mime': 'image/jpeg', 'datos': '/9j/AAAA'},
                                                      {'tipo': 'texto', 'texto': 'Folio A-000123'}]})
        self.assertEqual(abierto.status_code, 200, abierto.text)
        self.assertEqual(abierto.json()['dominios'], ['facturacion.ejemplo.mx', 'operador.mx'])
        consulta = {'tramite': 'ticket-1', 'instrucciones': 'Factura este ticket. Perfil: RFC de prueba.',
                    'contenido': [{'tipo': 'texto', 'texto': 'Pantalla 1'},
                                  {'tipo': 'imagen', 'mime': 'image/jpeg', 'datos': '/9j/AAAA'}],
                    'esquema': {'type': 'object'}, 'modelo': 'claude-opus-5-5', 'esfuerzo': 'xhigh'}
        primera = self.pedir('/consulta', consulta)
        self.assertEqual(primera.status_code, 200, primera.text)
        self.assertEqual(primera.json()['salida'], PLAN)
        self.assertEqual(primera.json()['uso'], {'input_tokens': 900, 'output_tokens': 70})
        self.assertEqual(primera.json()['fuentes'], ['https://facturacion.ejemplo.mx/tickets'])
        segunda = self.pedir('/consulta', {**consulta, 'contenido': [{'tipo': 'texto', 'texto': 'Pantalla 2'}]})
        self.assertEqual(segunda.status_code, 200, segunda.text)

        uno, dos = self.vistas()
        args = uno['args']
        valor = lambda nombre, de=args: de[de.index(nombre) + 1]  # noqa: E731
        self.assertEqual(valor('--tools').split(','),
                         ['Read', 'Write', 'Edit', 'Glob', 'Grep', 'WebSearch', 'WebFetch', 'Agent', 'TodoWrite'])
        permitidas = valor('--allowedTools').split(',')
        self.assertIn('WebFetch(domain:facturacion.ejemplo.mx)', permitidas)
        self.assertIn('WebFetch(domain:operador.mx)', permitidas)
        self.assertNotIn('WebFetch', permitidas)  # Solo a los dominios del portal.
        self.assertFalse(any('Bash' in a or 'PowerShell' in a for a in args))
        for bandera in ('--restricted', '--strict-mcp-config', '--disable-slash-commands', '--verbose'):
            self.assertIn(bandera, args)
        self.assertEqual(valor('--permission-mode'), 'dontAsk')
        self.assertEqual(valor('--output-format'), 'stream-json')
        self.assertEqual((valor('--model'), valor('--effort')), ('claude-opus-5-5', 'xhigh'))
        self.assertEqual(json.loads(valor('--mcp-config')), {'mcpServers': {}})
        self.assertEqual(json.loads(valor('--json-schema')), {'type': 'object'})
        self.assertIn('Nunca propongas pagar', valor('--append-system-prompt'))
        # La misma conversación de Claude Code para todo el trámite.
        sesion = valor('--session-id')
        self.assertEqual(valor('--resume', dos['args']), sesion)
        self.assertNotIn('--session-id', dos['args'])
        # Ve la foto del ticket y la captura en su carpeta, y las instrucciones van una sola vez.
        self.assertEqual(uno['cwd'], dos['cwd'])
        self.assertIn('ticket-1.jpg', uno['archivos'])
        self.assertIn('consulta-1-1.jpg', uno['archivos'])
        self.assertIn('consulta-1-1.jpg', uno['entrada'])
        self.assertIn('ticket-1.jpg, ticket.txt', uno['entrada'])
        self.assertIn('Factura este ticket', uno['entrada'])
        self.assertNotIn('Factura este ticket', dos['entrada'])
        self.assertIn('Las mismas del bloque', dos['entrada'])
        self.assertIn('Pantalla 2', dos['entrada'])
        self.assertEqual(uno['acceso'], [])  # Sin token ni llave de API: entra con su inicio de sesión.

        cerrado = self.pedir('/cerrar', {'tramite': 'ticket-1'})
        self.assertEqual(cerrado.json(), {'ok': True, 'existia': True})
        self.assertFalse(Path(uno['cwd']).exists())

    def test_consulta_suelta_no_guarda_conversacion_ni_lee_la_web(self):
        respuesta = self.pedir('/consulta', {'tramite': '', 'instrucciones': 'Lee el ticket.',
                                             'contenido': [{'tipo': 'imagen', 'mime': 'image/png', 'datos': 'iVBORw0K'}],
                                             'esquema': {'type': 'object'}})
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        args = self.vistas()[0]['args']
        self.assertIn('--no-session-persistence', args)
        self.assertNotIn('--resume', args)
        self.assertNotIn('WebFetch', args[args.index('--tools') + 1])
        self.assertEqual(args[args.index('--effort') + 1], 'high')
        self.assertEqual(list(self.servicio.SUELTAS.iterdir()), [])  # La carpeta temporal ya no está.

    def test_acceso_por_secreto_sin_inicio_de_sesion(self):
        self.control(salida=PLAN, sin_sesion=True)
        cuerpo = {'instrucciones': 'x', 'contenido': [], 'esquema': {'type': 'object'}}
        self.assertEqual(self.pedir('/consulta', cuerpo).status_code, 409)
        self.servicio.TOKEN.write_text('sk-ant-oat01-' + 'p' * 40, encoding='ascii')
        self.assertEqual(self.pedir('/consulta', cuerpo).status_code, 200)
        self.assertEqual(self.vistas()[-1]['acceso'], ['CLAUDE_CODE_OAUTH_TOKEN'])
        estado = self.pedir('/estado', metodo='GET').json()
        self.assertEqual((estado['sesion'], estado['metodo']), (True, 'token'))

    def test_fallas_del_proceso(self):
        cuerpo = {'tramite': 't-2', 'instrucciones': 'x', 'contenido': [], 'esquema': {'type': 'object'}}
        for falla, estado, codigo in (('sin_sesion', 409, 'sin_sesion'), ('limite', 429, 'limite'),
                                      ('vueltas', 502, 'vueltas')):
            self.control(falla=falla)
            respuesta = self.pedir('/consulta', cuerpo)
            self.assertEqual((respuesta.status_code, respuesta.json()), (estado, {'error': codigo}), falla)
        self.control(falla='lento', segundos=3)
        self.servicio.ESPERA_S = 1
        self.assertEqual(self.pedir('/consulta', cuerpo).json(), {'error': 'tiempo'})
        for malo in ({**cuerpo, 'esquema': {'type': 'array'}}, {**cuerpo, 'modelo': 'gpt-6'},
                     {**cuerpo, 'esfuerzo': 'extremo'}, {**cuerpo, 'tramite': '../fuera'},
                     {**cuerpo, 'contenido': [{'tipo': 'imagen', 'mime': 'image/svg+xml', 'datos': 'AAAA'}]}):
            self.assertEqual(self.pedir('/consulta', malo).status_code, 400, malo)

    def test_ocupado_y_conversacion_perdida(self):
        cuerpo = {'tramite': 't-3', 'instrucciones': 'x', 'contenido': [], 'esquema': {'type': 'object'}}
        self.servicio.CAPACIDAD = threading.BoundedSemaphore(1)
        self.servicio.CAPACIDAD.acquire()
        self.assertEqual(self.pedir('/consulta', cuerpo).json(), {'error': 'ocupado'})
        self.servicio.CAPACIDAD.release()
        self.assertEqual(self.pedir('/consulta', cuerpo).status_code, 200)
        self.control(salida=PLAN, falla='sesion_perdida')
        self.assertEqual(self.pedir('/consulta', cuerpo).status_code, 200)
        primera, reanudada, nueva = self.vistas()
        self.assertIn('--resume', reanudada['args'])
        self.assertIn('--session-id', nueva['args'])
        nueva_id = nueva['args'][nueva['args'].index('--session-id') + 1]
        self.assertNotEqual(nueva_id, primera['args'][primera['args'].index('--session-id') + 1])
        self.assertIn('## Instrucciones de FACTURAI', nueva['entrada'])  # Empieza otra vez con todo.

    def test_barre_tramites_olvidados(self):
        cuerpo = {'tramite': 'viejo', 'contenido': [], 'dominios': []}
        self.assertEqual(self.pedir('/abrir', cuerpo).status_code, 200)
        viejo = self.servicio.carpeta('viejo')
        os.utime(viejo, (1, 1))
        self.servicio.BARRIDO[0] = 0.0
        self.assertEqual(self.servicio.barrer(), 1)
        self.assertFalse(viejo.exists())


class AdaptadorConMotorSimulado(ConServicio):
    """FACTURAI → servicio real → Claude Code simulado, por HTTP local."""

    def test_un_paso_del_portal(self):
        motor = self.adaptador()
        motor.abrir('ticket-9', [TEXTO, IMAGEN], ['facturacion.ejemplo.mx'])
        plan = motor.infer('Instrucciones del portal', [TEXTO, IMAGEN], Plan, effort='medium', tramite='ticket-9')
        self.assertIsInstance(plan, Plan)
        self.assertEqual(plan.steps[0].value, 'A-000123')
        args = self.vistas()[0]['args']
        self.assertEqual(args[args.index('--effort') + 1], 'high')  # Nunca menos que su piso.
        self.assertEqual(motor.cerrar('ticket-9'), {'consultas': 1, 'respaldo': 0, 'segundos': ANY, 'cerrado': True})
        self.assertFalse(self.servicio.carpeta('ticket-9').exists())

    def test_busqueda_con_fuentes(self):
        self.control(salida={'billing_url': 'https://facturacion.ejemplo.mx/tickets',
                             'evidence_url': 'https://facturacion.ejemplo.mx/tickets'})
        found, fuentes = self.adaptador().infer('Busca el portal', [TEXTO], PortalSearch, web_search=True)
        self.assertEqual(found.billing_url, 'https://facturacion.ejemplo.mx/tickets')
        self.assertEqual(fuentes, ['https://facturacion.ejemplo.mx/tickets'])

    def test_estado(self):
        self.assertEqual(self.adaptador().estado()['status'], 'ready')
        self.control(sin_sesion=True)
        self.servicio.SESION_CACHE[:] = [0.0, '']
        self.assertEqual(self.adaptador().estado()['status'], 'disconnected')


class Simulado:
    """Respuestas fijas del motor para el adaptador, con un transporte httpx simulado."""

    def __init__(self, *respuestas):
        self.respuestas = list(respuestas)
        self.pedidos: list[httpx.Request] = []

    def __call__(self, pedido):
        self.pedidos.append(pedido)
        respuesta = self.respuestas.pop(0)
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta

    def cuerpo(self, indice=-1):
        return json.loads(self.pedidos[indice].content)


def ok(salida=PLAN, **extra):
    return httpx.Response(200, json={'salida': salida, 'uso': {'input_tokens': 10, 'output_tokens': 2},
                                     'modelo': 'claude-opus-5-5', 'fuentes': [], **extra})


class ConLlave(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.llave = self.root / 'llave'
        self.llave.write_text(LLAVE, encoding='ascii')
        self.environ = {'FACTURADOR_MOTOR': 'claude', 'FACTURADOR_MOTOR_CLAUDE_URL': 'http://motor-claude:7690',
                        'FACTURADOR_MOTOR_CLAUDE_LLAVE': str(self.llave)}
        dormir = patch('facturador.motor_claude.time.sleep')
        self.durmio = dormir.start()
        self.addCleanup(dormir.stop)
        self.addCleanup(motor_claude.reiniciar)

    def motor(self, simulado, **extra):
        motor = MotorClaude({**self.environ, **extra}, client=httpx.Client(transport=httpx.MockTransport(simulado)))
        self.addCleanup(motor.close)
        return motor


class Adaptador(ConLlave):
    def test_pedido_al_motor(self):
        simulado = Simulado(ok())
        self.motor(simulado).infer('Instrucciones', [TEXTO, IMAGEN], Plan, effort='max', tramite='t1')
        pedido = simulado.pedidos[0]
        self.assertEqual(str(pedido.url), 'http://motor-claude:7690/consulta')
        self.assertEqual(pedido.headers['Authorization'], 'Bearer ' + LLAVE)
        cuerpo = simulado.cuerpo()
        self.assertEqual((cuerpo['tramite'], cuerpo['modelo'], cuerpo['esfuerzo']), ('t1', 'claude-opus-5-5', 'max'))
        self.assertEqual(cuerpo['contenido'], [{'tipo': 'texto', 'texto': TEXTO['text']},
                                               {'tipo': 'imagen', 'mime': 'image/jpeg', 'datos': '/9j/AAAA'}])
        self.assertEqual(cuerpo['esquema']['type'], 'object')
        self.assertIn('steps', cuerpo['esquema']['properties'])

    def test_configuracion(self):
        motor = self.motor(Simulado(), FACTURADOR_MOTOR_CLAUDE_MODELO='rm -rf', FACTURADOR_MOTOR_CLAUDE_ESFUERZO='xhigh',
                           FACTURADOR_MOTOR_CLAUDE_URL='file:///etc/passwd', FACTURADOR_MOTOR_CLAUDE_TAREAS='paso_portal')
        self.assertEqual((motor.modelo, motor.piso, motor.url), ('claude-opus-5-5', 'xhigh', 'http://motor-claude:7690'))
        self.assertEqual((motor.esfuerzo('low'), motor.esfuerzo('max'), motor.esfuerzo('?')), ('xhigh', 'max', 'xhigh'))
        self.assertTrue(motor.atiende('paso_portal'))
        self.assertFalse(motor.atiende('leer_ticket'))
        self.assertEqual(self.motor(Simulado()).tareas, {'leer_ticket', 'buscar_portal', 'paso_portal', 'investigar'})

    def test_errores_sin_llave_en_los_mensajes(self):
        casos = [(httpx.Response(401), 'unavailable', 'motor_llave'),
                 (httpx.Response(409, json={'error': 'sin_sesion'}), 'disconnected', 'motor_sin_sesion'),
                 (httpx.Response(429, json={'error': 'limite'}), 'limit', 'motor_limite'),
                 (httpx.Response(504, json={'error': 'tiempo'}), 'transient', 'motor_tiempo'),
                 (httpx.Response(400, json={'error': 'esquema'}), 'model', 'motor_esquema'),
                 (httpx.Response(502, json={'error': 'fallo'}), 'transient', 'motor_fallo'),
                 (httpx.ConnectError('caído'), 'unavailable', 'motor_caido'),
                 (httpx.ReadTimeout('lento'), 'transient', 'motor_tiempo'),
                 (ok({'steps': 'no es una lista'}), 'model', 'motor_esquema')]
        for respuesta, estado, codigo in casos:
            with self.assertRaises(PlanError) as error:
                self.motor(Simulado(respuesta)).infer('x', [TEXTO], Plan)
            self.assertEqual((error.exception.status, error.exception.code), (estado, codigo), codigo)
            self.assertNotIn(LLAVE, str(error.exception))

    def test_sin_archivo_de_llave(self):
        self.llave.write_text('corta', encoding='ascii')
        simulado = Simulado()
        with self.assertRaises(PlanError) as error:
            self.motor(simulado).infer('x', [TEXTO], Plan)
        self.assertEqual((error.exception.status, error.exception.code), ('unavailable', 'motor_sin_llave'))
        self.assertEqual(simulado.pedidos, [])

    def test_ocupado_espera_su_turno(self):
        ocupado = httpx.Response(429, json={'error': 'ocupado'})
        simulado = Simulado(ocupado, ocupado, ok())
        self.assertIsInstance(self.motor(simulado).infer('x', [TEXTO], Plan), Plan)
        self.assertEqual(len(simulado.pedidos), 3)
        self.assertEqual(self.durmio.call_count, 2)

    def test_formatos_que_no_recibe(self):
        with self.assertRaises(PlanError):
            MotorClaude.contenido([{'type': 'input_image', 'image_url': 'data:image/svg+xml;base64,AAAA'}])
        with self.assertRaises(PlanError):
            MotorClaude.contenido([{'type': 'input_file', 'file': 'x'}])

    def test_interruptor_y_tiempo(self):
        self.assertFalse(motor_claude.activo({}))
        self.assertFalse(motor_claude.activo({'FACTURADOR_MOTOR': 'propio'}))
        self.assertTrue(motor_claude.activo({'FACTURADOR_MOTOR': ' Claude '}))
        self.assertIsNone(motor_claude.motor({}))
        self.assertEqual(motor_claude.segundos_por_intento(600, {}), 600)
        self.assertEqual(motor_claude.segundos_por_intento(600, {'FACTURADOR_MOTOR': 'claude'}), 1800)
        self.assertEqual(motor_claude.segundos_por_intento(
            600, {'FACTURADOR_MOTOR': 'claude', 'FACTURADOR_MOTOR_CLAUDE_TIEMPO': '2400'}), 2400)
        with patch.dict(os.environ, {'FACTURADOR_MOTOR': ''}):
            self.assertIsNone(motor_claude.cerrar_tramite('t'))
            self.assertFalse(motor_claude.abrir_tramite('t', [], []))


class SelectorConMotor(ConLlave):
    def selector(self, simulado, environ=None, **extra):
        plan = Mock(spec=ChatGPTPlan)
        plan.infer.return_value = 'respaldo'
        plan.status.return_value = {'status': 'ready', 'email': '', 'model': 'gpt-6.1-sol', 'message': '',
                                    'registered': True}
        env = self.environ if environ is None else environ
        motor_claude._MOTOR = self.motor(simulado, **extra)
        selector = SelectorIA(self.root, chatgpt=plan, client=httpx.Client(transport=httpx.MockTransport(Simulado())),
                              environ=env)
        self.addCleanup(selector.close)
        return selector, plan

    def usos(self):
        db = sqlite3.connect(self.root / 'facturador.sqlite')
        try:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute('SELECT * FROM ai_usage ORDER BY id')]
        finally:
            db.close()

    def test_el_tramite_va_al_motor(self):
        selector, plan = self.selector(Simulado(ok()))
        with en_ticket('t-7'):
            resultado = selector.infer('i', [TEXTO], Plan, effort='medium')
        self.assertIsInstance(resultado, Plan)
        plan.infer.assert_not_called()
        uso = self.usos()[-1]
        self.assertEqual((uso['provider'], uso['task'], uso['ticket'], uso['outcome'], uso['effort']),
                         ('motor_claude', 'paso_portal', 't-7', 'ok', 'high'))
        self.assertEqual((uso['input_tokens'], uso['output_tokens']), (10, 2))

    def test_motor_caido_sigue_el_respaldo(self):
        selector, plan = self.selector(Simulado(httpx.ConnectError('caído'), httpx.Response(200, json={'ok': True})))
        with en_ticket('t-8'):
            self.assertEqual(selector.infer('i', [TEXTO], Plan), 'respaldo')
        plan.infer.assert_called_once_with('i', [TEXTO], Plan, effort='medium', web_search=False)
        self.assertEqual([(u['provider'], u['outcome']) for u in self.usos()],
                         [('motor_claude', 'unavailable'), ('chatgpt', 'ok')])
        self.assertEqual(motor_claude._MOTOR.cerrar('t-8')['respaldo'], 1)

    def test_sin_respaldo_el_error_sube(self):
        selector, plan = self.selector(Simulado(httpx.Response(409)), FACTURADOR_MOTOR_CLAUDE_RESPALDO='0')
        with self.assertRaises(PlanError):
            selector.infer('i', [TEXTO], Extraction)
        plan.infer.assert_not_called()

    def test_chat_y_constancia_siguen_con_el_proveedor(self):
        simulado = Simulado()
        selector, plan = self.selector(simulado)
        self.assertEqual(selector.infer('i', [TEXTO], ChatAnswer), 'respaldo')
        with en_tarea('investigar'):
            simulado.respuestas.append(ok({'answer': 'Usa el folio de abajo.'}))
            answer, fuentes = selector.infer('i', [TEXTO], WebAnswer, web_search=True)
        self.assertEqual((answer.answer, fuentes), ('Usa el folio de abajo.', []))
        self.assertEqual(len(simulado.pedidos), 1)

    def test_interruptor_apagado_es_lo_de_siempre(self):
        simulado = Simulado()
        selector, plan = self.selector(simulado, environ={})
        self.assertEqual(selector.infer('i', [TEXTO], Plan), 'respaldo')
        self.assertEqual(simulado.pedidos, [])
        self.assertEqual([u['provider'] for u in self.usos()], ['chatgpt'])


class CorredorConMotor(ConLlave):
    """Los dos enganches del corredor de trámites: abrir con la foto y cerrar con su cuenta."""

    def setUp(self):
        super().setUp()
        from facturador import runner
        self.runner = runner
        self.eventos = []
        tienda = SimpleNamespace(event=lambda key, kind, detail: self.eventos.append((key, kind, detail)),
                                 companion_paths=lambda key: [self.root / 'reverso.jpg'])
        self.corredor = SimpleNamespace(store=tienda, _extra=lambda: {'https://operador.ejemplo.mx'})
        leer = patch.object(runner, 'read_receipt', lambda path: [{'type': 'input_text', 'text': 'foto ' + path.name}])
        leer.start()
        self.addCleanup(leer.stop)
        entorno = patch.dict(os.environ, {'FACTURADOR_MOTOR': 'claude'})
        entorno.start()
        self.addCleanup(entorno.stop)

    def abrir(self, simulado):
        motor_claude._MOTOR = self.motor(simulado)
        job = {'source_path': str(self.root / 'frente.jpg')}
        asyncio.run(self.runner.Runner.open_engine_job(self.corredor, 'k1', job,
                                                       {'url': 'https://facturacion.ejemplo.mx/ticket'}))

    def test_abre_con_la_foto_y_los_dominios(self):
        simulado = Simulado(httpx.Response(200, json={'ok': True}))
        self.abrir(simulado)
        cuerpo = simulado.cuerpo()
        self.assertEqual(str(simulado.pedidos[0].url), 'http://motor-claude:7690/abrir')
        self.assertEqual(cuerpo['dominios'], ['facturacion.ejemplo.mx', 'operador.ejemplo.mx'])
        self.assertEqual([p['texto'] for p in cuerpo['contenido']], ['foto frente.jpg', 'foto reverso.jpg'])
        self.assertEqual([kind for _, kind, _ in self.eventos], ['motor_claude'])
        self.assertIn('protege la emisión', self.eventos[0][2])

    def test_motor_caido_no_detiene_el_tramite(self):
        self.abrir(Simulado(httpx.ConnectError('caído')))
        self.assertIn('respaldo', self.eventos[0][2])

    def test_cierra_con_su_cuenta(self):
        simulado = Simulado(ok(), httpx.Response(200, json={'ok': True}))
        motor_claude._MOTOR = self.motor(simulado)
        motor_claude._MOTOR.infer('i', [TEXTO], Plan, tramite='k1')
        asyncio.run(self.runner.Runner.close_engine_job(self.corredor, 'k1'))
        self.assertEqual(str(simulado.pedidos[-1].url), 'http://motor-claude:7690/cerrar')
        (key, kind, detail), = self.eventos
        self.assertEqual((key, kind), ('k1', 'motor_claude_resumen'))
        self.assertEqual({k: v for k, v in json.loads(detail).items() if k != 'segundos'},
                         {'consultas': 1, 'respaldo': 0, 'cerrado': True})

    def test_tiempo_del_intento(self):
        self.assertEqual(motor_claude.segundos_por_intento(self.runner.MAX_ACTIVE_SECONDS), 1800)


class Infraestructura(unittest.TestCase):
    """compose.motor-claude.yaml y la carpeta del contenedor: red aislada, direcciones reservadas, sin llaves."""

    def setUp(self):
        self.compose = (RAIZ / 'compose.motor-claude.yaml').read_text(encoding='utf-8')

    def test_direcciones_fijas_fuera_del_rango_que_reparte_docker(self):
        redes = re.findall(r'subnet: (\S+)\n\s+ip_range: (\S+)', self.compose)
        self.assertEqual(len(redes), 2)
        fijas = [ipaddress.ip_address(ip) for ip in re.findall(r'ipv4_address: (\S+)', self.compose)]
        self.assertEqual(len(fijas), 2)
        for subred, rango in redes:
            subred, rango = ipaddress.ip_network(subred), ipaddress.ip_network(rango)
            self.assertTrue(rango.subnet_of(subred))
            dentro = [ip for ip in fijas if ip in subred]
            self.assertEqual(len(dentro), 1, subred)
            self.assertNotIn(dentro[0], rango)  # Nadie se gana la dirección del motor al reiniciar.
        encender = (INFRA / 'encender.sh').read_text(encoding='utf-8')
        servicio = (INFRA / 'servicio.py').read_text(encoding='utf-8')
        for ip in fijas:
            self.assertIn(f'{ip}/32', encender)
        self.assertIn(f"'MOTOR_ESCUCHA', '{fijas[1]}'", servicio)
        self.assertIn(f'MOTOR_ESCUCHA: {fijas[1]}', self.compose)

    def test_aislado_y_sin_llaves_escritas(self):
        self.assertIn('internal: true', self.compose)
        self.assertEqual(re.findall(r'- "(\d[\d.]*:\d+:\d+)"', self.compose), ['127.0.0.1:17922:7681'])
        for linea in ('read_only: true', 'cap_drop: ["ALL"]', 'security_opt: ["no-new-privileges:true"]'):
            self.assertIn(linea, self.compose)
        self.assertIn('      default: {}\n      motor_ingreso: {}', self.compose)  # FACTURAI sigue en su red.
        encender = (INFRA / 'encender.sh').read_text(encoding='utf-8')
        self.assertIn('--dport 443 -j RETURN', encender)
        for archivo in [RAIZ / 'compose.motor-claude.yaml', *INFRA.iterdir()]:
            texto = archivo.read_text(encoding='utf-8')
            self.assertNotRegex(texto, r'sk-ant-[a-z]+\d*-[A-Za-z0-9_-]{8}', archivo.name)
            self.assertNotIn('\r', texto, archivo.name)  # Se usan en Linux tal cual.

    def test_compose_de_siempre_no_cambia(self):
        base = (RAIZ / 'compose.yaml').read_text(encoding='utf-8')
        self.assertNotIn('motor', base)

    def test_estructura_si_hay_lector_yaml(self):
        try:
            import yaml
        except ImportError:
            self.skipTest('Sin PyYAML en este entorno: la estructura se comprueba con texto arriba.')
        datos = yaml.safe_load(self.compose)
        motor = datos['services']['motor-claude']
        self.assertTrue(datos['networks']['motor_ingreso']['internal'])
        self.assertEqual(set(motor['networks']), {'motor_ingreso', 'motor_salida'})
        self.assertNotIn('restart', motor)
        self.assertEqual(set(datos['services']['facturador']['networks']), {'default', 'motor_ingreso'})


if __name__ == '__main__':
    unittest.main()
