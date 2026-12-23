#!/usr/bin/env python3
"""Offline macOS dependency checks. With no profile, check the MLX server."""

from __future__ import annotations

import argparse
import importlib
import importlib.metadata
import os
import re
import sys
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parent.parent
REQUIREMENTS_FILE = ROOT_DIR / "requirements-macos-mlx.txt"
PIN_PATTERN = re.compile(r"^\s*([A-Za-z0-9_.-]+)(?:\[[^]]+\])?\s*==\s*([^\s#]+)")
MLX_IMPORTS = ("mlx_lm", "mlx_vlm", "mlx_vlm.server")


def required_versions(path: Path | None = None) -> list[tuple[str, str]]:
    path = path or REQUIREMENTS_FILE
    pins: list[tuple[str, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("-r "):
            pins.extend(required_versions(path.parent / line[3:].strip()))
            continue
        match = PIN_PATTERN.match(line)
        if match:
            pins.append(match.groups())
    return pins


def fail(message: str) -> None:
    print(f"macOS runtime check failed: {message}", file=sys.stderr)
    raise SystemExit(1)


def model_requirements(model: str) -> tuple[dict[str, str], tuple[str, ...]]:
    base = ("fastapi", "uvicorn", "fitz", "PIL", "multipart")
    if model in {"paddleocr-vl-1.8", "pp-ocrv6"}:
        pins = dict(required_versions(ROOT_DIR / "requirements-macos.txt"))
        pins["paddlepaddle"] = os.getenv("PADDLEPADDLE_VERSION", "3.3.0")
        imports = base + ("paddle", "paddleocr", "paddlex", "sentencepiece.sentencepiece_model_pb2")
        if model == "paddleocr-vl-1.8" and os.getenv("PANDOCR_MACOS_BACKEND", "mlx") == "mlx":
            pins.update(required_versions())
            imports += MLX_IMPORTS
        return pins, imports
    modules = {
        "ovisocr2": ("mlx_vlm", "playwright.sync_api", "bs4", "markdown_it"),
        "unlimited-ocr": ("addict", "easydict", "psutil", "einops", "requests", "matplotlib"),
        "hpd-parsing": ("timm", "einops", "huggingface_hub"),
    }
    if model not in modules:
        fail(f"Unknown model {model}")
    pins = dict(required_versions(ROOT_DIR / f"requirements-macos-{model}.txt"))
    if model == "ovisocr2":
        pins.update(required_versions(ROOT_DIR / "requirements-ovisocr3-render.txt"))
    return pins, base + ("torch", "torchvision", "transformers") + modules[model]


def check_runtime(model: str | None = None) -> str:
    if sys.version_info[:2] not in {(3, 12), (3, 13)}:
        fail(
            f"Python 3.12 or 3.13 is required, but this environment uses "
            f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}."
        )

    installed_versions: list[tuple[str, str]] = []
    pins, imports = model_requirements(model) if model else (dict(required_versions()), MLX_IMPORTS)
    for package, expected in pins.items():
        try:
            installed = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            fail(f"{package} is not installed.")
        if installed != expected:
            fail(f"{package}=={expected} is required, but {installed} is installed.")
        installed_versions.append((package, installed))

    for module_name in imports:
        try:
            importlib.import_module(module_name)
        except Exception as exc:
            fail(f"cannot import {module_name}: {exc.__class__.__name__}: {exc}")

    return ", ".join(f"{package}={version}" for package, version in installed_versions)


def main(model: str | None = None) -> None:
    versions = check_runtime(model) if model else check_runtime()
    print(f"{model or 'MLX'} runtime check passed ({versions})")


if __name__ == "__main__":
    os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", help="Logical model ID. The default checks just the MLX server.")
    main(parser.parse_args().model)
