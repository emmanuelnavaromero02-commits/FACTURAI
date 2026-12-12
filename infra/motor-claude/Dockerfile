# Motor Claude Code de FACTURAI. Misma receta que el piloto de OMEGA (infra/claude-code): binario
# oficial de Claude Code con versión fija y ttyd con su suma comprobada, en una imagen sin root.
FROM debian:bookworm-slim@sha256:734a72b3d6142a71993b4bc580ca01d8ca687f77a2c422d96a961d3376b179bc AS tools

# La misma versión que usa la caja del piloto de OMEGA: acepta --effort, --json-schema, --restricted,
# --permission-mode dontAsk, --session-id y --resume, que usa servicio.py.
ARG CLAUDE_CODE_VERSION=2.1.345
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 claude \
    && curl -fsSLo /tmp/install-claude.sh https://claude.ai/install.sh \
    && runuser -u claude -- bash /tmp/install-claude.sh "$CLAUDE_CODE_VERSION" \
    && install -m 755 "$(readlink -f /home/claude/.local/bin/claude)" /usr/local/bin/claude \
    && test "$(claude --version | cut -d ' ' -f 1)" = "$CLAUDE_CODE_VERSION" \
    && curl -fsSLo /tmp/ttyd https://github.com/tsl0922/ttyd/releases/download/1.7.7/ttyd.x86_64 \
    && echo '8a217c968aba172e0dbf3f34447218dc015bc4d5e59bf51db2f2cd12b7be4f55  /tmp/ttyd' | sha256sum -c - \
    && install -m 755 /tmp/ttyd /usr/local/bin/ttyd

FROM debian:bookworm-slim@sha256:734a72b3d6142a71993b4bc580ca01d8ca687f77a2c422d96a961d3376b179bc

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 claude \
    && install -d -m 700 -o claude -g claude /home/claude/tramites \
    && chmod 700 /home/claude
COPY --from=tools /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=tools /usr/local/bin/claude /usr/local/bin/ttyd /usr/local/bin/
COPY --chmod=755 arrancar.sh /usr/local/bin/arrancar-motor
COPY --chmod=755 sesion.sh /usr/local/bin/sesion-motor
COPY --chmod=644 servicio.py /usr/local/lib/motor-claude/servicio.py
USER 10001:10001
ENV HOME=/home/claude DISABLE_AUTOUPDATER=1 LANG=C.UTF-8
WORKDIR /home/claude/tramites

ENTRYPOINT ["/usr/local/bin/arrancar-motor"]
CMD ["/usr/local/bin/sesion-motor"]
