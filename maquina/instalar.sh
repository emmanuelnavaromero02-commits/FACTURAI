#!/bin/sh
# Prepara una máquina Ubuntu 22.04 nueva para el FACTURAI de una sola persona:
#   - un motor de contenedores solo para FACTURAI, dentro de su propia red privada;
#   - la puerta por aparato, con nombre y certificado propios (puertos 80 y 443).
# No arranca FACTURAI ni copia datos: esos pasos están en maquina/LEEME.md.
#
# Uso, como root, con la carpeta del repositorio copiada a la máquina:
#   sh maquina/instalar.sh <nombre-publico> <ip-publica>
# Se puede repetir: no pisa el compose.yaml que ya esté en uso ni los datos.
set -eu

# Las mismas versiones del servidor donde FACTURAI ya trabajaba.
DOCKER='5:29.10.0-1~ubuntu.22.04~jammy'
CONTAINERD='2.4.2-4~ubuntu.22.04~jammy'
COMPOSE='5.7.1-1~ubuntu.22.04~jammy'
BUILDX='0.39.0-1~ubuntu.22.04~jammy'
DOCKER_HUELLA='9DC858229FC7DD38854AE2D88D81803C0EBFCD88'
CADDY='2.11.9'
CADDY_SHA512='0e85544340290a16ce4bfb76fe7d65e9de1bf3a6e67f5ccfff30b30d27ea4c73e078077b7bf3e58ae60b6b12e44327705287059c775bca5782e8ee85ea7edd75'

sitio="${1:?Falta el nombre público, por ejemplo facturas.ejemplo.com}"
ip="${2:?Falta la dirección IP pública de esta máquina}"
aqui="$(cd "$(dirname "$0")" && pwd)"
repo="$(dirname "$aqui")"
base=/var/lib/docker/facturai-deploy

falla() { echo "$1" >&2; exit 1; }

[ "$(id -u)" = 0 ] || falla 'Ejecuta con sudo.'
. /etc/os-release
[ "${VERSION_ID:-}" = 22.04 ] || falla 'Este instalador se probó en Ubuntu 22.04.'
printf '%s' "$ip" | grep -Eq '^[0-9]{1,3}(\.[0-9]{1,3}){3}$' || falla 'La IP pública no es válida.'
printf '%s' "$sitio" | grep -Eq '^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$' || falla 'El nombre público no es válido (va sin https y sin puerto).'
for archivo in "$aqui/engine.json" "$aqui/compose.yaml" "$aqui/facturai-network.py" \
    "$aqui/facturai-egress.nft.plantilla" "$aqui/facturai-engine.service" "$aqui/facturai-network.service" \
    "$repo/docker/chromium-seccomp.json" "$repo/puerta/puerta.py" "$repo/puerta/Caddyfile.propia" \
    "$repo/puerta/propia.conf" "$repo/puerta/facturai-puerta.service" "$repo/puerta/facturai-puerta-proxy.service"; do
    [ -f "$archivo" ] || falla "Falta $archivo: copia completas las carpetas maquina, puerta y docker."
done

echo '== Carpetas'
install -d -m 0700 "$base" "$base/config" "$base/releases" "$base/tmp" "$base/backups" "$base/packages"

echo '== Paquetes del sistema'
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
apt-get update -q
apt-get install -y -q --no-install-recommends ca-certificates curl gnupg nftables slirp4netns

echo '== Docker, del repositorio oficial y con la llave comprobada'
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o "$base/packages/docker.asc"
huella="$(gpg --show-keys --with-colons "$base/packages/docker.asc" | awk -F: '$1 == "fpr" { print $10; exit }')"
[ "$huella" = "$DOCKER_HUELLA" ] || falla 'La llave del repositorio de Docker no es la esperada.'
install -d -m 0755 /etc/apt/keyrings
install -m 0644 "$base/packages/docker.asc" /etc/apt/keyrings/docker.asc
printf '%s\n' 'deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu jammy stable' \
    > /etc/apt/sources.list.d/docker.list
apt-get update -q
apt-get install -y -q --no-install-recommends "docker-ce=$DOCKER" "docker-ce-cli=$DOCKER" \
    "containerd.io=$CONTAINERD" "docker-compose-plugin=$COMPOSE" "docker-buildx-plugin=$BUILDX"
