#!/usr/bin/env python3
"""Comprueba desde fuera que la puerta de FACTURAI no deja pasar a nadie sin permiso.

Uso:  python3 comprobar.py https://facturas.ejemplo.com[:puerto]

Solo lee: no aprueba aparatos ni cambia nada. Deja un número pendiente, que caduca solo a los
10 minutos. Termina con 0 si todo salió como debe y con 1 si algo falló.
"""
import secrets
import socket
import ssl
import sys
from urllib.parse import urlsplit

COOKIE = '__Host-facturai_puerta'
TIMEOUT = 10
# What only the panel answers: seeing it means a request crossed the door.
PANEL_MARKS = (b'"detail"', b'"status":"ok"', b'"status": "ok"', b'<title>FACTURAI</title>')
METHODS = ('GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS')
PATHS = ('/', '/api/state', '/api/jobs', '/verificar', '/healthz', '/manifest.webmanifest', '/app.js',
         '/api/browser/frame')
ODD_TARGETS = (
    'x:y:/_puerta/', 'x:y:/api/state', '*', 'api/state', '@otro.ejemplo.com/',
    'http://127.0.0.1:8765/api/state', 'https://otro.ejemplo.com@127.0.0.1:8765/',
    '/_puerta/../api/state', '/_puerta/%2e%2e/api/state', '/_puerta/..%2fapi/state', '/_puerta/;/api/state',
    '//api/state', '/./api/state', '/api/state?x=/_puerta/', '/_puertaX', '/_PUERTA/', '/VERIFICAR',
    '/_puerta/%00', '/api/state%20HTTP/1.1',
)


class Answer:
    def __init__(self, raw):
        head, _, self.body = raw.partition(b'\r\n\r\n')
        lines = head.decode('latin-1').split('\r\n')
        parts = lines[0].split(' ', 2)
        self.status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        self.headers = [tuple(part.strip() for part in line.split(':', 1)) for line in lines[1:] if ':' in line]
        self.count = raw.count(b'HTTP/1.1 ') + raw.count(b'HTTP/1.0 ')
        self.crossed = any(mark in raw for mark in PANEL_MARKS)

    def header(self, name):
        return [value for key, value in self.headers if key.lower() == name.lower()]

    def denied(self):
        """Not a pass and not an answer from the panel."""
        return self.status and not 200 <= self.status < 300 and not self.crossed


