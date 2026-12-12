import json
import math

import numpy as np
from fastapi import Request

from app.model import CLASSES, INPUT_NAME, INPUT_SHAPE

MAX_BODY = 128 * 1024
PIXELS = math.prod(INPUT_SHAPE)
FP32_MAX = float(np.finfo(np.float32).max)
INPUT = {"name": INPUT_NAME, "datatype": "FP32", "shape": list(INPUT_SHAPE)}
OUTPUTS = {
    "class_id": {"name": "class_id", "datatype": "INT64", "shape": [1]},
    "probabilities": {"name": "probabilities", "datatype": "FP32", "shape": [1, CLASSES]},
}


class ProtocolError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


async def read_object(request: Request) -> dict:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BODY:
            raise ProtocolError("Request body exceeds 128 KiB", 413)
        data.extend(chunk)
    try:
        body = json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise ProtocolError("Invalid JSON") from exc
    if not isinstance(body, dict):
        raise ProtocolError("Expected a JSON object")
    return body


def decode_image(inputs: object) -> np.ndarray:
    if not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], dict):
        raise ProtocolError("Expected exactly one input tensor")
    tensor = inputs[0]
    if tensor.get("name") != INPUT_NAME or tensor.get("datatype") != "FP32":
        raise ProtocolError("Expected input image with datatype FP32")
    shape = tensor.get("shape")
    if not isinstance(shape, list) or tuple(shape) != INPUT_SHAPE or any(type(v) is not int for v in shape):
        raise ProtocolError("Expected image shape [1, 1, 28, 28]")
    data = tensor.get("data")
    if not isinstance(data, list):
        raise ProtocolError("Expected a tensor data array")
    if len(data) == 1:
        data = flatten_image(data)
    return decode_pixels(data)


def decode_pixels(data: object) -> np.ndarray:
    if not isinstance(data, list) or len(data) != PIXELS:
        raise ProtocolError(f"Expected {PIXELS} pixel values")
    pixels = []
    for value in data:
        if type(value) not in (int, float) or not -FP32_MAX <= value <= FP32_MAX:
            raise ProtocolError("Pixel values must be finite FP32 numbers")
        pixels.append(min(1.0, max(0.0, value)))
    return np.asarray(pixels, dtype=np.float32).reshape(INPUT_SHAPE)


def flatten_image(data: list) -> list:
    channels = data[0]
    if not isinstance(channels, list) or len(channels) != 1:
        raise ProtocolError("Expected nested image data with one channel")
    rows = channels[0]
    if not isinstance(rows, list) or len(rows) != 28:
        raise ProtocolError("Expected 28 image rows")
    if any(not isinstance(row, list) or len(row) != 28 for row in rows):
        raise ProtocolError("Expected 28 pixels per row")
    return [value for row in rows for value in row]


def requested_outputs(body: dict) -> list[str]:
    if "outputs" not in body:
        return list(OUTPUTS)
    requested = body["outputs"]
    if not isinstance(requested, list):
        raise ProtocolError("Expected an outputs array")
    if not requested:
        return list(OUTPUTS)
    names = []
    for item in requested:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ProtocolError("Expected a named output")
        name = item["name"]
        if name not in OUTPUTS or name in names:
            raise ProtocolError("Unknown or duplicate output")
        names.append(name)
    return names
