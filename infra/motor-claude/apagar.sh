#!/usr/bin/env bash
# Apaga el motor Claude Code y deja FACTURAI con su motor de siempre. No borra nada: el volumen
# del motor (su inicio de sesión) y las reglas de red se quedan para la próxima vez.
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."

docker compose -f compose.yaml -f compose.motor-claude.yaml stop motor-claude
# FACTURAI se recrea sin el archivo del motor: sin FACTURADOR_MOTOR vuelve al motor propio.
docker compose -f compose.yaml up -d facturador
