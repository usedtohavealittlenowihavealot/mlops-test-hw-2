#!/usr/bin/env python3
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import platform
import subprocess
from threading import Event, Thread
import time

from http_api import request, require, wait_ready

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def container_metrics(container, stop, samples):
    while not stop.is_set():
        try:
            result = subprocess.run(
                ["docker", "stats", "--no-stream", "--format", "{{json .}}", container],
                check=True, text=True, capture_output=True, timeout=8,
            )
            sample = json.loads(result.stdout)
            samples.append({"cpu": sample["CPUPerc"], "memory": sample["MemUsage"]})
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            return
        stop.wait(1)


def percentile(times, fraction):
    if times:
        return round(times[math.ceil(fraction * len(times)) - 1] * 1000, 3)
    return None


def measure(base, route, examples, clients, duration, timeout, container):
    samples = []
    stop = Event()
    monitor = Thread(target=container_metrics, args=(container, stop, samples), daemon=True)
    if container:
        monitor.start()
    start = time.perf_counter()
    deadline = start + duration

    def worker(index):
        times, errors = [], []
        failed = 0
        while time.perf_counter() < deadline:
            expected, payload = examples[index % len(examples)]
            index += 1
            sent = time.perf_counter()
            try:
                status, response = request(base, route, payload, timeout)
                require(status == 200, f"HTTP {status}: {response}")
                require(response.get("id") == payload["id"] and response["outputs"][0]["data"] == [expected],
                        f"Incorrect prediction: {response}")
            except (OSError, RuntimeError, ValueError, IndexError, KeyError, TypeError) as exc:
                failed += 1
                if len(errors) < 3:
                    errors.append(str(exc))
            else:
                times.append(time.perf_counter() - sent)
        return times, failed, errors

    try:
        with ThreadPoolExecutor(max_workers=clients) as executor:
            measurements = list(executor.map(worker, range(clients)))
        elapsed = time.perf_counter() - start
    finally:
        stop.set()
        if container:
            monitor.join(timeout=9)
    times = sorted(value for recorded, _, _ in measurements for value in recorded)
    failed = sum(count for _, count, _ in measurements)
    total = len(times) + failed
    return {
        "clients": clients, "duration_s": round(elapsed, 3), "requests": total,
        "ok": len(times), "errors": failed, "error_pct": round(100 * failed / total, 3) if total else None,
        "rps": round(len(times) / elapsed, 2), "p50_ms": percentile(times, 0.50),
        "p95_ms": percentile(times, 0.95), "p99_ms": percentile(times, 0.99),
        "error_examples": [item for _, _, errors in measurements for item in errors][:5],
        "docker_stats": samples,
    }


def main():
    parser = argparse.ArgumentParser(description="Closed-loop HTTP load test with verified predictions.")
    parser.add_argument("--base", default="http://127.0.0.1:8080")
    parser.add_argument("--model", default="mnist-12")
    parser.add_argument("--clients", type=int, nargs="+", default=[1, 2, 4, 8])
    parser.add_argument("--duration", type=float, default=20, help="Seconds per clients level and repetition")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=10)
    parser.add_argument("--container", help="Collect docker stats and identify the running image")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not args.clients or min(args.clients) < 1 or args.repeat < 1 or any(
        not math.isfinite(value) or value <= 0 for value in (args.duration, args.timeout)
    ):
        parser.error("Clients, repeat, duration and timeout must be positive")

    wait_ready(args.base)
    status, server = request(args.base, "/v2")
    require(status == 200, f"Metadata unavailable: {server}")
    path = f"/v2/models/{args.model}/infer"
    fixtures = []
    for digit in (1, 3, 7):
        payload = json.loads((EXAMPLES / f"digit-{digit}.json").read_text())
        payload["outputs"] = [{"name": "class_id"}]
        fixtures.append((digit, payload))
    for _ in range(4):
        for digit, payload in fixtures:
            status, response = request(args.base, path, payload)
            require(status == 200 and response["outputs"][0]["data"] == [digit], f"Warmup failed: {response}")

    report = {"timestamp_utc": datetime.now(timezone.utc).isoformat(), "client_host": platform.platform(),
              "server": server, "model": args.model, "warmup_requests": 12,
              "target_duration_s": args.duration, "runs": []}
    if args.container:
        info = json.loads(subprocess.check_output(["docker", "inspect", args.container], text=True))[0]
        config = info["HostConfig"]
        report["container"] = {"name": args.container, "image": info["Config"]["Image"], "image_id": info["Image"],
                               "cpus": config["NanoCpus"] / 1e9, "memory_bytes": config["Memory"]}
    for repeat in range(1, args.repeat + 1):
        for clients in args.clients:
            sample = measure(args.base, path, fixtures, clients, args.duration, args.timeout, args.container)
            report["runs"].append({"repeat": repeat, **sample})
            print(f"{repeat=} {clients=} ok={sample['ok']} errors={sample['errors']} "
                  f"rps={sample['rps']} p95={sample['p95_ms']} ms", flush=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return int(any(run["errors"] or not run["ok"] for run in report["runs"]))


if __name__ == "__main__":
    raise SystemExit(main())
