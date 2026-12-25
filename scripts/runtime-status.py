"""Print what the model controller reports. Runs inside the web container, by standard input.

Exit status 0: the model is ready or starting. 1: it cannot start, or --require-model
was given and no model is ready.
"""
import json
import os
import sys
import urllib.error
import urllib.request

request = urllib.request.Request("http://127.0.0.1:8000/api/model-runtime")
token = os.environ.get("PANDOCR_API_TOKEN", "").strip()
if token:
    request.add_header("Authorization", "Bearer " + token)
try:
    with urllib.request.urlopen(request, timeout=60) as response:
        runtime = json.load(response)
except (OSError, ValueError) as error:
    detail = error.read().decode("utf-8", "replace") if isinstance(error, urllib.error.HTTPError) else ""
    sys.exit(f"[FAILED] Model status is not available: {error} {detail}".rstrip())

operation = runtime.get("operation") or {}
ready = runtime.get("readyModelIds") or []
for model_id, status in (runtime.get("models") or {}).items():
    state = "ready" if status.get("ready") else status.get("state") or "unknown"
    print(f"  {model_id}: {state}")
gpu = (runtime.get("gpuPreflight") or {}).get("gpu") or {}
if gpu.get("name"):
    print(f"  GPU: {gpu['name']}")
if operation.get("message"):
    print(f"  {operation['message']}")
if not runtime.get("controlAvailable") and runtime.get("controlMode") in ("docker", "remote"):
    sys.exit("[FAILED] The controller cannot reach Docker, so models cannot be started.")
if operation.get("state") == "error":
    sys.exit(1)
if "--require-model" in sys.argv and not ready:
    sys.exit("No model is ready yet. The first start of a model can take several minutes.")
