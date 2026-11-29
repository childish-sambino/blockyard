"""`blockyard lan`: share UDP 7551 (Bedrock LAN discovery and connection setup) between worlds.

Consoles find LAN games by broadcasting to port 7551, and only one program on this
Mac can listen there. This relay copies every packet a console sends to each
world's server and passes each server's replies back from 7551. Servers ignore
packets addressed to another server's network ID, so each world answers for itself.

It runs in its own container (`blockyard lan --install`) on the worlds' Docker network:
OrbStack already has macOS's Local Network permission, while a background Python
process never gets asked for it and hears nothing. Run by hand (`blockyard lan`), it
reaches the worlds through their localhost discovery ports instead.

The container runs a copy of the package kept in the data dir, so upgrading or moving Blockyard's code never
pulls it out from under the container. `blockyard lan --install` refreshes the copy.
"""

import os
import selectors
import shutil
import socket
import subprocess
import time

from . import config as C
from . import server as S
from .paths import CODE, DATA

PORT = 7551
IDLE = 600  # seconds before a console's routes are dropped
REFRESH = 30  # seconds between rereading which worlds exist
CONTAINER = "mc-lan"
IMAGE = "python:3.13-alpine"


def upstreams():
    if os.environ.get("MCWORLD_LAN") == "docker":
        out = []
        for name in C.worlds():
            try:
                out.append((socket.gethostbyname(S.container(name)), PORT))
            except OSError:
                continue  # that world isn't running
        return out
    ports = []
    for name in C.worlds():
        try:
            ports.append(S.discovery_port(C.load_world(name).port))
        except (ValueError, FileNotFoundError):
            continue
    return [("127.0.0.1", p) for p in sorted(set(ports))]


class Relay:
    def __init__(self, listen):
        self.listen = listen
        self.sel = selectors.DefaultSelector()
        self.sel.register(listen, selectors.EVENT_READ, None)
        self.routes = {}  # (console address, upstream) -> socket
        self.used = {}  # socket -> last use

    def from_console(self, data, console, targets):
        for up in targets:
            out = self.routes.get((console, up))
            if out is None:
                out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                out.connect(up)
                self.routes[(console, up)] = out
                self.sel.register(out, selectors.EVENT_READ, console)
                print(f"console {console[0]} -> world at {up[0]}:{up[1]}", flush=True)
            try:
                out.send(data)
            except OSError:
                pass  # that world isn't running
            self.used[out] = time.time()

    def drop_idle(self, now):
        for route, out in list(self.routes.items()):
            if now - self.used.get(out, now) > IDLE:
                self.sel.unregister(out)
                out.close()
                del self.routes[route]
                self.used.pop(out, None)

    def step(self, targets, timeout=REFRESH):
        """Handle whatever packets arrive within `timeout` seconds."""
        for key, _ in self.sel.select(timeout=timeout):
            try:
                data, addr = key.fileobj.recvfrom(65535)
            except OSError:
                continue  # a stopped world's port refused the last packet
            if key.data is None:
                self.from_console(data, addr, targets)
            else:
                self.listen.sendto(data, key.data)
                self.used[key.fileobj] = time.time()

    def run(self):
        targets, refreshed = upstreams(), time.time()
        print(f"relaying UDP {PORT} to {[f'{h}:{p}' for h, p in targets]}", flush=True)
        while True:
            self.step(targets)
            now = time.time()
            if now - refreshed >= REFRESH:
                targets, refreshed = upstreams(), now
            self.drop_idle(now)


def serve():
    listen = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    listen.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listen.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    listen.bind(("0.0.0.0", PORT))
    Relay(listen).run()


def install():
    """Run the relay in a container that restarts with Docker."""
    S.ensure_network()
    subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)
    code = DATA / "server" / "lan"
    shutil.rmtree(code, ignore_errors=True)
    shutil.copytree(CODE / "mcworld", code / "mcworld", ignore=shutil.ignore_patterns("__pycache__"))
    subprocess.run(
        [
            "docker", "run", "-d", "--name", CONTAINER, "--network", S.NETWORK, "--restart", "unless-stopped",
            "-p", f"{PORT}:{PORT}/udp", "-v", f"{DATA}:/data:ro", "-w", "/data/server/lan",
            "-e", "BLOCKYARD_HOME=/data", "-e", "MCWORLD_LAN=docker",
            IMAGE, "python", "-u", "-m", "mcworld.lan",
        ],
        check=True,
        capture_output=True,
    )


def uninstall():
    subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)


def installed():
    out = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", CONTAINER], capture_output=True, text=True)
    return out.stdout.strip() == "true"


if __name__ == "__main__":
    serve()
