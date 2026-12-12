import asyncio
from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
import re

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from app.features import FeatureStore, requested_feature
from app.model import DigitModel
from app.protocol import INPUT, OUTPUTS, ProtocolError, decode_image, read_object, requested_outputs

DEFAULT_MODEL = Path(__file__).resolve().parents[1] / "models" / "mnist-12.onnx"
MODEL_VERSION = "1"
SERVER_NAME = "mnist-inference"
logger = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(app: FastAPI):
    name = os.getenv("MODEL_NAME", "mnist-12")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name):
        raise ValueError("MODEL_NAME must be a single URL path component")
    path = Path(os.getenv("MODEL_PATH", str(DEFAULT_MODEL)))
    app.state.model_name = name
    app.state.server_version = os.getenv("APP_VERSION", "1.0.0")
    app.state.model = await run_in_threadpool(DigitModel, path)
    app.state.feature_store = FeatureStore.from_env()
    app.state.inference_slots = asyncio.Semaphore(4)
    logger.info("Loaded model %s version %s from %s", name, MODEL_VERSION, path)
    try:
        yield
    finally:
        app.state.model = None


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(ProtocolError)
async def protocol_error(_request: Request, error: ProtocolError):
    return JSONResponse({"error": str(error)}, status_code=error.status)


@app.exception_handler(HTTPException)
async def http_error(_request: Request, error: HTTPException):
    return JSONResponse({"error": str(error.detail)}, status_code=error.status_code, headers=error.headers)


def verify_model(model_name: str, model_version: str) -> None:
    if model_name != app.state.model_name or model_version != MODEL_VERSION:
        raise ProtocolError("Unknown model or version", 404)


@app.get("/v2/health/live")
async def live():
    return {"live": True}


@app.get("/v2/health/ready")
async def ready():
    if app.state.model is None:
        raise ProtocolError("Model is unavailable", 503)
    return {"live": True}


@app.get("/v2")
@app.get("/v2/")
async def server_metadata():
    return {"name": SERVER_NAME, "version": app.state.server_version, "extensions": []}


@app.get("/v2/models/{model_name}/ready")
@app.get("/v2/models/{model_name}/versions/{model_version}/ready")
async def model_ready(model_name: str, model_version: str = MODEL_VERSION):
    verify_model(model_name, model_version)
    await ready()
    return {"name": model_name, "ready": True}


@app.get("/v2/models/{model_name}")
@app.get("/v2/models/{model_name}/versions/{model_version}")
async def model_metadata(model_name: str, model_version: str = MODEL_VERSION):
    verify_model(model_name, model_version)
    return {"name": model_name, "versions": [MODEL_VERSION], "platform": "onnx_onnxv1",
            "inputs": [INPUT], "outputs": list(OUTPUTS.values())}


@app.post("/v2/models/{model_name}/infer")
@app.post("/v2/models/{model_name}/versions/{model_version}/infer")
async def infer(request: Request, model_name: str, model_version: str = MODEL_VERSION):
    verify_model(model_name, model_version)
    model = app.state.model
    if model is None:
        raise ProtocolError("Model is unavailable", 503)
    body = await read_object(request)
    if "id" in body and not isinstance(body["id"], str):
        raise ProtocolError("Request id must be a string")
    image = decode_image(body.get("inputs"))
    outputs = requested_outputs(body)
    feature_id = requested_feature(body)
    store = app.state.feature_store
    if feature_id is not None and store is None:
        raise ProtocolError("Feature database is disabled", 503)
    try:
        async with app.state.inference_slots:
            if store is not None and feature_id is not None:
                image = await run_in_threadpool(store.image, feature_id)
            digit, probabilities = await run_in_threadpool(model.predict, image)
    except ProtocolError:
        raise
    except Exception as exc:
        logger.exception("Inference failed")
        raise ProtocolError("Inference failed", 500) from exc
    values = {"class_id": [digit], "probabilities": probabilities}
    response = {"model_name": model_name, "model_version": MODEL_VERSION,
                "outputs": [{**OUTPUTS[name], "data": values[name]} for name in outputs]}
    if "id" in body:
        response["id"] = body["id"]
    return response
