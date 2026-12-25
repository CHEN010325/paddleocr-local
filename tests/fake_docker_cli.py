"""Stands in for the docker and nvidia-smi commands when the deployment scripts are tested.

It is started with the name of the program and its arguments. FAKE_STATE names a JSON
file: {"containers": {name: {...}}, "gpus": [...], "fail": ["part of a command"], "calls": []}.
"""
import json
import os
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # As docker does on every system.
path = Path(os.environ["FAKE_STATE"])
state = json.loads(path.read_text(encoding="utf-8"))
program, *arguments = sys.argv[1:]
line = " ".join(arguments)
state["calls"].append([program, *arguments])
containers = state["containers"]


def finish(output="", status=0):
    path.write_text(json.dumps(state), encoding="utf-8")
    if output:
        print(output)
    sys.exit(status)


if any(part in line for part in state.get("fail", [])):
    print("simulated failure", file=sys.stderr)
    finish(status=1)

if program == "nvidia-smi":
    query = next((a.partition("=")[2] for a in arguments if a.startswith("--query-gpu=")), "")
    if not query:
        finish(f"| NVIDIA-SMI 610.00   Driver Version: 610.00   CUDA Version: {state.get('cuda', '13.1')} |")
    if not state["gpus"]:
        finish(status=9)
    finish("\n".join(", ".join(str(gpu[field]) for field in query.split(",")) for gpu in state["gpus"]))

command = arguments[0] if arguments else ""
if command == "info":
    finish({"{{.OSType}} {{.MemTotal}}": "linux 33554432000"}.get(arguments[-1], "29.1.0"))
if command == "ps":
    port = next((a.partition("=")[2] for a in arguments if a.startswith("publish=")), None)
    names = [n for n, c in containers.items() if port is None or c.get("port") == port]
    finish("\n".join(n for n in names if "--all" in arguments or containers[n].get("status") == "running"))
if command == "inspect":
    container = containers.get(arguments[-1])
    if container is None:
        print("No such container", file=sys.stderr)
        finish(status=1)
    labels = container.get("labels") or {}
    template = arguments[arguments.index("--format") + 1]
    if template.startswith("{{index"):
        finish(labels.get(template.split('"')[1], ""))
    finish({"{{json .Config.Labels}}": json.dumps(labels, ensure_ascii=False), "{{.Config.Image}}": container["image"],
            "{{.State.Status}}": container.get("status", "created")}[template])
if command == "rm":
    containers.pop(arguments[-1])
    finish(arguments[-1])

assert command == "compose", arguments
if "version" in arguments:
    finish(state.get("compose", "5.6.1"))
if "run" in arguments and "--query-gpu=uuid" in arguments:
    finish("\n".join(state.get("visible", [gpu["uuid"] for gpu in state["gpus"]])))
if "exec" in arguments:
    state["stdin"] = sys.stdin.read()
    finish("  paddleocr-vl-1.8: ready")
finish()
