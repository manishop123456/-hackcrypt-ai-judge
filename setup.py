import json
import os
import secrets
from pathlib import Path

from passwords import password_hash

p = Path(".env")
if p.exists():
    raise SystemExit(".env already exists; refusing to replace it.")
accounts = {x: secrets.token_urlsafe(18) for x in ["admin", "e2", "e3", "e4"]}
base = Path(".env.example").read_text()
p.write_text(
    base
    + "\nSESSION_SECRET="
    + secrets.token_hex(32)
    + "\nACCOUNTS_JSON="
    + "'"
    + json.dumps({u: password_hash(p) for u, p in accounts.items()})
    + "'\n"
)
try:
    os.chmod(p, 0o600)
except OSError:
    pass
print("Keep these passwords private. Four accounts; admin is also reviewer 1.")
for k, v in accounts.items():
    print(k, v)
