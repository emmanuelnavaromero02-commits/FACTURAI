# Motor Claude Code

Es el mismo motor de Claude Code que usa el piloto de OMEGA, puesto a trabajar dentro de FACTURAI. Con el motor encendido, cada trámite (foto → portal → factura) lo piensa Claude Code: lee la foto, busca el portal, decide cada pantalla e investiga lo que haga falta.

Para eso usa sus herramientas:

- abre la foto del ticket y la captura del portal;
- investiga en la web;
- delega en subagentes;
- razona a fondo;
- lleva notas en la carpeta de su trámite.

Todo el trámite es una sola conversación de Claude Code.

## Qué no cambia

- **FACTURAI sigue manejando el navegador.** Ejecuta cada acción con sus candados de siempre.
- **La emisión final la confirma Emmanuel** cuando no está permitida la emisión automática. Lo mismo pasa con el CAPTCHA, las contraseñas y todo lo que toca al titular (`human_exposed`).
- **Ninguna acción de pagar, comprar o transferir pasa.** El motor no tiene terminal ni ve datos de tarjeta.
- **El resultado se guarda en el flujo de siempre:** eventos del ticket, estado y factura verificada.
- **El motor de siempre se queda de respaldo.** Si el motor no contesta, la consulta la resuelve el proveedor de IA de Ajustes y el trámite sigue.

## Cómo está armado

- `compose.motor-claude.yaml` se suma a `compose.yaml`. Sin él, FACTURAI arranca exactamente como siempre.
- `infra/motor-claude/` tiene el contenedor: Dockerfile, el servicio `servicio.py`, los scripts para encender y apagar, y la unidad de systemd.
- `facturador/motor_claude.py` es el adaptador. Lo usan el selector de IA y el corredor de trámites (`runner.py`).

### Redes

| Red | Dirección del motor | Para qué |
|---|---|---|
| `facturai_motor_ingreso` | 172.30.249.2 | Red interna, sin salida. Solo FACTURAI habla con el motor por ella. |
| `facturai_motor_salida` | 172.30.250.2 | Salida a internet: solo HTTPS (TCP 443) y nada hacia redes privadas. |

Las dos direcciones fijas quedan fuera del rango que reparte Docker (`ip_range`). Así ningún contenedor se queda con la dirección del motor al reiniciar, que es la trampa que ya pasó en OMEGA.

La terminal para iniciar sesión en Claude Code queda en `127.0.0.1:17922` de la máquina y solo se abre por túnel SSH.

## Qué variables pide

Las llaves nunca se escriben en el repositorio, en `compose` ni en `.env`. Cada una vive en un archivo fuera del repositorio y del volumen de datos, con `chown 10001` y `chmod 400`. En el `.env` de la máquina solo va la ruta de cada archivo.

| Variable | Valor por omisión | Qué hace |
|---|---|---|
| `FACTURADOR_MOTOR_CLAUDE_LLAVE_ARCHIVO` | (obligatoria) | Archivo con la llave entre FACTURAI y el motor. Se crea con `openssl rand -base64 48`. |
| `FACTURADOR_MOTOR_CLAUDE_TOKEN_ARCHIVO` | ninguno | Opcional. Acceso de la suscripción de Claude, generado con `claude setup-token`. |
| `FACTURADOR_MOTOR_CLAUDE_API_ARCHIVO` | ninguno | Opcional. Llave de API de Anthropic. |
| `FACTURADOR_MOTOR` | `claude` | El interruptor: `claude` usa el motor y `propio` usa el motor de siempre. |
| `FACTURADOR_MOTOR_CLAUDE_MODELO` | `claude-opus-5-5` | Modelo del motor. |
| `FACTURADOR_MOTOR_CLAUDE_ESFUERZO` | `high` | Esfuerzo mínimo de razonamiento: `low`, `medium`, `high`, `xhigh` o `max`. |
| `FACTURADOR_MOTOR_CLAUDE_TAREAS` | `leer_ticket,buscar_portal,paso_portal,investigar` | Qué consultas van al motor. El chat, WhatsApp y la constancia siguen con el proveedor de siempre. |
| `FACTURADOR_MOTOR_CLAUDE_RESPALDO` | `1` | Con `1`, si el motor no contesta, usa el proveedor de siempre. Con `0` el trámite se detiene. |
| `FACTURADOR_MOTOR_CLAUDE_TIEMPO` | `1800` | Segundos de trabajo por intento en el portal. Sin motor son 600. |
| `FACTURADOR_MOTOR_CLAUDE_A_LA_VEZ` | `2` | Consultas que el motor atiende al mismo tiempo. |
| `FACTURADOR_MOTOR_CLAUDE_ESPERA` | `450` | Segundos máximos por consulta. |
| `FACTURADOR_MOTOR_CLAUDE_VUELTAS` | `40` | Vueltas de herramientas por consulta. |

