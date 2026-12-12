"""Adaptador del motor Claude Code (infra/motor-claude): FACTURAI le manda cada trámite y sigue con lo que vuelve.

El motor es el mismo Claude Code que corre el piloto de OMEGA, en su propio contenedor y su propia red. Con el
interruptor encendido (``FACTURADOR_MOTOR=claude``), cada consulta de un trámite (leer la foto, buscar el portal,
decidir cada pantalla, investigar un paso) la piensa Claude Code con sus herramientas: abre la foto del ticket y la
captura del portal, investiga en la web, delega en subagentes y lleva notas de su trámite. Todo un trámite es una
sola conversación de Claude Code en el motor.

Lo que no cambia: FACTURAI maneja el navegador y ejecuta cada acción con sus candados de siempre. La emisión final,
el CAPTCHA, las contraseñas y lo que toca al titular siguen pasando por su confirmación (``human_exposed``), y
ninguna acción de pagar o comprar pasa. Lo que vuelve del motor se guarda en el flujo de siempre: eventos,
ticket y factura verificada.

Interruptor y respaldo:
- ``FACTURADOR_MOTOR``: ``claude`` usa el motor; vacío o ``propio`` deja todo como siempre.
- ``FACTURADOR_MOTOR_CLAUDE_RESPALDO``: con ``1`` (omisión), si el motor no contesta, la consulta la resuelve el
  proveedor de IA de siempre (Ajustes) y el trámite sigue. Con ``0`` el error sube como cualquier otro.

La llave entre FACTURAI y el motor se lee de un archivo (``FACTURADOR_MOTOR_CLAUDE_LLAVE``); nunca se escribe en
el código, en registros ni en mensajes.
"""
from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .auth import PlanError

NOMBRE = 'motor_claude'
URL_OMISION = 'http://motor-claude:7690'
LLAVE_OMISION = '/run/secrets/motor_claude_llave'
MODELO_OMISION = 'claude-opus-5-5'
MODELO_OK = re.compile(r'opus|sonnet|haiku|fable|claude-[a-z0-9-]{1,64}')
ESFUERZOS = ('low', 'medium', 'high', 'xhigh', 'max')
# «Foto → portal → factura»: leer el ticket, encontrar su portal, cada pantalla y lo que haya que investigar.
# El chat, WhatsApp y la constancia siguen con el proveedor de siempre: ahí cuenta más contestar rápido.
TAREAS_OMISION = ('leer_ticket', 'buscar_portal', 'paso_portal', 'investigar')
TIEMPO_OMISION = 1800
ESPERA_OMISION = 450
IMAGENES = {'image/jpeg', 'image/png', 'image/webp', 'image/gif'}
# Un motor ocupado con otros trámites se espera; lo demás va al respaldo.
ESPERA_OCUPADO = 90


def activo(environ=None) -> bool:
    """El interruptor: ``FACTURADOR_MOTOR=claude``."""
    env = os.environ if environ is None else environ
    return (env.get('FACTURADOR_MOTOR') or '').strip().lower() == 'claude'


def _entero(texto, omision: int, minimo: int, maximo: int) -> int:
    try:
        return max(minimo, min(maximo, int(texto)))
    except (TypeError, ValueError):
        return omision


def segundos_por_intento(base: int, environ=None) -> int:
    """Tiempo activo de un intento en el portal. Con el motor se piensa más cada pantalla: se le da más."""
    env = os.environ if environ is None else environ
    if not activo(env):
        return base
    return max(base, _entero(env.get('FACTURADOR_MOTOR_CLAUDE_TIEMPO'), TIEMPO_OMISION, 60, 4 * 3600))


