"""Helper of the macOS launchers. It needs nothing but the standard library.

macos_services.py launch LOG HOST PORT SETTING COMMAND...  Start a service, print its process ID.
macos_services.py state models|web|controller              Print a hash of its settings and code.
macos_services.py pipeline TEMPLATE OUTPUT BACKEND          Write the PaddleX configuration.
"""
import ast
import hashlib
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL_SETTINGS = ("PADDLE", "PPOCR_", "MLX_", "UNLIMITED_OCR_", "OVISOCR", "HPD_PARSING_", "HF_", "PYTORCH_",
                  "PANDOCR_MACOS_BACKEND", "PANDOCR_MACOS_VENV")
# Which model runs is chosen at each start and may change in the page. The launcher
# compares it itself, because the page and the controller go on when it changes.
SELECTION = re.compile(r"PANDOCR_ENABLE_(PADDLEOCR_VL|PPOCRV6|UNLIMITED_OCR|HPD_PARSING|OVISOCR2|NAVIDC_OCR)$"
                       r"|PANDOCR_ACTIVE_MODEL_ON_START$|PANDOCR_MACOS_LOCK_OWNER$|PANDOCR_(SKIP_WEB|OPEN_BROWSER)$"
                       r"|PANDOCR_ONE_CLICK_")
MODEL_CODE = {
    "paddleocr-vl-1.8": ["scripts/macos_mlx_vlm_server.py", "pipeline_config_macos_mlx.template.yaml"],
    "pp-ocrv6": ["pipeline_config_ocr_v6.yaml"],
    "unlimited-ocr": ["unlimited_ocr_adapter.py"],
    "ovisocr2": ["ovisocr2_adapter.py", "ovisocr3_prompts/*"],
    "hpd-parsing": ["hpd_parsing_adapter.py", "hpd_parsing_macos_server.py"],
}


def source_files(entries: list[str]) -> list[Path]:
    """The files of the project that the entries consist of, with everything they import."""
    todo = [path for entry in entries for path in ROOT.glob(entry)]
    found = set()
    while todo:
        path = todo.pop()
        if path in found or not path.is_file():
            continue
        found.add(path)
        if path.suffix != ".py":
            continue
        for node in ast.walk(ast.parse(path.read_bytes())):
            names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else \
                [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            todo += [ROOT / f"{name.partition('.')[0]}.py" for name in names if name]
    return sorted(found)


def state(kind: str) -> str:
    if kind == "models":
        model = os.environ["PANDOCR_ACTIVE_MODEL_ON_START"]
        names = [name for name in os.environ if name.startswith(MODEL_SETTINGS)]
        entries = [*MODEL_CODE[model], "requirements-macos*.txt"]
    else:
        model = ""
        names = [name for name in os.environ if name.startswith((*MODEL_SETTINGS, "PANDOCR_")) and not SELECTION.match(name)]
        entries = ["server.py" if kind == "web" else "macos_controller.py", "requirements.txt"]
    digest = hashlib.sha256(model.encode())
    for name in sorted(names):
        digest.update(f"\0{name}={os.environ[name]}".encode("utf-8", "surrogateescape"))
    for path in source_files(entries):
        digest.update(f"\0{path.relative_to(ROOT).as_posix()}\0".encode() + path.read_bytes())
    return digest.hexdigest()


def port_user(host: str, port: int) -> str | None:
    """Who listens on the port, or None if it is free."""
    address = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    try:
        socket.create_connection((address, port), timeout=2).close()
    except OSError:
        return None
    if shutil.which("lsof"):
        lines = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True,
                               text=True, errors="replace").stdout.splitlines()[1:]
        if lines:
            return "{0} (process {1})".format(*lines[0].split())
    return "another program"


def launch(log: str, host: str, port: str, setting: str, *command: str) -> None:
    user = port_user(host, int(port))
    if user:
        sys.exit(f"Port {port} is already used by {user}. Stop it, or choose another port with {setting}=...")
    path = ROOT / log
    path.parent.mkdir(exist_ok=True)
    if path.exists() and path.stat().st_size:
        os.replace(path, path.with_name(path.name + ".1"))  # The previous run may explain a problem.
    environment = {name: value for name, value in os.environ.items() if name != "PANDOCR_MACOS_LOCK_OWNER"}
    environment["PYTHONUNBUFFERED"] = "1"
    with open(path, "wb") as stream:
        process = subprocess.Popen(command, cwd=ROOT, env=environment, stdin=subprocess.DEVNULL, stdout=stream,
                                   stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)
    print(process.pid)


def pipeline(template: str, output: str, backend: str) -> None:
    text = (ROOT / template).read_text(encoding="utf-8")
    if backend == "native":  # The model runs inside PaddleX.
        text, count = re.subn(r"(?m)^( *)genai_config:\n(?:\1 +.*\n?)+", r"\1genai_config:\n\1  backend: native\n", text)
        assert count == 1, "The template has no genai_config"
    else:
        text = text.replace("__MLX_SERVER_URL__", f"http://{os.environ['MLX_HOST']}:{os.environ['MLX_PORT']}/")
        text = text.replace("__MLX_MODEL__", os.environ["MLX_MODEL"])
    (ROOT / output).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    action, *arguments = sys.argv[1:]
    if action == "state":
        print(state(*arguments))
    else:
        {"launch": launch, "pipeline": pipeline}[action](*arguments)
