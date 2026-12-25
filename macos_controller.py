"""Local macOS model controller.

The macOS runtimes share a single Apple GPU/Unified Memory pool, so only one
model process is kept alive.  This controller provides the same small control
surface as the Docker controller while switching model processes through the
existing start/stop scripts.
"""

import asyncio
import os
import secrets
import subprocess
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

ROOT_DIR = Path(__file__).resolve().parent
PORT = int(os.getenv("PANDOCR_MACOS_CONTROLLER_PORT", "8001"))
START_TIMEOUT = 1200
TOKEN = os.getenv("PANDOCR_MODEL_CONTROLLER_TOKEN", "").strip()
MODEL_IDS = ("paddleocr-vl-1.8", "pp-ocrv6", "unlimited-ocr", "ovisocr2", "hpd-parsing")
MODEL_ENVS = {
    "paddleocr-vl-1.8": ("PANDOCR_MACOS_VENV", ".venv-macos"),
    "pp-ocrv6": ("PANDOCR_MACOS_VENV", ".venv-macos"),
    "unlimited-ocr": ("UNLIMITED_OCR_MACOS_VENV", ".venv-unlimited-ocr-macos"),
    "ovisocr2": ("OVISOCR2_MACOS_VENV", ".venv-ovisocr3-macos"),
    "hpd-parsing": ("HPD_PARSING_MACOS_VENV", ".venv-hpd-parsing-macos"),
}

# Import the status/response logic with all logical models visible.  The
# controller itself does not start models during import.
os.environ.setdefault("PANDOCR_MODEL_CONTROL", "none")
os.environ["PANDOCR_MODEL_CATALOG"] = ",".join(MODEL_IDS)
os.environ["PANDOCR_ENABLE_PADDLEOCR_VL"] = "1"
os.environ["PANDOCR_ENABLE_PPOCRV6"] = "1"
os.environ["PANDOCR_ENABLE_UNLIMITED_OCR"] = "1"
os.environ["PANDOCR_ENABLE_HPD_PARSING"] = "1"
os.environ["PANDOCR_ENABLE_OVISOCR2"] = "1"
os.environ["UNLIMITED_OCR_SUPPORTED_BACKENDS"] = "transformers"
os.environ["UNLIMITED_OCR_BACKEND"] = "transformers"
import server  # noqa: E402

# Unified Memory is one pool, although no Docker control is available here.
server.MODELS_SHARE_ONE_GPU = True


def auth_error(request: Request) -> JSONResponse | None:
    supplied = request.headers.get("x-pandocr-controller-token", "")
    if not TOKEN or not secrets.compare_digest(supplied.encode(), TOKEN.encode()):
        return JSONResponse(status_code=401, content={"detail": "Invalid controller token"})
    return None


def model_env(model_id: str) -> dict[str, str]:
    flags = {
        "PANDOCR_ENABLE_PADDLEOCR_VL": "1" if model_id == "paddleocr-vl-1.8" else "0",
        "PANDOCR_ENABLE_PPOCRV6": "1" if model_id == "pp-ocrv6" else "0",
        "PANDOCR_ENABLE_UNLIMITED_OCR": "1" if model_id == "unlimited-ocr" else "0",
        "PANDOCR_ENABLE_HPD_PARSING": "1" if model_id == "hpd-parsing" else "0",
        "PANDOCR_ENABLE_OVISOCR2": "1" if model_id == "ovisocr2" else "0",
    }
    return {
        **os.environ,
        **flags,
        "PANDOCR_ACTIVE_MODEL_ON_START": model_id,
        "PANDOCR_MODEL_CATALOG": ",".join(MODEL_IDS),
        "PANDOCR_SKIP_WEB": "1",
        "PANDOCR_MODEL_CONTROL": "none",
        "HPD_PARSING_MAX_TOKENS": os.getenv("HPD_PARSING_MAX_TOKENS", "8000"),
        "HPD_PARSING_DEVICE": os.getenv("HPD_PARSING_DEVICE", "mps"),
    }


