#!/bin/sh
# Arranque del contenedor: el servicio de consultas (solo con la llave del motor) y la terminal de
# inicio de sesión de Claude Code, que se publica en 127.0.0.1 de la máquina y se abre por túnel SSH.
set -eu

if [ -s /run/secrets/motor_claude_llave ]; then
    python3 /usr/local/lib/motor-claude/servicio.py &
else
    echo 'motor-claude: sin llave del motor; el servicio de consultas no arranca.' >&2
fi

exec ttyd --port 7681 --base-path /motor-claude/terminal --writable --check-origin \
    --max-clients 1 --debug 3 --client-option 'titleFixed=FACTURAI · Motor Claude Code' "$@"
