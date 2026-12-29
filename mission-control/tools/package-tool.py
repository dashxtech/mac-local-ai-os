#!/usr/bin/env python3
"""Build, check and sign Local AI OS marketplace packages (*.laios.json).

  package-tool.py build  src/my-package.json  out/            # wrap + checksum
  package-tool.py keygen my-key-id                            # new ed25519 key pair
  package-tool.py sign   out/my-package-1.0.0.laios.json my-key-id SECRET_B64
  package-tool.py check  out/my-package-1.0.0.laios.json      # checksum + signature format

Publishers give users the public key; users add it under Marketplace > Trusted keys.
Keep the secret key out of git. Runs with the backend's Python (no extra packages).
"""
import base64
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.usage import ed25519, marketplace  # noqa: E402


def build(src, out_dir):
    pkg = json.loads(Path(src).read_text())
    doc = {"package": pkg, "sha256": __import__("hashlib").sha256(marketplace.canonical(pkg)).hexdigest()}
    out = Path(out_dir) / f"{pkg['id']}.laios.json"
    out.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    print(out)


def keygen(key_id):
    secret = os.urandom(32)
    print(json.dumps({"key_id": key_id, "public": base64.b64encode(ed25519.public_key(secret)).decode(),
                      "secret": base64.b64encode(secret).decode()}, indent=1))


def sign(path, key_id, secret_b64):
    doc = json.loads(Path(path).read_text())
    signed = marketplace.sign_file(doc, key_id, base64.b64decode(secret_b64))
    Path(path).write_text(json.dumps(signed, indent=1, ensure_ascii=False) + "\n")
    print("signed", path)


def check(path):
    doc = json.loads(Path(path).read_text())
    pkg, rep = marketplace.verify(doc)
    print(pkg["id"], pkg["version"], rep["trust"])
    for c in rep["checks"]:
        print(" ", "OK " if c["ok"] else "!! ", c["check"])
    for p in rep["permissions"]:
        print("  needs:", p)


if __name__ == "__main__":
    cmd, *args = sys.argv[1:] or ["help"]
    {"build": build, "keygen": keygen, "sign": sign, "check": check}.get(cmd, lambda *a: print(__doc__))(*args)