class Site:
    def __init__(self, base):
        parts = urlsplit(base)
        if parts.scheme != 'https' or not parts.hostname or parts.path not in ('', '/'):
            raise SystemExit('Indica la dirección así: https://nombre o https://nombre:puerto')
        self.name = parts.hostname
        self.port = parts.port or 443
        self.authority = self.name if self.port == 443 else f'{self.name}:{self.port}'
        self.context = ssl.create_default_context()
        self.context.set_alpn_protocols(['http/1.1'])

    def exchange(self, raw, *, secure=True, port=None):
        """One connection, the bytes as written, and everything the server answers."""
        chunks = []
        with socket.create_connection((self.name, port or self.port), timeout=TIMEOUT) as plain:
            channel = plain
            try:
                if secure:
                    channel = self.context.wrap_socket(plain, server_hostname=self.name)
                channel.sendall(raw)
                while True:
                    chunk = channel.recv(65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
            except OSError:
                # A refused or cut connection is an answer too: nothing came back.
                pass
            finally:
                if channel is not plain:
                    with_errors_ignored(channel.close)
        return b''.join(chunks)

    def ask(self, target, method='GET', headers=(), host=None, body=b'', **where):
        lines = [f'{method} {target} HTTP/1.1', f'Host: {host or self.authority}', 'Connection: close',
                 'User-Agent: comprobar-puerta']
        lines += [f'{key}: {value}' for key, value in headers]
        if body:
            lines.append(f'Content-Length: {len(body)}')
        return Answer(self.exchange(('\r\n'.join(lines) + '\r\n\r\n').encode('latin-1') + body, **where))

    def expires(self):
        with socket.create_connection((self.name, self.port), timeout=TIMEOUT) as plain:
            with self.context.wrap_socket(plain, server_hostname=self.name) as channel:
                return channel.getpeercert().get('notAfter', '')

    def open_port(self, port):
        try:
            with socket.create_connection((self.name, port), timeout=4):
                return True
        except OSError:
            return False


def with_errors_ignored(action):
    try:
        action()
    except OSError:
        pass


def check(site):
    results = []

    def note(good, what, seen=''):
        results.append((bool(good), what, str(seen)))

    note(True, 'El certificado es válido para el nombre', 'vence ' + site.expires())

    browser = (('Accept', 'text/html'), ('Sec-Fetch-Mode', 'navigate'), ('Sec-Fetch-Dest', 'document'))
    answer = site.ask('/', headers=browser)
    note(answer.status == 302 and answer.header('Location') == ['/_puerta/'] and not answer.crossed,
         'Sin permiso, abrir la dirección manda a la página del número', answer.status)
    answer = site.ask('/api/state')
    note(answer.status == 401 and not answer.crossed, 'Sin permiso, los datos del panel contestan 401', answer.status)

    page = site.ask('/_puerta/')
    cookies = page.header('Set-Cookie')
    cookie = cookies[0] if len(cookies) == 1 else ''
    flags = [part.strip().lower() for part in cookie.split(';')[1:]]
    note(page.status == 403 and not page.crossed, 'La página del número contesta 403, nunca 2xx', page.status)
    note(cookie.startswith(COOKIE + '=') and {'secure', 'httponly', 'samesite=lax', 'path=/'} <= set(flags)
         and not any(flag.startswith('domain') for flag in flags),
         'La llave del aparato viaja solo por https, sin acceso desde la página y sin dominio', '; '.join(flags))
    note('no-store' in ' '.join(page.header('Cache-Control')), 'La página del número no se guarda en caché',
         page.header('Cache-Control'))
    mine = (('Cookie', cookie.split(';')[0]),) if cookie else ()

    answer = site.ask('/_puerta/', method='HEAD', headers=mine)
    note(answer.denied() and not answer.body, 'HEAD a la página del número no trae cuerpo ni pasa', answer.status)
    for method in ('POST', 'PUT', 'DELETE', 'PATCH', 'OPTIONS'):
        answer = site.ask('/_puerta/', method=method, headers=mine)
        note(answer.status == 405, f'{method} a la página del número se rechaza', answer.status)

    for target in ODD_TARGETS:
        for method in ('GET', 'OPTIONS'):
            answer = site.ask(target, method=method, headers=mine)
            if (target, method) == ('*', 'OPTIONS'):
                # The web server answers this one about itself, before any rule: it must say nothing.
                note(answer.denied() or (answer.status == 200 and not answer.body and not answer.crossed),
                     'A «OPTIONS *» contesta el propio servidor web, sin contenido', answer.status)
                continue
            note(answer.denied(), f'Destino raro «{target}» con {method} no pasa', answer.status)

    for path in PATHS:
        for method in METHODS:
            answer = site.ask(path, method=method)
            note(answer.denied(), f'{method} {path} sin llave no pasa', answer.status)

    planted = ('A' * 43, secrets.token_urlsafe(32), 'A' * 44, '', 'A' * 43 + '; ' + COOKIE + '=' + 'B' * 43)
    for value in planted:
        for path in ('/api/state', '/verificar'):
            answer = site.ask(path, headers=(('Cookie', f'{COOKIE}={value}'),))
            note(answer.denied(), f'Una llave inventada ({len(value)} letras) no pasa en {path}', answer.status)

    for host in ('otro.ejemplo.com', '127.0.0.1:8765', 'localhost'):
        answer = site.ask('/api/state', host=host)
        note(answer.status == 421 and not answer.crossed, f'Pedir con otro nombre ({host}) contesta 421', answer.status)

    hidden = f'GET /api/state HTTP/1.1\r\nHost: {site.authority}\r\n\r\n'.encode('latin-1')
    for path in ('/verificar', '/api/state', '/_puerta/'):
        answer = site.ask(path, headers=mine if path == '/_puerta/' else (), body=hidden)
        note(answer.denied() and answer.count == 1, f'Una petición escondida en el cuerpo de {path} no se atiende',
             f'{answer.status}, {answer.count} respuesta(s)')

    answer = site.ask('/api/state', headers=(('Origin', 'https://otro.ejemplo.com'),))
    note(answer.denied(), 'Con origen ajeno y sin llave no pasa', answer.status)

    if site.port == 443:
        answer = site.ask('/algo?x=1', secure=False, port=80)
        note(answer.status == 308 and answer.header('Location') == [f'https://{site.name}/algo?x=1'],
             'El puerto 80 solo manda a la dirección segura', f"{answer.status} {answer.header('Location')}")
        for target in ('@otro.ejemplo.com/', 'x:y:/algo', '*'):
            answer = site.ask(target, secure=False, port=80)
            elsewhere = [value for value in answer.header('Location') if not value.startswith(f'https://{site.name}/')]
            note(answer.status and not 200 <= answer.status < 300 and not elsewhere,
                 f'El puerto 80 no manda a otro sitio con el destino «{target}»', f"{answer.status} {answer.header('Location')}")
    for port in (8765, 8766, 2375, 2376):
        if port != site.port:
            note(not site.open_port(port), f'El puerto {port} no está abierto hacia fuera')
    return results


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 1:
        print(__doc__.strip())
        return 1
    # A terminal that cannot show every letter must not stop the report.
    with_errors_ignored(lambda: sys.stdout.reconfigure(errors='replace'))
    results = check(Site(arguments[0]))
    failed = [result for result in results if not result[0]]
    for good, what, seen in failed:
        print(f'FALLA  {what}  (se vio: {seen})')
    print(f'{len(results)} comprobaciones, {len(failed)} fallas.')
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
