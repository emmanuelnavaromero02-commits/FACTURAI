#!/usr/bin/python3
import json
import os
import select
import socket
import subprocess
import sys
from pathlib import Path


ENGINE = "facturai-engine.service"
SLIRP = os.environ.get("FACTURAI_SLIRP") or "/usr/bin/slirp4netns"
API_SOCKET = Path("/run/facturai-network/control.sock")
FIREWALL = Path(__file__).with_name("facturai-egress.nft")


def apply_egress_policy(namespace):
    # Pin the namespace before checking it, including if the engine exits mid-update.
    fd = os.open(namespace, os.O_RDONLY)
    try:
        if os.path.samestat(os.fstat(fd), os.stat("/proc/1/ns/net")):
            raise RuntimeError("Refusing to change the host network namespace")
        subprocess.run(
            ["/usr/bin/nsenter", f"--net=/proc/self/fd/{fd}", "--",
             "/usr/sbin/nft", "-f", str(FIREWALL)],
            check=True, pass_fds=(fd,),
        )
    finally:
        os.close(fd)


def engine_network_namespace():
    pid = subprocess.check_output(
        ["systemctl", "show", ENGINE, "--property=MainPID", "--value"], text=True
    ).strip()
    if not pid.isdecimal() or int(pid) <= 1:
        raise RuntimeError(f"{ENGINE} has no active MainPID")
    namespace = Path(f"/proc/{pid}/ns/net")
    if namespace.samefile("/proc/self/ns/net"):
        raise RuntimeError(f"{ENGINE} is using the host network namespace")
    return namespace


def forward_loopback_port():
    request = {
        "execute": "add_hostfwd",
        "arguments": {
            "proto": "tcp",
            "host_addr": "127.0.0.1",
            "host_port": 8765,
            "guest_addr": "10.0.2.100",
            "guest_port": 8765,
        },
    }
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as control:
        control.settimeout(8)
        control.connect(str(API_SOCKET))
        control.sendall(json.dumps(request).encode("ascii"))
        control.shutdown(socket.SHUT_WR)
        with control.makefile("rb") as response:
            result = json.load(response)
    if "id" not in result.get("return", {}):
        raise RuntimeError(f"slirp4netns rejected the loopback port forward: {result}")


def notify_ready():
    address = os.environ["NOTIFY_SOCKET"]
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify:
        notify.sendto(b"READY=1\nSTATUS=Forwarding 127.0.0.1:8765 into FACTURAI", address)


def main():
    namespace = engine_network_namespace()
    apply_egress_policy(namespace)
    API_SOCKET.unlink(missing_ok=True)
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb", buffering=0) as ready:
        try:
            process = subprocess.Popen(
                [
                    SLIRP, "--configure", "--disable-host-loopback", "--netns-type=path",
                    f"--ready-fd={write_fd}", f"--api-socket={API_SOCKET}", str(namespace), "tap0",
                ],
                pass_fds=(write_fd,),
            )
        finally:
            os.close(write_fd)
        try:
            readable, _, _ = select.select([ready], [], [], 30)
            if not readable or ready.read(1) != b"1":
                raise RuntimeError("slirp4netns did not initialize the private network")
            forward_loopback_port()
            notify_ready()
            status = process.wait()
            raise RuntimeError(f"slirp4netns exited unexpectedly with status {status}")
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


if __name__ == "__main__":
    if sys.argv[1:] == ["--apply-running"]:
        apply_egress_policy(engine_network_namespace())
    elif sys.argv[1:] == ["--apply-current"]:
        apply_egress_policy("/proc/self/ns/net")
    elif not sys.argv[1:]:
        main()
    else:
        raise SystemExit("Expected --apply-running, --apply-current, or no arguments")
