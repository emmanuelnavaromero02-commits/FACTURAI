#!/bin/sh
# Recibe por ssh, de servidor a servidor, la imagen o los datos de FACTURAI durante una mudanza.
# Se instala en la máquina nueva y se pone como única orden de una llave temporal (ver LEEME.md):
# quien entra con esa llave solo puede entregar una de estas dos cosas, y nada más.
#   imagen: lo que sale de «docker save | gzip»
#   datos:  lo que sale de «tar -cpf - .» en la carpeta de datos, con el FACTURAI de origen detenido
set -eu

D='docker -H unix:///run/facturai-engine/docker.sock'
datos=/var/lib/docker/facturai-deploy/engine/volumes/facturai_expedientes/_data

case "${1:-}" in
    imagen)
        gunzip | $D load
        ;;
    datos)
        [ -d "$datos" ] || { echo 'Falta crear el volumen: compose create.' >&2; exit 1; }
        [ -z "$(ls -A "$datos")" ] || { echo 'La carpeta de datos no está vacía: no se copia encima.' >&2; exit 1; }
        [ -z "$($D ps -q)" ] || { echo 'FACTURAI está encendido aquí: no se copia encima.' >&2; exit 1; }
        tar -C "$datos" --numeric-owner -xpf -
        ;;
    *)
        echo 'Orden no admitida.' >&2
        exit 1
        ;;
esac
