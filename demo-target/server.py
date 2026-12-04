from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs
import html
import threading
import time

mode = "healthy"
lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            with lock:
                current = mode
            if current == "delay":
                time.sleep(10)
            self.send_response(500 if current == "failure" else 200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(f"demo target: {current}\n".encode())
            return
        if self.path == "/":
            with lock:
                current = mode
            body = f"""<!doctype html><html><head><title>Demo target</title></head>
            <body style='font:16px system-ui;max-width:42rem;margin:3rem auto'>
            <h1>API Reliability Monitor demo target</h1><p>Current mode: <strong>{html.escape(current)}</strong></p>
            <p>Local development only. Health endpoint: <code>/health</code></p>
            <form method='post' action='/mode'>
            <button name='mode' value='healthy'>Healthy 200</button>
            <button name='mode' value='failure'>Failure 500</button>
            <button name='mode' value='delay'>Delay 10 seconds</button></form></body></html>"""
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())
            return
        self.send_error(404)

    def do_POST(self):
        global mode
        if self.path != "/mode":
            self.send_error(404)
            return
        length = min(int(self.headers.get("Content-Length", "0")), 100)
        requested = parse_qs(self.rfile.read(length).decode()).get("mode", [""])[0]
        if requested not in {"healthy", "failure", "delay"}:
            self.send_error(400)
            return
        with lock:
            mode = requested
        self.send_response(303)
        self.send_header("Location", "/")
        self.end_headers()


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
