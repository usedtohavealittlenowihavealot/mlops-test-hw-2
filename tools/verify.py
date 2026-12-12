#!/usr/bin/env python3
import argparse
from copy import deepcopy
import json
import math
from pathlib import Path
import random

from http_api import request, require, wait_ready

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def verify_prediction(status, body, metadata, request_id):
    require(status == 200, f"Inference returned HTTP {status}: {body}")
    require(body.get("id") == request_id, "Incorrect request id")
    require(body["model_name"] == metadata["name"], "Incorrect model name")
    require(body["model_version"] in metadata["versions"], "Incorrect model version")
    outputs = {tensor["name"]: tensor for tensor in body["outputs"]}
    require(len(body["outputs"]) == len(outputs), "Duplicate outputs")
    require(set(outputs) == {tensor["name"] for tensor in metadata["outputs"]}, "Missing outputs")
    for spec in metadata["outputs"]:
        tensor = outputs[spec["name"]]
        require(all(tensor[key] == value for key, value in spec.items()), f"Incorrect tensor: {tensor}")
    (digit,) = outputs["class_id"]["data"]
    probabilities = outputs["probabilities"]["data"]
    require(type(digit) is int and 0 <= digit <= 9, f"Invalid digit: {digit}")
    require(len(probabilities) == 10 and all(math.isfinite(p) and 0 <= p <= 1 for p in probabilities)
            and math.isclose(sum(probabilities), 1, abs_tol=1e-6), f"Invalid probabilities: {probabilities}")
    require(digit == max(range(10), key=probabilities.__getitem__), "Digit does not match the scores")
    return digit


def main():
    parser = argparse.ArgumentParser(description="Check the HTTP inference contract and golden samples.")
    parser.add_argument("base", nargs="?", default="http://127.0.0.1:8080")
    parser.add_argument("--model", default="mnist-12")
    parser.add_argument("--server-version")
    parser.add_argument("--random", type=int, default=64, metavar="N")
    args = parser.parse_args()
    if args.random < 1:
        parser.error("--random must be positive")

    wait_ready(args.base)
    path = f"/v2/models/{args.model}"
    status, server = request(args.base, "/v2")
    require(status == 200 and {"name", "version", "extensions"} <= server.keys(), f"Server metadata: {server}")
    if args.server_version is not None:
        require(server["version"] == args.server_version, f"Server version: {server}")
    status, metadata = request(args.base, path)
    require(status == 200 and metadata["name"] == args.model, f"Model metadata: {metadata}")
    versioned = f"{path}/versions/{metadata['versions'][0]}"
    require(request(args.base, versioned) == (200, metadata), "Versioned metadata differs")
    require(metadata["inputs"] == [{"name": "image", "datatype": "FP32", "shape": [1, 1, 28, 28]}],
            f"Unexpected input metadata: {metadata['inputs']}")
    for route in ("/v2/health/live", "/v2/health/ready", path + "/ready", versioned + "/ready"):
        status, body = request(args.base, route)
        require(status == 200 and (body.get("ready") or body.get("live")), f"Health response: {route} {body}")

    for digit in (1, 3, 7):
        example = json.loads((EXAMPLES / f"digit-{digit}.json").read_text())
        status, body = request(args.base, path + "/infer", example)
        require(verify_prediction(status, body, metadata, example["id"]) == digit, f"Golden digit {digit}: {body}")
    nested = deepcopy(example)
    pixels = nested["inputs"][0]["data"]
    nested["inputs"][0]["data"] = [[[pixels[offset:offset+28] for offset in range(0, len(pixels), 28)]]]
    nested["outputs"] = [{"name": "class_id"}]
    status, body = request(args.base, versioned + "/infer", nested)
    require(status == 200 and body["outputs"] == [{"name": "class_id", "datatype": "INT64", "shape": [1],
                                                    "data": [7]}], f"Nested inference or output selection: {body}")

    rng = random.Random(7103)
    input_spec = metadata["inputs"][0]
    for trial in range(args.random):
        payload = {"id": str(trial), "inputs": [{**input_spec,
                    "data": [rng.uniform(-2, 2) for _ in range(math.prod(input_spec["shape"]))]}]}
        status, body = request(args.base, path + "/infer", payload)
        verify_prediction(status, body, metadata, payload["id"])

    invalid = [
        (path + "/infer", b"{", 400),
        (path + "/infer", b"[]", 400),
        (path + "/infer", {"inputs": []}, 400),
        (path + "/infer", {"inputs": [{**input_spec, "shape": [1, 784], "data": pixels}]}, 400),
        (path + "/infer", {"inputs": [{**input_spec, "shape": [True, 1, 28, 28], "data": pixels}]}, 400),
        (path + "/infer", {"inputs": [{**input_spec, "datatype": "FP64", "data": pixels}]}, 400),
        (path + "/infer", {"inputs": [{**input_spec, "data": pixels[:-1]}]}, 400),
        (path + "/infer", {"inputs": [{**input_spec, "data": [True, *pixels[1:]]}]}, 400),
        (path + "/infer", {"inputs": [{**input_spec, "data": [1e300, *pixels[1:]]}]}, 400),
        (path + "/infer", json.dumps({"inputs": [{**input_spec, "data": [float("nan"), *pixels[1:]]}]}).encode(), 400),
        (path + "/infer", {**example, "outputs": [{"name": "unknown"}]}, 400),
        (path + "/infer", {**example, "id": 4}, 400),
        (path + "/infer", b"x" * (128 * 1024 + 1), 413),
        ("/v2/models/unknown", None, 404),
        (path + "/versions/unknown/infer", example, 404),
    ]
    for route, payload, expected_status in invalid:
        status, body = request(args.base, route, payload)
        require(status == expected_status and isinstance(body.get("error"), str),
                f"Expected HTTP {expected_status} with an OIP error on {route}: {status} {body}")
    print(f"PASS: metadata, probes, 3 golden digits, {args.random} random valid requests, "
          f"{len(invalid)} error cases and versioned inference")


if __name__ == "__main__":
    main()
