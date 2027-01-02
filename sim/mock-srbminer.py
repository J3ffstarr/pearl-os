#!/usr/bin/env python3
"""Mock SRBMiner-MULTI for headless QEMU testing (no GPU).
Makes a REAL TCP Stratum connection to --pool using the guest's routing/DNS,
and serves SRBMiner's local HTTP JSON API on --api-port (default 21550).
"""
import http.server, json, os, socket, socketserver, sys, threading, time

args = sys.argv[1:]
pools = []
worker = "3DBRICK"
wallet = "simwallet"
api_port = 21550
log_file = "/var/log/pearl/srbminer.log"

i = 0
while i < len(args):
    a = args[i]
    nxt = args[i + 1] if i + 1 < len(args) else ""
    if a == "--pool":
        pools.append(nxt); i += 2
    elif a == "--worker":
        worker = nxt; i += 2
    elif a == "--wallet":
        wallet = nxt; i += 2
    elif a == "--api-port":
        api_port = int(nxt); i += 2
    elif a == "--log-file":
        log_file = nxt; i += 2
    else:
        i += 1

state = {"connected": False, "pool": pools[0] if pools else "", "hashrate": 0.0, "error": "connecting", "uptime": 0}
connected_since = None


def log(msg):
    os.makedirs(os.path.dirname(log_file), exist_ok=True)
    with open(log_file, "a") as f:
        f.write(f"{time.strftime('%F %T')} {msg}\n")


def pool_loop():
    global connected_since
    while True:
        ok = False
        for p in pools or ["pearl-ca1.luckypool.io:3360"]:
            hp = p.split("://")[-1]
            host, _, port_s = hp.partition(":")
            port = int(port_s or "3360")
            try:
                sock = socket.create_connection((host, port), timeout=5)
                sock.settimeout(5)
                sock.sendall((json.dumps({"id": 1, "method": "mining.subscribe", "params": ["mock-srb/4.0.1"]}) + "\n").encode())
                r1 = sock.recv(1024)
                sock.sendall((json.dumps({"id": 2, "method": "mining.authorize", "params": [f"{wallet}.{worker}", "x"]}) + "\n").encode())
                r2 = sock.recv(1024)
                sock.close()
                if b'"result": true' in r2 or b'"result":true' in r2:
                    if not state["connected"]:
                        connected_since = time.time()
                        log(f"Pool connected: {p} worker={worker}")
                    state.update({"connected": True, "pool": p, "hashrate": 125000000.0, "error": "", "uptime": int(time.time() - connected_since)})
                    ok = True
                    break
            except Exception as e:
                log(f"Pool connect failed ({p}): {e}")
        if not ok:
            state.update({"connected": False, "hashrate": 0.0, "error": "pool unreachable", "uptime": 0})
            connected_since = None
        time.sleep(3)


class ApiHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        payload = {
            "algorithms": [{
                "name": "pearlhash",
                "hashrate": {"now": state["hashrate"], "1min": state["hashrate"], "gpu": {"gpu0": state["hashrate"]}},
                "shares": {"accepted": 10 if state["connected"] else 0, "rejected": 0},
                "pool": {"pool": state["pool"], "connected": state["connected"], "status": "connected" if state["connected"] else "disconnected", "uptime": state["uptime"]},
            }]
        }
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Srv(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


threading.Thread(target=pool_loop, daemon=True).start()
Srv(("127.0.0.1", api_port), ApiHandler).serve_forever()