apt-mark hold docker-ce docker-ce-cli containerd.io docker-compose-plugin docker-buildx-plugin > /dev/null
# El motor general de la máquina no se usa: FACTURAI corre en el suyo, dentro de su red privada.
systemctl disable --now docker.service docker.socket containerd.service

echo '== Motor y red privados de FACTURAI'
install -m 0644 "$aqui/engine.json" "$repo/docker/chromium-seccomp.json" "$base/config/"
install -m 0755 "$aqui/facturai-network.py" "$base/config/"
[ -f "$base/config/compose.yaml" ] || install -m 0600 "$aqui/compose.yaml" "$base/config/compose.yaml"
# FACTURAI no puede llamar a redes internas ni a la dirección pública de su propia máquina.
sed "s/@IP_PUBLICA@/$ip/" "$aqui/facturai-egress.nft.plantilla" > "$base/config/facturai-egress.nft"
nft -c -f "$base/config/facturai-egress.nft"
install -m 0644 "$aqui/facturai-engine.service" "$aqui/facturai-network.service" /etc/systemd/system/

echo '== Puerta por aparato, con certificado propio'
install -d -m 0755 /opt/facturai-puerta /etc/systemd/system/facturai-puerta-proxy.service.d
install -m 0644 "$repo/puerta/puerta.py" /opt/facturai-puerta/puerta.py
install -m 0644 "$repo/puerta/Caddyfile.propia" /opt/facturai-puerta/Caddyfile
if ! /opt/facturai-puerta/caddy version 2> /dev/null | grep -q "^v$CADDY "; then
    paquete="$base/packages/caddy_${CADDY}_linux_amd64.tar.gz"
    curl -fsSL -o "$paquete" "https://github.com/caddyserver/caddy/releases/download/v$CADDY/caddy_${CADDY}_linux_amd64.tar.gz"
    printf '%s  %s\n' "$CADDY_SHA512" "$paquete" | sha512sum -c - > /dev/null \
        || falla 'El paquete de Caddy no coincide con la suma esperada.'
    tar -xzf "$paquete" -C /opt/facturai-puerta caddy
    chown root:root /opt/facturai-puerta/caddy
    chmod 0755 /opt/facturai-puerta/caddy
fi
printf 'FACTURAI_PUERTA_SITIO=%s\n' "$sitio" > /etc/facturai-puerta.env
chmod 0644 /etc/facturai-puerta.env
install -m 0644 "$repo/puerta/facturai-puerta.service" "$repo/puerta/facturai-puerta-proxy.service" /etc/systemd/system/
install -m 0644 "$repo/puerta/propia.conf" /etc/systemd/system/facturai-puerta-proxy.service.d/propia.conf
install -d -m 0700 "$base/tmp/caddy-revision"
FACTURAI_PUERTA_SITIO="$sitio" HOME="$base/tmp/caddy-revision" XDG_DATA_HOME="$base/tmp/caddy-revision" \
    XDG_CONFIG_HOME="$base/tmp/caddy-revision" \
    /opt/facturai-puerta/caddy validate --config /opt/facturai-puerta/Caddyfile --adapter caddyfile > /dev/null \
    || falla 'El archivo del proxy no pasó la revisión de Caddy.'

echo '== Memoria de reserva'
if ! swapon --show=NAME --noheadings | grep -q .; then
    fallocate -l 2G /swapfile
    chmod 600 /swapfile
    mkswap /swapfile > /dev/null
    swapon /swapfile
    grep -q '^/swapfile ' /etc/fstab || printf '%s\n' '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo '== Arranque'
systemctl daemon-reload
systemctl enable --now facturai-engine.service
systemctl enable --now facturai-puerta.service facturai-puerta-proxy.service

echo
echo "Listo. Motor: sudo docker -H unix:///run/facturai-engine/docker.sock ps"
echo "Puerta:  https://$sitio/  (sin aparatos con permiso; el panel todavía no está arrancado)"
echo 'Sigue con maquina/LEEME.md: traer la imagen, copiar los datos y arrancar FACTURAI.'
