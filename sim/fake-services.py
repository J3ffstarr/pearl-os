#!/usr/bin/env python3
"""Fake Stratum Pool + Fake Pearl Rigs Dashboard running inside ap_good netns."""
import http.server, json, os, socketserver, threading, time

POOL_LOG = "/run/sim-pool.json"
DASH_LOG = "/run/sim-dashboard.json"
state_lock = threading.Lock()
pool_state = {"connections": [], "authorized_workers": []}
dash_state = {"ingests": [], "commands_polls": 0}


def save(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=2)
    os.replace(tmp, path)


class StratumHandler(socketserver.StreamRequestHandler):
    def handle(self):
        peer = f"{self.client_address[0]}:{self.client_address[1]}"
        with state_lock:
            pool_state["connections"].append({"peer": peer, "at": int(time.time())})
            save(POOL_LOG, pool_state)
        for _ in range(20):
            line = self.rfile.readline(4096)
            if not line:
                break
            try:
                req = json.loads(line.decode("utf-8", "replace"))
            except Exception:
                continue
            mid = req.get("id", 1)
            method = req.get("method", "")
            params = req.get("params") or []
            if method == "mining.subscribe":
                resp = {"id": mid, "result": [["mining.notify", "sim1"], "00000001", 4], "error": None}
            elif method == "mining.authorize":
                worker = str(params[0]) if params else "unknown"
                with state_lock:
                    if worker not in pool_state["authorized_workers"]:
                        pool_state["authorized_workers"].append(worker)
                    save(POOL_LOG, pool_state)
                resp = {"id": mid, "result": True, "error": None}
            else:
                resp = {"id": mid, "result": True, "error": None}
            self.wfile.write((json.dumps(resp) + "\n").encode())
            self.wfile.flush()


class ThreadedTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


class DashHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/dashboard.json"):
            self._send(200, {"url": "http://dashboard.pearl.test:8190", "app": "http://dashboard.pearl.test:8190"})
        elif self.path.startswith("/api/commands"):
            with state_lock:
                dash_state["commands_polls"] += 1
                save(DASH_LOG, dash_state)
            self._send(200, {"commands": []})
        elif self.path.startswith("/health") or self.path == "/":
            self._send(200, {"ok": True})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        ln = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(ln) if ln else b"{}"
        try:
            body = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            body = {}
        if self.path.startswith("/api/ingest"):
            auth = self.headers.get("Authorization", "")
            if auth != "Bearer sim-test-token-12345":
                self._send(401, {"error": "bad token"})
                return
            stats = body.get("stats") or {}
            with state_lock:
                dash_state["ingests"].append({
                    "at": int(time.time()),
                    "lan_ip": stats.get("lan_ip"),
                    "hostname": stats.get("hostname"),
                    "events_count": len(stats.get("events") or []),
                })
                save(DASH_LOG, dash_state)
            self._send(200, {"ok": True})
        else:
            self._send(200, {"ok": True})


class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    save(POOL_LOG, pool_state)
    save(DASH_LOG, dash_state)
    pool_srv = ThreadedTCPServer(("0.0.0.0", 3360), StratumHandler)
    dash_srv = ThreadedHTTPServer(("0.0.0.0", 8190), DashHandler)
    http80_srv = ThreadedHTTPServer(("0.0.0.0", 80), DashHandler)
    for s in (pool_srv, dash_srv, http80_srv):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    while True:
        time.sleep(60)


if __name__ == "__main__":
    main()
