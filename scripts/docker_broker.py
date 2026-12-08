#!/usr/bin/env python3
"""Allowlisted Docker lifecycle broker for PlexMind sidecars."""
import http.client
import json
import os
import re
import secrets
import socket
import struct
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SOCKET = os.getenv("DOCKER_SOCKET", "/var/run/docker.sock")
TOKEN = os.getenv("PLEXMIND_BROKER_TOKEN", "")
# Default: the Whisper and llama.cpp containers PlexMind is configured to use.
_DEFAULT_ALLOWED = ",".join((
    os.getenv("WHISPER_CONTAINER_NAME", "") or "whisper-asr-webservice",
    os.getenv("LLAMA_CPP_CONTAINER_NAME", "") or "llama-cpp",
))
ALLOWED = {x.strip() for x in (os.getenv("PLEXMIND_ALLOWED_CONTAINERS", "") or _DEFAULT_ALLOWED).split(",") if x.strip()}
# Containers where only the fixed nvidia-smi GPU probe may run (e.g. an
# always-on Plex container), so GPU telemetry works while sidecars are stopped.
GPU_PROBE_ONLY = {x.strip() for x in os.getenv("PLEXMIND_GPU_PROBE_CONTAINERS", "").split(",") if x.strip()}
if not TOKEN:
    raise RuntimeError("PLEXMIND_BROKER_TOKEN is required")


def route(method, path):
    """Map a request to ("gpu", container), ("docker", docker_path) or ("error", status)."""
    parsed = urlparse(path)
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) not in (2, 3) or parts[0] != "containers":
        return "error", 404
    name = parts[1]
    if method == "GET" and len(parts) == 3 and parts[2] == "gpu" and (name in ALLOWED or name in GPU_PROBE_ONLY):
        return "gpu", name
    if name not in ALLOWED:
        return "error", 404
    if method == "GET" and len(parts) == 3 and parts[2] == "json":
        return "docker", f"/containers/{name}/json"
    if method == "POST" and len(parts) == 3 and parts[2] == "start":
        return "docker", f"/containers/{name}/start"
    if method == "POST" and len(parts) == 3 and parts[2] == "stop":
        # t: seconds Docker waits after SIGTERM before it kills the container.
        wait = parse_qs(parsed.query).get("t", [""])[0]
        if not wait:
            return "docker", f"/containers/{name}/stop"
        if not re.fullmatch(r"[0-9]{1,3}", wait):
            return "error", 400
        return "docker", f"/containers/{name}/stop?t={int(wait)}"
    return "error", 405


def docker_timeout(docker_path):
    """Socket timeout for a Docker call: a stop blocks for up to its grace
    period (Docker's default is 10 s) before Docker answers."""
    parsed = urlparse(docker_path)
    if not parsed.path.endswith("/stop"):
        return 10
    return int(parse_qs(parsed.query).get("t", ["10"])[0]) + 15


class UnixConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(SOCKET)


def docker_call(method, path, body=None):
    """(status, parsed JSON or None) for one Docker API request."""
    conn = UnixConnection("localhost", timeout=10)
    try:
        headers = {"Content-Type": "application/json"} if body is not None else {}
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        try:
            return response.status, json.loads(raw) if raw else None
        except ValueError:
            return response.status, None
    finally:
        conn.close()


# Networks every container has, which name lookups do not work on.
_SHARED_NETWORKS = {"bridge", "host", "none"}


def _networks(info):
    return set(((info or {}).get("NetworkSettings") or {}).get("Networks") or {})


def own_networks(call):
    """The user-defined networks PlexMind's own container is on: where
    http://whisper-asr-webservice:9000 style addresses resolve."""
    for ref in (socket.gethostname(), os.getenv("PLEXMIND_CONTAINER_NAME", "plexmind")):
        status, info = call("GET", f"/containers/{ref}/json")
        if status == 200:
            return _networks(info) - _SHARED_NETWORKS
    return set()


