# FACTURAI en su propia máquina

Para tener el FACTURAI de una sola persona en un servidor solo suyo, sin compartir máquina, nombre ni certificado con otra aplicación. Es el mismo panel del modo local, con dos piezas alrededor:

- **Un motor de contenedores solo para FACTURAI**, dentro de una red privada. FACTURAI sale a internet para abrir los portales, pero no puede llamar a redes internas, a los servicios internos de la nube ni a la dirección pública de su propia máquina (`facturai-egress.nft.plantilla`). El panel solo se ve en `127.0.0.1:8765` de la máquina.
- **La puerta por aparato** ([`../puerta/`](../puerta/LEEME.md)), con nombre y certificado propios en los puertos 80 y 443.

## Qué hace falta

- Ubuntu 22.04 de 64 bits (amd64), 2 núcleos y 4 GB de memoria. Con un ticket a la vez FACTURAI usa menos de 1 GB.
- Una dirección IP pública fija y un nombre que apunte a ella.
- Hacia internet, solo los puertos 22, 80 y 443.

## Instalación

1. Copia a la máquina las carpetas `maquina/`, `puerta/` y `docker/`:

   ```bash
   git -c core.autocrlf=false archive HEAD maquina puerta docker | ssh usuario@maquina 'mkdir -p facturai-src && tar -x -C facturai-src'
   ```

2. En la máquina, con el nombre público y la IP pública:

   ```bash
   sudo sh facturai-src/maquina/instalar.sh facturas.ejemplo.com 203.0.113.10
   ```

   Instala Docker del repositorio oficial (las versiones ya probadas, con la llave comprobada), el motor y la red privados, y la puerta con Caddy (paquete oficial, con su suma comprobada). No arranca FACTURAI ni toca datos. Se puede repetir.

3. Desde otra computadora, comprueba que sin permiso nada pasa:

   ```bash
   python3 puerta/comprobar.py https://facturas.ejemplo.com
   ```

## Traer FACTURAI

Todas las órdenes del motor llevan su propio socket:

```bash
D='sudo docker -H unix:///run/facturai-engine/docker.sock'
```

1. **La imagen.** Constrúyela ahí (ver [Poner una versión](#poner-una-versión)) o tráela de otro servidor junto con su imagen base:

   ```bash
   ssh origen "$D save facturai:portales-XXXXXXXXXXXX facturai:google-chrome-1aee5e8 | gzip -1" | ssh destino "gunzip | $D load"
   ```

2. **Los datos.** Detén primero el FACTURAI de origen, para que la copia quede entera, y crea el volumen vacío en el destino:

   ```bash
   cd /var/lib/docker/facturai-deploy/config && $D compose create
   ssh origen 'sudo tar -C /ruta/de/los/datos --numeric-owner -cpf - .' | ssh destino 'sudo tar -C /var/lib/docker/facturai-deploy/engine/volumes/facturai_expedientes/_data --numeric-owner -xpf -'
   ```

   Esa carpeta lleva tu perfil fiscal, tus tickets, tus facturas y tus conexiones: pásala de un servidor a otro sin dejarla en archivos intermedios.

3. **El arranque.**

   ```bash
   cd /var/lib/docker/facturai-deploy/config && $D compose up -d --wait
   curl -s http://127.0.0.1:8765/healthz
   ```

   Deja encendido un solo FACTURAI con esos datos: dos a la vez leerían el mismo correo y trabajarían los mismos tickets.

4. **Tus aparatos.** Abre el nombre público en cada aparato y aprueba su número (ver [la puerta](../puerta/LEEME.md#uso)).

### De servidor a servidor

Las órdenes de arriba pasan todo por tu computadora. Si tu conexión sube despacio, entrega la imagen y los datos directo de un servidor al otro, con una llave temporal que solo sirve para eso:

1. En la máquina nueva instala el receptor:

   ```bash
   sudo install -m 0755 -o root -g root facturai-src/maquina/recibir.sh /usr/local/sbin/facturai-recibir
   ```

2. En el servidor de origen crea la llave (`sudo ssh-keygen -t ed25519 -N '' -C mudanza -f /root/mudanza_key`) y agrega su parte pública al `~/.ssh/authorized_keys` de la máquina nueva, en una sola línea que empiece así, con la IP pública del origen:

   ```
   restrict,from="198.51.100.20",command="sudo /usr/local/sbin/facturai-recibir \"$SSH_ORIGINAL_COMMAND\"" ssh-ed25519 AAAA…
   ```

3. Desde el origen, entrega cada cosa con su palabra (`imagen` o `datos`):

   ```bash
   $D save facturai:portales-XXXXXXXXXXXX facturai:google-chrome-1aee5e8 | gzip -1 | sudo ssh -i /root/mudanza_key usuario@maquina imagen
   sudo tar -C /ruta/de/los/datos --numeric-owner -cpf - . | sudo ssh -i /root/mudanza_key usuario@maquina datos
   ```

4. Al terminar, quita esa línea de `authorized_keys`.

Con esa llave no se puede hacer nada más. El receptor tampoco copia datos encima de una carpeta con contenido ni con FACTURAI encendido.

## Poner una versión

```bash
version=$(git rev-parse --short=12 HEAD)
git -c core.autocrlf=false archive HEAD facturador web tests requirements.txt PROMPT_FACTURADOR.md maquina/Dockerfile.version \
  | ssh usuario@maquina "sudo mkdir -p /var/lib/docker/facturai-deploy/releases/$version && sudo tar -x -C /var/lib/docker/facturai-deploy/releases/$version"
```

En la máquina, dentro de esa carpeta: construye con `maquina/Dockerfile.version` y la etiqueta `facturai:portales-$version`, corre las pruebas dentro de la imagen, guarda una copia de `config/compose.yaml`, cambia su línea `image:` y vuelve a levantar con `compose up -d --wait`. Hazlo cuando no haya un trámite en curso. Para regresar, restaura la copia de `compose.yaml` y levanta de nuevo.

## Lo que hay que saber

- **El Docker general de la máquina queda apagado.** FACTURAI usa solo su motor; un `docker ps` sin el socket no muestra nada.
- **Docker y Caddy no se actualizan solos.** Docker queda fijo en la versión probada (`apt-mark hold`). Para cambiar Caddy, pon la versión nueva y su suma en `instalar.sh` y vuelve a correrlo. El resto del sistema sí recibe sus actualizaciones de seguridad.
- **No hay respaldo automático** de la carpeta de datos.
- **Conectar ChatGPT o Gmail** se sigue haciendo desde una computadora con un túnel a `127.0.0.1:8765` de la máquina (`ssh -L 127.0.0.1:8765:127.0.0.1:8765 usuario@maquina`): esas conexiones regresan a `127.0.0.1`.
- El perfil de seguridad del navegador (`chromium-seccomp.json`) es el mismo del `compose.yaml` de la raíz.
