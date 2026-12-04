#!/usr/bin/env python3
"""Mock-LLM data-analytics agent. Runs inside an AX sandbox.

Roles form a chain: a -> b -> c. Agent "a" orchestrates N rounds and times them.
Each hop simulates one LLM turn (fixed sleep) and ships a JSON context blob,
which is what a real agent would forward as conversation state.
"""
import argparse
import hashlib
import json
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CFG = {}


def post(url, body, timeout=120):
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send({"role": CFG["role"], "ok": True})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/start":
            t0 = time.monotonic()
            rounds = body.get("rounds", CFG["rounds"])
            blob = "x" * (body.get("payload_kb", CFG["payload_kb"]) * 1024)
            hops = 0
            for r in range(rounds):
                reply = post(CFG["next"], {"round": r, "blob": blob})
                hops += reply.get("hops", 0)
            elapsed = (time.monotonic() - t0) * 1000.0
            self._send({"elapsed_ms": round(elapsed, 1), "rounds": rounds, "hops": hops,
                        "role": CFG["role"]})
            return
        # ordinary message hop: one mock LLM turn
        time.sleep(CFG["llm_ms"] / 1000.0)
        digest = hashlib.sha256(body.get("blob", "").encode()).hexdigest()[:16]
        hops = 1
        if CFG.get("next"):
            reply = post(CFG["next"], body)
            hops += reply.get("hops", 0)
        self._send({"role": CFG["role"], "round": body.get("round"), "digest": digest, "hops": hops})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", required=True)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--next", default="")
    ap.add_argument("--llm-ms", type=int, default=25)
    ap.add_argument("--rounds", type=int, default=60)
    ap.add_argument("--payload-kb", type=int, default=32)
    a = ap.parse_args()
    CFG.update(vars(a))
    srv = ThreadingHTTPServer(("0.0.0.0", a.port), Handler)
    srv.serve_forever()


if __name__ == "__main__":
    main()
