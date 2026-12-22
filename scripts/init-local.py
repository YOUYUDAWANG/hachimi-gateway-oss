"""Create an isolated local demo configuration with fresh credentials."""
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets

root = Path(__file__).resolve().parents[1] / '.hg-local'
os.umask(0o077)
if root.exists():
    raise SystemExit('Existing .hg-local directory left untouched.')
root.mkdir(mode=0o700)
(root / 'auths').mkdir()
management = secrets.token_urlsafe(32)
client = secrets.token_urlsafe(32)
password = secrets.token_urlsafe(24)
salt = secrets.token_bytes(32)
iterations = 600000
digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, iterations)
(root / 'admin-credential.json').write_text(json.dumps({
    'salt': base64.b64encode(salt).decode(),
    'iterations': iterations, 'keyHash': base64.b64encode(digest).decode()
}))
(root / 'management-key').write_text(management)
(root / 'client-key').write_text(client)
(root / 'admin-password').write_text(password)
(root / 'config.yaml').write_text(f"""config-version: 8
server:
  host: "127.0.0.1"
  port: 8317
  discovery:
    enabled: false
management:
  allow-remote: false
  secret-key: "{management}"
  disable-control-panel: true
access:
  api-keys: ["{client}"]
oauth:
  auth-dir: {json.dumps(str(root / 'auths'))}
""")
print('Local credentials created under .hg-local. Keep the entire directory private.')
