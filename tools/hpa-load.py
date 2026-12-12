from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import time
from urllib.request import Request, urlopen

url = sys.argv[1]
payload = Path("/request/digit.json").read_bytes()
deadline = time.monotonic() + 105


def worker(_):
    ok = errors = 0
    while time.monotonic() < deadline:
        try:
            request = Request(url, data=payload, headers={"Content-Type": "application/json"})
            with urlopen(request, timeout=8) as response:
                outputs = json.load(response)["outputs"]
            digit = next(item["data"] for item in outputs if item["name"] == "class_id")
            if digit != [7]:
                raise ValueError(f"Bad class: {digit}")
            ok += 1
        except (OSError, ValueError, KeyError, StopIteration):
            errors += 1
    return ok, errors


with ThreadPoolExecutor(max_workers=12) as pool:
    measures = list(pool.map(worker, range(12)))
count, failures = map(sum, zip(*measures))
print(f"ok={count} errors={failures}", flush=True)
sys.exit(0 if count and not failures else 1)