def join_networks(name, call=docker_call):
    """Put sidecar NAME back on PlexMind's networks before starting it.

    An Unraid template update recreates a container with only the template's
    network, which silently cut PlexMind off from Whisper for days. Returns
    the networks joined. Never raises: a failure here must not block the start."""
    try:
        status, info = call("GET", f"/containers/{name}/json")
        if status != 200:
            return []
        mode = ((info or {}).get("HostConfig") or {}).get("NetworkMode") or ""
        if mode == "host" or mode.startswith("container:"):
            return []
        own = own_networks(call)
        if not own:
            print(f"[broker] could not find PlexMind's own networks (set PLEXMIND_CONTAINER_NAME if the "
                  f"container is not called plexmind); {name}'s network is not checked", flush=True)
            return []
        joined = []
        for network in sorted(own - _networks(info)):
            status, _ = call("POST", f"/networks/{network}/connect", {"Container": name})
            if status == 200:
                joined.append(network)
                print(f"[broker] connected {name} to network {network}", flush=True)
            else:
                print(f"[broker] could not connect {name} to network {network} (HTTP {status}); "
                      f"PlexMind may not reach it by name", flush=True)
        return joined
    except (OSError, ValueError) as exc:
        print(f"[broker] could not check networks of {name}: {exc}", flush=True)
        return []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def reply(self, code, body=b""):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        supplied = self.headers.get("X-Broker-Token", "")
        # Bytes: compare_digest raises TypeError on non-ASCII str.
        return bool(TOKEN and supplied and secrets.compare_digest(TOKEN.encode(), supplied.encode()))

    def proxy(self, method):
        if not self.authorized():
            return self.reply(403, b'{"detail":"forbidden"}')
        kind, target = route(method, self.path)
        if kind == "gpu":
            return self.gpu(target)
        if kind == "error":
            body = {404: b'{"detail":"not allowed"}', 400: b'{"detail":"invalid stop timeout"}'}.get(
                target, b'{"detail":"method not allowed"}')
            return self.reply(target, body)
        docker_path = target
        if method == "POST" and docker_path.endswith("/start"):
            join_networks(docker_path.split("/")[2], docker_call)
        conn = UnixConnection("localhost", timeout=docker_timeout(docker_path))
        try:
            conn.request(method, docker_path)
            response = conn.getresponse()
            body = response.read()
            self.reply(response.status, body)
        except OSError as exc:
            self.reply(502, json.dumps({"detail": str(exc)}).encode())
        finally:
            conn.close()

    def docker_request(self, method, path, body=None):
        conn = UnixConnection("localhost", timeout=10)
        try:
            headers = {"Content-Type": "application/json"} if body is not None else {}
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    @staticmethod
    def docker_stream(raw):
        chunks = []
        pos = 0
        while pos + 8 <= len(raw):
            size = struct.unpack(">I", raw[pos + 4:pos + 8])[0]
            end = pos + 8 + size
            if raw[pos] not in (1, 2) or raw[pos + 1:pos + 4] != b"\0\0\0" or end > len(raw):
                break
            chunks.append(raw[pos + 8:end])
            pos = end
        return b"".join(chunks) if chunks else raw

    def gpu(self, container):
        command = ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.total,memory.free,temperature.gpu", "--format=csv,noheader,nounits"]
        try:
            code, created = self.docker_request(
                "POST", f"/containers/{container}/exec",
                json.dumps({"AttachStdout": True, "AttachStderr": True, "Cmd": command}),
            )
            exec_id = (json.loads(created or b"{}") or {}).get("Id")
            if code != 201 or not exec_id:
                return self.reply(502, b'{"detail":"GPU probe exec creation failed"}')
            code, raw = self.docker_request(
                "POST", f"/exec/{exec_id}/start", '{"Detach":false,"Tty":false}'
            )
            output = self.docker_stream(raw).decode("utf-8", errors="replace")
            devices = []
            for line in output.splitlines():
                try:
                    name, utilization, memory_total, memory_free, temperature = [part.strip() for part in line.split(",", 4)]
                    devices.append({"name": name, "utilization_pct": float(utilization),
                                    "memory_total_mb": float(memory_total), "memory_free_mb": float(memory_free),
                                    # "[N/A]" on some GPUs; the rest of the probe is still good.
                                    "temperature_c": float(temperature) if temperature.replace(".", "", 1).isdigit() else None})
                except (ValueError, TypeError):
                    pass
            if code != 200 or not devices:
                return self.reply(502, b'{"detail":"GPU probe returned no utilization"}')
            body = json.dumps({
                "vendor": "nvidia",
                "name": devices[0]["name"],
                "utilization_pct": int(sum(item["utilization_pct"] for item in devices) / len(devices)),
                "memory_total_mb": int(sum(item["memory_total_mb"] for item in devices)),
                "memory_free_mb": int(sum(item["memory_free_mb"] for item in devices)),
                "temperature_c": max((item["temperature_c"] for item in devices if item["temperature_c"] is not None), default=None),
            }).encode()
            return self.reply(200, body)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            return self.reply(502, json.dumps({"detail": str(exc)}).encode())

    def health(self):
        conn = UnixConnection("localhost", timeout=3)
        try:
            conn.request("GET", "/_ping")
            response = conn.getresponse()
            response.read()
            code = 200 if response.status == 200 else 503
            return self.reply(code, b'{"status":"ok"}' if code == 200 else b'{"status":"degraded"}')
        except OSError as exc:
            return self.reply(503, json.dumps({"status": "degraded", "detail": str(exc)}).encode())
        finally:
            conn.close()

    def do_GET(self):
        if urlparse(self.path).path == "/health":
            return self.health()
        self.proxy("GET")
    def do_POST(self): self.proxy("POST")


if __name__ == "__main__":
    # Loopback only: the API, worker and scripts controller share its container.
    ThreadingHTTPServer(("127.0.0.1", 9020), Handler).serve_forever()