def _run_script(script: str, env: dict, timeout: float) -> None:
    """Run a start or stop script. Its last lines name the reason of a failure."""
    try:
        subprocess.run(["bash", script], cwd=ROOT_DIR, env=env, check=True, timeout=timeout,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        output = exc.output or ""
        # The output of a script that timed out is not decoded.
        output = output.decode("utf-8", "replace") if isinstance(output, bytes) else output
        lines = [line.rstrip() for line in output.splitlines() if line.strip()]
        server.logger.error("%s failed:\n%s", script, "\n".join(lines[-60:]))
        reason = f"took longer than {timeout:.0f} seconds" if isinstance(exc, subprocess.TimeoutExpired) else "failed"
        details = "\n".join(lines[-8:])[-1200:]
        raise RuntimeError(f"{script} {reason}. The log of the controller has more." + (f"\n{details}" if details else "")) from exc


async def _run_switch(model_id: str, executable: Path) -> dict:
    try:
        target = model_env(model_id)
        # Validate the target before stopping a working service. Run imports in
        # the target venv without loading the model into this controller.
        try:
            await asyncio.to_thread(
                subprocess.run,
                [str(executable), "scripts/check-mlx-runtime.py", "--model", model_id],
                cwd=ROOT_DIR, env=target, check=True, timeout=120, capture_output=True, text=True,
            )
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or "dependency check failed").strip().splitlines()[-1:]
            raise RuntimeError(f"Cannot start {model_id}. {' '.join(detail)[:300]}") from exc
        deadline = time.monotonic() + START_TIMEOUT
        await asyncio.to_thread(_run_script, "scripts/stop-macos-models.sh", os.environ.copy(), 120)
        await asyncio.to_thread(_run_script, "scripts/start-macos.sh", target, START_TIMEOUT)
        # The script waits for the service. Some services load their model after that.
        await server.wait_model_ready(model_id, max(1, deadline - time.monotonic()))
        state = await server.runtime_exclusivity_snapshot()
        if state["readyModelIds"] != [model_id] or state["runningModelIds"] != [model_id]:
            raise RuntimeError(f"{model_id} is not the only running and ready model")
        server.set_model_runtime_operation("ready", f"{model_id} is ready", model_id)
    except Exception as exc:
        server.set_model_runtime_operation("error", str(exc), model_id)
        server.logger.exception("macOS switch failed for %s", model_id)
    return dict(server.model_runtime_operation)


async def switch_model(model_id: str) -> dict:
    if model_id not in MODEL_ENVS:
        raise HTTPException(400, f"Unknown model id: {model_id}")
    # Use the same critical section as acquire_controller_ocr_lease. Do not
    # hold it through process startup: competing requests should fail promptly.
    async with server.model_runtime_lock:
        server.require_controller_ocr_lease_store_ready()
        if server.controller_ocr_lease_count():
            raise HTTPException(409, "OCR is running. Wait before switching models.")
        if server.model_runtime_task and not server.model_runtime_task.done():
            raise HTTPException(409, "A model switch is already running.")
        key, fallback = MODEL_ENVS[model_id]
        executable = ROOT_DIR / os.getenv(key, fallback) / "bin" / "python"
        # check-mlx-runtime.py looks at the packages. A broken link is not a file.
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise HTTPException(409, f"Install this model first with ./macos-one-click.command --model {model_id}")
        server.set_model_runtime_operation("switching", f"Switching to {model_id}", model_id)
        task = server.model_runtime_task = asyncio.create_task(_run_switch(model_id, executable))
    # A disconnected Web client must not release the guard while a subprocess runs.
    return await asyncio.shield(task)


@asynccontextmanager
async def lifespan(_: FastAPI):
    server.load_controller_ocr_leases()
    yield


app = FastAPI(title="PaddleOCR Local macOS Model Controller", docs_url=None, redoc_url=None,
              openapi_url=None, lifespan=lifespan)


@app.middleware("http")
async def authenticate(request: Request, call_next):
    return auth_error(request) or await call_next(request)


@app.get("/health")
async def health():
    return {"status": "ok", "controlAvailable": True}


@app.get("/model-runtime")
async def model_runtime():
    payload = await server.build_model_runtime_payload()
    payload["controlMode"] = "macos"
    payload["controlAvailable"] = True
    return payload


@app.post("/model-runtime/switch")
async def switch(request: server.ModelSwitchRequest):
    operation = await switch_model(request.modelId)
    if operation["state"] == "error":
        return JSONResponse(status_code=500, content={"detail": operation["message"], "operation": operation})
    return await model_runtime()


@app.get("/unlimited-ocr/backend")
async def get_backend():
    return {"backend": "transformers", "supportedBackends": ["transformers"],
            "runtime": await server.model_runtime_status("unlimited-ocr")}


@app.post("/unlimited-ocr/backend")
async def switch_backend(request: server.UnlimitedOcrBackendRequest):
    server.normalize_unlimited_ocr_backend(request.backend)
    return await model_runtime()


@app.post("/ocr-leases/acquire")
async def acquire_lease(request: server.OCRLeaseRequest):
    return await server.acquire_controller_ocr_lease(request.modelId)


@app.post("/ocr-leases/reconcile")
async def reconcile_ocr_leases(request: server.OCRLeaseReconcileRequest):
    return {"ok": True, "released": await server.reconcile_controller_ocr_leases(request.activeLeaseIds)}


@app.delete("/ocr-leases/{lease_id}")
async def release_lease(lease_id: str):
    return {"ok": True, "released": await server.release_controller_ocr_lease(lease_id)}
