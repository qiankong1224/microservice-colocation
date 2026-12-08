"""In-cluster message relay for AX sandboxes.

Sandboxes have no inbound ports, so agents cannot address each other directly.
They open long-lived polls to this service instead; the relay pushes down those
same connections.  Measured traffic therefore is agent -> relay -> agent.
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

msgs = {}
lock = threading.Condition()
stats = {"sent": 0, "delivered": 0, "polls": 0, "timeouts": 0, "started": time.time()}


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code, body, ctype="text/plain"):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != '/send':
            self._send(404, 'no'); return
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 1 <= size <= 262144:
                self._send(413, 'invalid message length'); return
            data = json.loads(self.rfile.read(size))
            to, msg = data['to'], data['msg']
            if not isinstance(to, str) or not to or not isinstance(msg, str):
                raise ValueError('Invalid message')
        except (ValueError, KeyError, TypeError):
            self._send(400, 'invalid message'); return
        with lock:
            msgs.setdefault(to, []).append(msg)
            stats['sent'] += 1
            lock.notify_all()
        self._send(200, 'ok')

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/send":
            to = q["to"][0]
            m = q.get("msg", [""])[0]
            with lock:
                msgs.setdefault(to, []).append(m)
                stats["sent"] += 1
                lock.notify_all()
            self._send(200, "ok")
        elif u.path == "/poll":
            name = q["name"][0]
            wait = float(q.get("wait", ["30"])[0])
            deadline = time.time() + wait
            with lock:
                stats["polls"] += 1
                while True:
                    if msgs.get(name):
                        m = msgs[name].pop(0)
                        stats["delivered"] += 1
                        self._send(200, "RECV " + m)
                        return
                    left = deadline - time.time()
                    if left <= 0:
                        stats["timeouts"] += 1
                        self._send(200, "TIMEOUT")
                        return
                    lock.wait(min(left, 1.0))
        elif u.path == "/stats":
            with lock:
                d = dict(stats)
                d["now"] = time.time()
                d["pending"] = {k: len(v) for k, v in msgs.items() if v}
            self._send(200, json.dumps(d), "application/json")
        elif u.path == "/reset":
            with lock:
                msgs.clear()
                for k in ("sent", "delivered", "polls", "timeouts"):
                    stats[k] = 0
            self._send(200, "reset")
        else:
            self._send(404, "no")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), H).serve_forever()
