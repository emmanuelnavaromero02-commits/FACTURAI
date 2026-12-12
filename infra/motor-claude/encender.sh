#!/usr/bin/env bash
# Enciende el motor Claude Code de FACTURAI en la máquina (lo mismo que start-pilot.sh del piloto de OMEGA).
#
# 1. Pone las reglas de red de las dos direcciones fijas del motor ANTES de arrancarlo:
#    - 172.30.250.2 (salida): solo HTTPS (TCP 443) a internet; nada a redes privadas ni a la máquina.
#    - 172.30.249.2 (red privada con FACTURAI): no abre conexiones; solo contesta las de FACTURAI.
# 2. Arranca FACTURAI con el motor: docker compose -f compose.yaml -f compose.motor-claude.yaml up -d.
#
# Se puede repetir. Tras reiniciar la máquina lo vuelve a correr facturai-motor-claude.service.
# Uso: bash infra/motor-claude/encender.sh            (construye la imagen)
#      bash infra/motor-claude/encender.sh --no-build (la que ya está)
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."

forward_chain=FACTURAI_MOTOR_OUT
input_chain=FACTURAI_MOTOR_IN
egress_address=172.30.250.2/32
ingress_address=172.30.249.2/32

add_rule() {
    if ! sudo -n iptables -w 5 -C "$@" >/dev/null 2>&1; then
        sudo -n iptables -w 5 -A "$@"
    fi
}

attach_chain() {
    local parent="$1" chain="$2" source_address="$3"
    if ! sudo -n iptables -w 5 -C "$parent" -s "$source_address" -j "$chain" 2>/dev/null; then
        sudo -n iptables -w 5 -I "$parent" 1 -s "$source_address" -j "$chain"
    fi
}

for chain in "$forward_chain" "$input_chain"; do
    if ! sudo -n iptables -w 5 -S "$chain" >/dev/null 2>&1; then
        sudo -n iptables -w 5 -N "$chain"
    fi
    add_rule "$chain" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
done

for cidr in 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 168.63.129.16/32 169.254.0.0/16 \
            172.16.0.0/12 192.168.0.0/16 224.0.0.0/4 240.0.0.0/4; do
    add_rule "$forward_chain" -d "$cidr" -j REJECT
done
add_rule "$forward_chain" -p tcp --dport 443 -j RETURN
add_rule "$forward_chain" -j REJECT
add_rule "$input_chain" -j REJECT

attach_chain DOCKER-USER "$forward_chain" "$egress_address"
attach_chain INPUT "$input_chain" "$egress_address"
attach_chain DOCKER-USER "$input_chain" "$ingress_address"
attach_chain INPUT "$input_chain" "$ingress_address"

if [ "$#" -eq 0 ]; then
    set -- --build
fi
docker compose -f compose.yaml -f compose.motor-claude.yaml up -d "$@"
