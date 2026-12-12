import hashlib
import os
from pathlib import Path
import sys
import tempfile
import time
from urllib.request import urlopen


def verified(path, expected):
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == expected
    except FileNotFoundError:
        return False


path = Path(os.environ["MODEL_PATH"])
expected = os.environ["MODEL_SHA256"]
if sys.argv[1] == "verify":
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline and not verified(path, expected):
        time.sleep(1)
if verified(path, expected):
    print(f"Verified {path.name} sha256={expected}", flush=True)
    sys.exit(0)
if sys.argv[1] == "verify":
    sys.exit(f"Model missing or checksum mismatch: {path}")

with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
    staged = Path(temporary.name)
    try:
        with urlopen(os.environ["MODEL_URL"], timeout=20) as response:
            payload = response.read(1_048_577)
        if len(payload) > 1_048_576 or hashlib.sha256(payload).hexdigest() != expected:
            sys.exit("Downloaded model has an unexpected size or SHA-256")
        temporary.write(payload)
        temporary.flush()
        os.fsync(temporary.fileno())
        staged.chmod(0o444)
        staged.replace(path)
        print(f"Downloaded {path.name}: {len(payload)} bytes, sha256={expected}", flush=True)
    finally:
        staged.unlink(missing_ok=True)