Si no hay token ni llave de API, Claude Code entra con el inicio de sesión de su terminal, igual que en OMEGA. Esa sesión la guarda el volumen `motor_claude_home`.

## Cómo se enciende

En la máquina, desde la carpeta de FACTURAI:

1. Crea la llave del motor fuera del repositorio:

   ```bash
   mkdir -p ../facturai-llave
   openssl rand -base64 48 > ../facturai-llave/motor-claude.key
   sudo chown 10001 ../facturai-llave/motor-claude.key
   sudo chmod 400 ../facturai-llave/motor-claude.key
   ```

2. En el `.env` de la máquina, pon la ruta: `FACTURADOR_MOTOR_CLAUDE_LLAVE_ARCHIVO=../facturai-llave/motor-claude.key`.
3. Enciende el motor. El script pone las reglas de red y luego arranca todo:

   ```bash
   bash infra/motor-claude/encender.sh
   ```

4. Inicia sesión de Claude Code una sola vez. Este paso le toca a Emmanuel porque lleva un código:
   - abre el túnel con `ssh -N -L 127.0.0.1:17922:127.0.0.1:17922 USUARIO@MAQUINA`;
   - entra a `http://127.0.0.1:17922/motor-claude/terminal/`;
   - autoriza con la cuenta de la suscripción y pega el código en esa terminal.

   Si prefieres, en lugar de esto guarda un token en `FACTURADOR_MOTOR_CLAUDE_TOKEN_ARCHIVO`.
5. Para que las reglas vuelvan solas después de reiniciar la máquina, instala la unidad:

   ```bash
   sudo cp infra/motor-claude/facturai-motor-claude.service /etc/systemd/system/
   sudo systemctl enable facturai-motor-claude
   ```

   Antes ajusta su ruta (`/opt/facturai`) si FACTURAI vive en otra carpeta.

Para comprobar que está listo, corre `docker compose -f compose.yaml -f compose.motor-claude.yaml exec -T motor-claude claude auth status --text`. En cada ticket aparece el evento «El trámite va con el motor Claude Code». En el uso de IA, sus consultas salen como `motor_claude`.

## Cómo se apaga

- **Del todo:** corre `bash infra/motor-claude/apagar.sh`. Detiene el motor y recrea FACTURAI sin el archivo del motor, así que vuelve al motor de siempre. No borra el volumen ni las reglas.
- **Solo el interruptor:** pon `FACTURADOR_MOTOR=propio` en el `.env` y corre `docker compose -f compose.yaml -f compose.motor-claude.yaml up -d facturador`. El motor sigue encendido, pero nadie lo usa.

## Qué guarda el motor

En su carpeta de trabajo el motor guarda una copia de la foto, las capturas de cada consulta, sus notas y la conversación de Claude Code. Al terminar el trámite, FACTURAI le pide cerrarlo y el motor borra esas copias. Un trámite que nunca se cerró se barre tras 7 días sin uso (`MOTOR_DIAS`).

El expediente del ticket no se toca: sigue entero en el volumen de FACTURAI.
