import json
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def request(base, path, payload=None, timeout=10):
    if payload is None or isinstance(payload, bytes):
        raw = payload
    else:
        raw = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
    req = Request(base.rstrip("/") + path, data=raw, headers={"Content-Type": "application/json"})
    try:
        response = urlopen(req, timeout=timeout)
    except HTTPError as error:
        response = error
    with response:
        return response.status, json.load(response)


def wait_ready(base, timeout=30):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            status, body = request(base, "/v2/health/ready", timeout=2)
            if status == 200:
                return
            last = (status, body)
        except (OSError, URLError, ValueError) as exc:
            last = exc
        time.sleep(0.2)
    raise RuntimeError(f"Server did not become ready: {last}")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)
