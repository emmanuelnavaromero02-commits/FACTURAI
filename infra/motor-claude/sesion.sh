#!/bin/sh
# Lo que abre la terminal del motor: el inicio de sesión oficial de Claude Code con la suscripción.
# El código de la página de Anthropic se pega solo aquí; no viaja por otro canal.
set -eu

signed_in() {
    claude auth status --json | grep -Eq '"loggedIn"[[:space:]]*:[[:space:]]*true'
}

if [ -s /run/secrets/motor_claude_token ] || [ -s /run/secrets/motor_claude_api ]; then
    printf '%s\n' 'El motor entra con el acceso guardado como secreto; no hace falta iniciar sesión aquí.'
    sleep 3
    exit 0
fi

if ! signed_in; then
    if ! timeout --foreground --kill-after=5s 10m claude auth login --claudeai || ! signed_in; then
        printf '\n%s\n' MOTOR_CLAUDE_SIN_SESION
        sleep 1
        exit 1
    fi
fi

printf '\033[2J\033[3J\033[H%s\n' MOTOR_CLAUDE_LISTO
claude auth status --text || true
sleep 5