class MotorClaude:
    """Cliente del motor con la misma forma que los proveedores de IA (``infer`` / ``infer_measured``)."""
    name = NOMBRE
    label = 'Motor Claude Code'

    def __init__(self, environ=None, client: httpx.Client | None = None):
        env = os.environ if environ is None else environ
        url = (env.get('FACTURADOR_MOTOR_CLAUDE_URL') or URL_OMISION).strip().rstrip('/')
        partes = urlsplit(url)
        if partes.scheme not in {'http', 'https'} or not partes.hostname or partes.username or partes.password:
            url = URL_OMISION
        self.url = url
        self.archivo_llave = Path(env.get('FACTURADOR_MOTOR_CLAUDE_LLAVE') or LLAVE_OMISION)
        modelo = (env.get('FACTURADOR_MOTOR_CLAUDE_MODELO') or '').strip()
        self.modelo = modelo if MODELO_OK.fullmatch(modelo) else MODELO_OMISION
        piso = (env.get('FACTURADOR_MOTOR_CLAUDE_ESFUERZO') or '').strip().lower()
        self.piso = piso if piso in ESFUERZOS else 'high'
        tareas = env.get('FACTURADOR_MOTOR_CLAUDE_TAREAS')
        self.tareas = ({t.strip() for t in tareas.split(',') if t.strip()} if tareas is not None
                       else set(TAREAS_OMISION))
        self.respaldo = (env.get('FACTURADOR_MOTOR_CLAUDE_RESPALDO') or '1').strip() != '0'
        self.espera = _entero(env.get('FACTURADOR_MOTOR_CLAUDE_ESPERA'), ESPERA_OMISION, 30, 1800)
        # trust_env=False: la llave nunca sale por un proxy del entorno, solo hacia el motor.
        self.client = client or httpx.Client(timeout=httpx.Timeout(self.espera + 60, connect=5),
                                             follow_redirects=False, trust_env=False)
        self.lock = threading.Lock()
        self._llave = ''
        self.cuentas: dict[str, dict] = {}

    # ---------------------------------------------------------------- configuración

    def atiende(self, tarea: str) -> bool:
        return tarea in self.tareas

    def esfuerzo(self, pedido: str) -> str:
        """El mayor entre lo que pide FACTURAI y el piso del motor: el motor nunca piensa menos que su piso."""
        pedido = pedido if pedido in ESFUERZOS else self.piso
        return max(pedido, self.piso, key=ESFUERZOS.index)

    def llave(self) -> str:
        with self.lock:
            if self._llave:
                return self._llave
            try:
                valor = self.archivo_llave.read_text(encoding='ascii').strip()
            except (OSError, UnicodeDecodeError):
                valor = ''
            if len(valor) < 32 or not re.fullmatch(r'[A-Za-z0-9._~+/=-]+', valor):
                raise PlanError('El motor Claude Code no tiene su llave configurada en FACTURAI.', 'unavailable',
                                code='motor_sin_llave')
            self._llave = valor
            return valor

    # ---------------------------------------------------------------- HTTP

    def _pedir(self, metodo: str, ruta: str, cuerpo: dict | None = None, *, timeout: float | None = None) -> dict:
        encabezados = {'Authorization': 'Bearer ' + self.llave()}
        try:
            respuesta = self.client.request(metodo, self.url + ruta, json=cuerpo, headers=encabezados,
                                            timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT)
        except httpx.TimeoutException:
            raise PlanError('El motor Claude Code tardó demasiado en contestar.', 'transient',
                            code='motor_tiempo') from None
        except httpx.HTTPError:
            raise PlanError('El motor Claude Code no contesta.', 'unavailable', code='motor_caido') from None
        try:
            datos = respuesta.json()
        except ValueError:
            datos = {}
        datos = datos if isinstance(datos, dict) else {}
        codigo = str(datos.get('error') or '')
        codigo = codigo if re.fullmatch(r'[a-z_]{1,40}', codigo) else ''
        if respuesta.status_code == 200:
            return datos
        if respuesta.status_code == 401:
            raise PlanError('El motor rechazó la llave de FACTURAI: los dos deben usar el mismo archivo de llave.',
                            'unavailable', code='motor_llave')
        if respuesta.status_code == 409:
            raise PlanError('El motor Claude Code no tiene sesión. Inicia sesión en su terminal o configura su acceso.',
                            'disconnected', code='motor_sin_sesion')
        if respuesta.status_code == 429 and codigo == 'limite':
            raise PlanError('La cuenta de Claude del motor llegó a su límite por ahora.', 'limit', 60,
                            code='motor_limite')
        if respuesta.status_code == 429:
            raise PlanError('El motor Claude Code está ocupado con otros trámites.', 'transient', 5,
                            code='motor_ocupado')
        if respuesta.status_code == 504:
            raise PlanError('El motor Claude Code tardó demasiado en esta consulta.', 'transient',
                            code='motor_tiempo')
        if respuesta.status_code in {400, 413}:
            raise PlanError('El motor Claude Code no aceptó la consulta.', 'model', code='motor_' + (codigo or 'pedido'))
        raise PlanError('El motor Claude Code no completó la consulta.', 'transient', code='motor_' + (codigo or 'fallo'))

    # ---------------------------------------------------------------- contenido

    @staticmethod
    def contenido(content) -> list[dict]:
        """Partes del programa (input_text, input_image con data URL) → partes del motor (texto, imagen)."""
        partes = []
        for parte in content if isinstance(content, list) else [{'type': 'input_text', 'text': str(content or '')}]:
            tipo = parte.get('type') if isinstance(parte, dict) else None
            if tipo == 'input_text':
                texto = str(parte.get('text') or '')
                if texto.strip():
                    partes.append({'tipo': 'texto', 'texto': texto})
            elif tipo == 'input_image':
                hallado = re.fullmatch(r'data:([\w/+.-]+);base64,([A-Za-z0-9+/=\s]+)', str(parte.get('image_url') or ''))
                if not hallado or hallado.group(1).lower() not in IMAGENES:
                    raise PlanError('Esta imagen tiene un formato que el motor no recibe. Usa JPEG o PNG.', 'model')
                partes.append({'tipo': 'imagen', 'mime': hallado.group(1).lower(),
                               'datos': re.sub(r'\s', '', hallado.group(2))})
            else:
                raise PlanError('La solicitud tiene un tipo de contenido que el motor no recibe.', 'model')
        return partes

    # ---------------------------------------------------------------- consultas

    def infer(self, instructions, content, output_type, *, effort='medium', web_search=False, tramite=''):
        return self.infer_measured(instructions, content, output_type, effort=effort, web_search=web_search,
                                   tramite=tramite)[0]

    def infer_measured(self, instructions, content, output_type, *, effort='medium', web_search=False, tramite=''):
        from .proveedores_ia import anthropic_schema  # Aquí y no arriba: proveedores_ia importa este módulo.

        esfuerzo = self.esfuerzo(effort)
        cuerpo = {'tramite': tramite or '', 'instrucciones': str(instructions or ''),
                  'contenido': self.contenido(content), 'esquema': anthropic_schema(output_type),
                  'modelo': self.modelo, 'esfuerzo': esfuerzo}
        inicio = time.monotonic()
        limite = inicio + ESPERA_OCUPADO
        while True:
            try:
                datos = self._pedir('POST', '/consulta', cuerpo)
                break
            except PlanError as exc:
                if exc.code != 'motor_ocupado' or time.monotonic() + exc.retry_after > limite:
                    raise
                time.sleep(exc.retry_after)
        try:
            resultado = output_type.model_validate(datos.get('salida'))
        except ValueError as exc:
            raise PlanError('El motor Claude Code devolvió datos fuera del esquema.', 'model',
                            code='motor_esquema') from exc
        if tramite:
            with self.lock:
                cuenta = self.cuentas.setdefault(tramite, {'consultas': 0, 'respaldo': 0, 'segundos': 0.0})
                cuenta['consultas'] += 1
                cuenta['segundos'] = round(cuenta['segundos'] + time.monotonic() - inicio, 1)
        uso = datos.get('uso') if isinstance(datos.get('uso'), dict) else {}
        modelo = datos.get('modelo') if isinstance(datos.get('modelo'), str) and MODELO_OK.fullmatch(datos['modelo']) \
            else self.modelo
        usage = {'model': modelo, 'effort': esfuerzo,
                 'input_tokens': uso.get('input_tokens'), 'output_tokens': uso.get('output_tokens')}
        if web_search:
            fuentes = [f for f in datos.get('fuentes') or [] if isinstance(f, str) and urlsplit(f).scheme == 'https']
            return (resultado, fuentes), usage
        return resultado, usage

    def anotar_respaldo(self, tramite: str) -> None:
        if tramite:
            with self.lock:
                cuenta = self.cuentas.setdefault(tramite, {'consultas': 0, 'respaldo': 0, 'segundos': 0.0})
                cuenta['respaldo'] += 1

    # ---------------------------------------------------------------- trámite

    def abrir(self, tramite: str, contenido: list, dominios: list[str]) -> dict:
        """Deja en el motor la foto del ticket y los dominios del portal a los que puede consultar."""
        return self._pedir('POST', '/abrir', {'tramite': tramite, 'contenido': self.contenido(contenido),
                                              'dominios': list(dominios)[:20]}, timeout=60)

    def cerrar(self, tramite: str) -> dict:
        """Cierra el trámite en el motor (borra ahí sus copias de trabajo) y devuelve su cuenta, sin contenido."""
        with self.lock:
            cuenta = self.cuentas.pop(tramite, None) or {'consultas': 0, 'respaldo': 0, 'segundos': 0.0}
        try:
            self._pedir('POST', '/cerrar', {'tramite': tramite}, timeout=30)
            cuenta['cerrado'] = True
        except PlanError:
            cuenta['cerrado'] = False
        return cuenta

    def estado(self) -> dict:
        try:
            datos = self._pedir('GET', '/estado', timeout=20)
        except PlanError as exc:
            return {'status': exc.status, 'message': str(exc), 'model': self.modelo}
        return {'status': 'ready' if datos.get('sesion') else 'disconnected', 'model': self.modelo,
                'message': '' if datos.get('sesion') else 'El motor no tiene sesión de Claude Code.',
                'ocupados': datos.get('ocupados'), 'capacidad': datos.get('capacidad')}

    def close(self) -> None:
        self.client.close()


# -------------------------------------------------------------------- uno por proceso

_MOTOR: MotorClaude | None = None
_CANDADO = threading.Lock()


def motor(environ=None) -> MotorClaude | None:
    """El motor del proceso si el interruptor está encendido; si no, None y todo sigue como siempre."""
    global _MOTOR
    if not activo(environ):
        return None
    with _CANDADO:
        if _MOTOR is None:
            _MOTOR = MotorClaude(environ)
        return _MOTOR


def reiniciar() -> None:
    """Olvida el motor del proceso (para pruebas o tras cambiar la configuración)."""
    global _MOTOR
    with _CANDADO:
        if _MOTOR is not None:
            _MOTOR.close()
        _MOTOR = None


def abrir_tramite(tramite: str, contenido: list, dominios: list[str]) -> bool:
    actual = motor()
    if actual is None:
        return False
    actual.abrir(tramite, contenido, dominios)
    return True


def cerrar_tramite(tramite: str) -> dict | None:
    actual = motor()
    return None if actual is None else actual.cerrar(tramite)


__all__ = ['MotorClaude', 'abrir_tramite', 'activo', 'cerrar_tramite', 'motor', 'reiniciar', 'segundos_por_intento']
