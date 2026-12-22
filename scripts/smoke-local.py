#!/usr/bin/env python3
"""Start an isolated, empty-account instance and verify API authentication."""
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(prefix="hachimi-smoke-") as directory:
    temp = Path(directory)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    key = secrets.token_urlsafe(32)
    config = temp / "config.yaml"
    config.write_text(f"""config-version: 8
server:
  host: "127.0.0.1"
  port: {port}
  discovery:
    enabled: false
management:
  allow-remote: false
  secret-key: ""
  disable-control-panel: true
access:
  api-keys: ["{key}"]
oauth:
  auth-dir: "{temp / 'auths'}"
""")
    config.chmod(0o600)
    env = dict(os.environ, HOME=str(temp), XDG_CONFIG_HOME=str(temp / "config"),
               XDG_DATA_HOME=str(temp / "data"))
    # Do not inherit optional production storage or Home settings.
    for name in list(env):
        if name.startswith(("PGSTORE_", "GITSTORE_", "OBJECTSTORE_", "HOME_JWT")):
            env.pop(name)
    with (temp / "server.log").open("w+") as log:
        process = subprocess.Popen(
            [str(root / "bin/hachimi-gateway"), "-local-model", "-config", str(config)],
            cwd=temp, env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def request(path, authenticated=False):
            headers = {"Authorization": "Bearer " + key} if authenticated else {}
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers)
            try:
                with opener.open(req, timeout=2) as response:
                    return response.status, response.read()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read()
        try:
            for _ in range(60):
                if process.poll() is not None:
                    raise RuntimeError("isolated server exited before readiness")
                try:
                    if request("/")[0] == 200:
                        break
                except (OSError, urllib.error.URLError):
                    pass
                time.sleep(0.25)
            else:
                raise RuntimeError("readiness deadline exceeded")
            unauth, _ = request("/v1/models")
            auth, body = request("/v1/models", True)
            models = json.loads(body).get("data")
            assert unauth == 401, unauth
            assert auth == 200 and models == [], (auth, models)
            assert request("/v8/management/config", True)[0] == 404
            print(json.dumps({"root_http": 200, "unauthenticated_models_http": unauth,
                              "authenticated_models_http": auth, "model_count": len(models),
                              "management_disabled": True, "real_credentials_used": False}))
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
