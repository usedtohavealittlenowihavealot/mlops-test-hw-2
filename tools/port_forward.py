#!/usr/bin/env python3
from contextlib import contextmanager
import json
import re
import selectors
import subprocess

from verify import EXAMPLES
from http_api import request, require


@contextmanager
def forward(context, namespace):
    command = ["kubectl"]
    if context:
        command += ["--context", context]
    command += ["-n", namespace, "port-forward", "--address=127.0.0.1", "service/inference", ":8080"]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as process:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                require(selector.select(timeout=35), "Не дождались kubectl port-forward")
                first = process.stdout.readline().strip()
                port = re.search(r"Forwarding from 127\.0\.0\.1:(\d+) -> 8080", first)
                require(port is not None, first or "Port-forward завершился")
                yield f"http://127.0.0.1:{port.group(1)}"
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


def verify(context, namespace):
    with forward(context, namespace) as address:
        payload = json.loads((EXAMPLES / "digit-7.json").read_text())
        status, response = request(address, "/v2/models/mnist-12/infer", payload)
        require(status == 200, f"Неожиданный ответ: {status} {response}")
        classes = [item["data"] for item in response["outputs"] if item["name"] == "class_id"]
        require(classes == [[7]], f"Неожиданный класс: {response}")
        return {"status": status, "class_id": 7}
