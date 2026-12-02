"""Validate the deployment proxy and smoke-test its rules on loopback only."""
import http.client
import json
import os
import socket
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep


class Upstream(BaseHTTPRequestHandler):
    completed_uploads = 0

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        if self.headers.get("Transfer-Encoding") == "chunked":
            while True:
                size_line = self.rfile.readline().strip()
                if not size_line:
                    return
                size = int(size_line, 16)
                if not size:
                    break
                if len(self.rfile.read(size + 2)) != size + 2:
                    return
        else:
            length = int(self.headers.get("Content-Length", 0))
            if len(self.rfile.read(length)) != length:
                return
        type(self).completed_uploads += 1
        response = json.dumps({"client": self.headers.get("X-Forwarded-For")}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


def request(port, method, path, body=None, headers=None, **options):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body, headers or {}, **options)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def main(binary):
    root = Path(__file__).resolve().parents[1]
    config = (root / "deploy/Caddyfile").read_text()
    with TemporaryDirectory(prefix="citewise-proxy-") as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as upstream:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        location = Path(tmp) / "Caddyfile"
        location.write_text("{\n\tadmin off\n}\n" + config.replace("127.0.0.1:8000", f"127.0.0.1:{upstream.server_port}"))
        settings = {**os.environ, "CITEWISE_DOMAIN": f"http://127.0.0.1:{port}",
                    "CITEWISE_UPLOAD_REQUEST_MAX": "4096", "XDG_CONFIG_HOME": tmp, "XDG_DATA_HOME": tmp}
        subprocess.run([binary, "validate", "--config", str(location), "--adapter", "caddyfile"], env=settings, check=True)
        Thread(target=upstream.serve_forever, daemon=True).start()
        with (Path(tmp) / "proxy.log").open("w+") as proxy_log:
            service = subprocess.Popen([binary, "run", "--config", str(location), "--adapter", "caddyfile"],
                                       env=settings, stdout=proxy_log, stderr=proxy_log)
            try:
                deadline = monotonic() + 5
                while True:
                    try:
                        if request(port, "GET", "/health")[0] == 200:
                            break
                    except OSError:
                        pass
                    if monotonic() >= deadline or service.poll() is not None:
                        raise RuntimeError("Local proxy did not start")
                    sleep(.1)
                status, body = request(port, "POST", "/api/v1/papers", b"acceptable fixture",
                                       {"X-Forwarded-For": "198.51.100.18"})
                assert status == 200 and json.loads(body)["client"] == "127.0.0.1", (status, body)
                assert Upstream.completed_uploads == 1
                for path in ("/api/v1/papers", "/api/v1/papers/"):
                    status, body = request(port, "POST", path, b"x" * 4097)
                    assert status == 413 and "size limit" in json.loads(body)["detail"], (status, body)
                assert Upstream.completed_uploads == 1, "An oversized request reached the upstream as a complete body"
                status, _ = request(port, "POST", "/api/v1/papers", iter([b"x" * 3000, b"y" * 1200]),
                                    encode_chunked=True)
                assert status == 413, status
                assert Upstream.completed_uploads == 1
                print("PASS loopback health, forwarded address replacement, and fixed-size/chunked HTTP 413")
            finally:
                service.terminate()
                service.wait(timeout=10)
                upstream.shutdown()
                proxy_log.seek(0)
                if sys.exc_info()[0]:
                    print(proxy_log.read())


if __name__ == "__main__":
    main(sys.argv[1])
