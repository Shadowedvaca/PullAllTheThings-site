"""Exercise the checked-in Forever upload vhosts in an isolated Nginx container."""

import json
import socket
import ssl
import subprocess
import time
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
UPLOAD = "/api/guild-sync/forever-upload"
PUBLIC = "uploads.pullallthethings.com"
PORTAL = "pullallthethings.com"
DEV = "dev.pullallthethings.com"
IMAGE = "nginx:stable-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce"


class Upstream(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if (
            self.path != UPLOAD
            or self.headers.get("X-API-Key") != "synthetic-ingress-key"
        ):
            self.send_error(401)
            return
        reply = json.dumps(
            {
                "method": self.command,
                "host": self.headers["Host"],
                "cookie": self.headers.get("Cookie"),
                "authorization": self.headers.get("Authorization"),
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *_args):
        pass


def unused_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def run_validation():
    with (
        TemporaryDirectory(prefix="patt-upload-ingress-") as directory,
        ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as upstream,
    ):
        scratch = Path(directory)
        certificate = scratch / "fullchain.pem"
        key = scratch / "privkey.pem"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=IP:127.0.0.1,IP:::1",
                "-days",
                "1",
                "-keyout",
                str(key),
                "-out",
                str(certificate),
            ],
            capture_output=True,
            check=True,
        )
        https_port, http_port = unused_port(), unused_port()
        while http_port == https_port:
            http_port = unused_port()
        vhosts = []
        for name in (
            "pullallthething.com.conf",
            "uploads.pullallthethings.com.conf",
            "dev.pullallthethings.com.conf",
        ):
            config = (ROOT / "deploy" / "nginx" / name).read_text()
            vhosts.append(
                config.replace("listen 443 ssl;", f"listen {https_port} ssl;")
                .replace("listen [::]:443 ssl;", f"listen [::]:{https_port} ssl;")
                .replace("listen 80;", f"listen {http_port};")
                .replace("127.0.0.1:8100", f"127.0.0.1:{upstream.server_port}")
            )
        config_path = scratch / "default.conf"
        config_path.write_text("\n".join(vhosts))
        mounts = ["-v", f"{config_path}:/etc/nginx/conf.d/default.conf:ro"]
        credentials = scratch / "dev-htpasswd"
        credentials.write_text("synthetic-user:unused\n")
        mounts.extend(("-v", f"{credentials}:/etc/nginx/htpasswd/dev:ro"))
        for host in (PUBLIC, PORTAL, DEV):
            for item in (certificate, key):
                mounts.extend(
                    ("-v", f"{item}:/etc/letsencrypt/live/{host}/{item.name}:ro")
                )
        name = f"patt-upload-ingress-{uuid4().hex[:12]}"
        worker = Thread(target=upstream.serve_forever, daemon=True)
        worker.start()
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                "--name",
                name,
                "--network",
                "host",
                *mounts,
                IMAGE,
            ],
            check=True,
            capture_output=True,
        )
        context = ssl.create_default_context(cafile=str(certificate))

        def request(
            method, path, *, host=PUBLIC, body=None, headers=None, interface="127.0.0.1"
        ):
            conn = HTTPSConnection(interface, https_port, context=context, timeout=5)
            try:
                conn.request(
                    method, path, body=body, headers={"Host": host, **(headers or {})}
                )
                response = conn.getresponse()
                return response.status, response.read()
            finally:
                conn.close()

        try:
            deadline = time.monotonic() + 15
            while True:
                try:
                    assert request("GET", "/")[0] == 404
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.2)

            assert request("GET", UPLOAD)[0] == 405
            assert request("POST", "/api/health")[0] == 404
            for interface in ("127.0.0.1", "::1"):
                assert (
                    request("POST", UPLOAD, host=PORTAL, interface=interface)[0] == 404
                )
                assert (
                    request(
                        "POST",
                        UPLOAD,
                        host="unrelated.example.test",
                        interface=interface,
                    )[0]
                    == 404
                )
                assert request("GET", UPLOAD, interface=interface)[0] == 405
            assert (
                request("POST", "/api/guild-sync/addon-upload/v2", host=PORTAL)[0]
                == 404
            )
            assert request("POST", UPLOAD + "?unexpected=1")[0] == 400
            assert (
                request(
                    "POST", UPLOAD, headers={"Content-Length": str(8 * 1024 * 1024 + 1)}
                )[0]
                == 413
            )
            assert request("POST", UPLOAD, body=b"{}")[0] == 401
            status, result = request(
                "POST",
                UPLOAD,
                body=b"{}",
                headers={
                    "X-API-Key": "synthetic-ingress-key",
                    "Cookie": "patt_token=synthetic",
                },
            )
            assert status == 200
            assert json.loads(result) == {
                "method": "POST",
                "host": PUBLIC,
                "cookie": None,
                "authorization": None,
            }
            assert 429 in [request("POST", UPLOAD, body=b"{}")[0] for _ in range(9)]
            for protected in ("/", "/admin/players", "/api/health", "/static/"):
                assert request("GET", protected, host=DEV)[0] == 401
            for protected in ("/api/guild-sync/addon-upload/v2", UPLOAD + "/other"):
                assert request("POST", protected, host=DEV, body=b"{}")[0] == 401
            assert request("GET", UPLOAD, host=DEV)[0] == 405
            assert request("POST", UPLOAD + "?extra=1", host=DEV)[0] == 400
            assert (
                request(
                    "POST",
                    UPLOAD,
                    host=DEV,
                    headers={"Content-Length": str(8 * 1024 * 1024 + 1)},
                )[0]
                == 413
            )
            assert request("POST", UPLOAD, host=DEV, body=b"{}")[0] == 401
            key_headers = {"X-API-Key": "synthetic-ingress-key"}
            assert (
                request("POST", UPLOAD, host=DEV, body=b"{}", headers=key_headers)[0]
                == 200
            )
            status, result = request(
                "POST",
                UPLOAD,
                host=DEV,
                body=b"{}",
                headers={
                    **key_headers,
                    "Authorization": "Basic synthetic-unused",
                    "Cookie": "patt_token=synthetic",
                },
            )
            assert status == 200
            assert json.loads(result) == {
                "method": "POST",
                "host": DEV,
                "cookie": None,
                "authorization": None,
            }
            assert 429 in [
                request("POST", UPLOAD, host=DEV, body=b"{}")[0] for _ in range(9)
            ]
            print(
                "Forever Nginx gateways verified: exact paths, Development portal auth, "
                "upload credentials, credential stripping, TLS, body and traffic limits."
            )
        finally:
            subprocess.run(["docker", "stop", name], check=False, capture_output=True)
            upstream.shutdown()
            worker.join(timeout=5)


if __name__ == "__main__":
    run_validation()
