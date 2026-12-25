"""Command-line and watch-folder client for a running PaddleOCR Local server."""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import shutil
import ssl
import sys
import tempfile
import time
from contextlib import ExitStack, suppress
from datetime import datetime, timezone
from itertools import chain, count
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

import certifi
import httpx

from ocr_assets import rewrite_image_references


SUPPORTED_EXTENSIONS = {
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".bmp",
    ".webp",
    ".tiff",
    ".tif",
    ".gif",
    ".ppt",
    ".pptx",
    ".doc",
    ".docx",
}
OFFICE_EXTENSIONS = {".ppt", ".pptx", ".doc", ".docx"}


MODEL_ALIASES = {"paddleocr-vl-1.6": "paddleocr-vl-1.8", "ovisocr3": "ovisocr2"}
# The server is starting, or another request or model has the graphics card.
BUSY = {409, 429, 502, 503, 504}
# Only another file, or other settings of the server, can help.
UNUSABLE_FILE = {400, 413, 415, 422}
POLL_SECONDS = 2.5


class ServerError(RuntimeError):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"{detail} (HTTP {status})")
        self.status = status


def checked(response: httpx.Response) -> httpx.Response:
    """Report the reason that the server gives instead of the status alone."""
    if response.is_success:
        return response
    try:
        detail = response.json()["detail"]
    except (ValueError, KeyError, TypeError):
        detail = response.reason_phrase or "The server refused the request"
    if response.status_code == 401:
        detail = "The server needs a valid API token. Set PANDOCR_API_TOKEN or use --token"
    raise ServerError(response.status_code, detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False))


class PandOCRClient:
    # How long the parts of the last call of parse() took.
    seconds: dict[str, float] = {}

    def __init__(self, base_url: str, token: str | None = None, timeout: float = 3600, proxy: str | None = None) -> None:
        token = (token or "").strip()
        if not (token.isascii() and token.isprintable()):
            raise ValueError("The API token contains characters that cannot be sent")
        trusted = ssl.create_default_context()  # Includes certificates installed on this computer.
        trusted.load_verify_locations(certifi.where())
        # Documents and the token must not go to a proxy that is meant for browsing.
        self.client = httpx.Client(
            base_url=base_url.strip().rstrip("/"), headers={"Authorization": f"Bearer {token}"} if token else {},
            timeout=httpx.Timeout(timeout, connect=10), trust_env=False, proxy=proxy or None, verify=trusted,
        )
        self._converted: tuple[Any, bytes] = (None, b"")

    def close(self) -> None:
        self.client.close()

    def models(self) -> dict[str, Any]:
        return checked(self.client.get("/api/models")).json()

    def runtime(self) -> dict[str, Any]:
        return checked(self.client.get("/api/model-runtime")).json()

    def model_map(self) -> dict[str, dict[str, Any]]:
        return {item["id"]: item for item in self.models().get("data", []) if isinstance(item, dict) and item.get("id")}

    def default_model(self, preferred: str) -> str:
        catalog = self.models()
        for item in catalog.get("data", []):
            if isinstance(item, dict) and item.get("id") == preferred and item.get("managed", True):
                return preferred
        return catalog.get("default") or preferred

    @staticmethod
    def model_is_exclusively_ready(runtime: dict[str, Any], model_id: str) -> bool:
        models = runtime.get("models") if isinstance(runtime.get("models"), dict) else {}
        status = models.get(model_id) if isinstance(models.get(model_id), dict) else {}
        if status.get("managed") is False or runtime.get("controlMode") == "api":
            # External endpoints do not share the controller's GPU lease.
            return bool(status.get("ready"))
        if not status.get("ready") or runtime.get("exclusivityViolation") is True:
            return False

        for key in ("runningModelIds", "readyModelIds"):
            model_ids = runtime.get(key)
            if isinstance(model_ids, list) and set(model_ids) != {model_id}:
                return False

        active_model_id = runtime.get("activeModelId")
        if active_model_id and active_model_id != model_id:
            return False
        return True

    def resolve_model(self, model_id: str, models: dict[str, dict[str, Any]] | None = None) -> str:
        """The ID in the catalog. IDs of external engines take precedence over old names."""
        models = self.model_map() if models is None else models
        target = MODEL_ALIASES.get(model_id)
        if model_id not in models and target in models and models[target].get("managed", True):
            return target
        if model_id not in models:
            raise ValueError(f"Unknown model: {model_id}. Available: {', '.join(models) or 'none'}")
        return model_id

    def ensure_model(self, model_id: str, *, deploy: bool = False, wait_seconds: float = 3600) -> dict[str, Any]:
        """Wait until the model can be used, and start it unless that is already happening."""
        deadline = time.monotonic() + wait_seconds
        requested = reached = False
        while True:
            try:
                runtime = self.runtime()
                reached = True
            except (httpx.TransportError, ServerError) as err:
                if not reached or (isinstance(err, ServerError) and err.status not in BUSY):
                    raise
                runtime = {}  # The server may restart while a model is loading.
            if self.model_is_exclusively_ready(runtime, model_id):
                return runtime
            status = (runtime.get("models") or {}).get(model_id) or {}
            operation = runtime.get("operation") or {}
            if status.get("managed") is False or runtime.get("controlMode") == "api":
                raise RuntimeError(f"{model_id} is unavailable. Check the external service and its credentials.")
            if requested and operation.get("state") in {"error", "ready"}:
                if operation.get("targetModelId") != model_id:
                    raise RuntimeError(f"Another model was started while {model_id} was loading")
                if operation["state"] == "error":
                    raise RuntimeError(operation.get("message") or f"Failed to start {model_id}")
            if runtime and not requested and operation.get("state") != "switching":
                missing = status.get("state") == "missing"
                if missing and not deploy:
                    raise RuntimeError(f"{model_id} is not deployed; rerun with --deploy or use the WebUI installer")
                try:
                    checked(self.client.post(f"/api/model-runtime/{'deploy' if missing else 'switch'}", json={"modelId": model_id}))
                    requested = True
                except ServerError as err:
                    if err.status not in BUSY:
                        raise
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out waiting for {model_id}")
            time.sleep(POLL_SECONDS)

    def convert_office(self, path: Path) -> bytes:
        """The document as PDF. Comparing models converts it only once."""
        stat = path.stat()
        key = (path.resolve(), stat.st_mtime_ns, stat.st_size)
        if self._converted[0] != key:
            with path.open("rb") as stream:
                response = self.client.post(
                    "/api/convert/to-pdf", files={"file": (path.name, stream, "application/octet-stream")},
                )
            self._converted = (key, checked(response).content)
        return self._converted[1]

    def parse(self, path: Path, model_id: str, *, deploy: bool = False, pages: str = "") -> dict[str, Any]:
        models = self.model_map()
        model_id = self.resolve_model(model_id, models)
        started = time.monotonic()
        self.ensure_model(model_id, deploy=deploy)
        ready = time.monotonic()
        suffix = path.suffix.lower()
        if suffix in OFFICE_EXTENSIONS:
            filename, content = f"{path.stem}.pdf", self.convert_office(path)
        else:
            filename, content = path.name, path.read_bytes()
        converted = time.monotonic()
        is_pdf = filename.lower().endswith(".pdf")
        fields = {
            "fileType": "0" if is_pdf else "1",
            "useLayoutDetection": "true",
            "useChartRecognition": "false",
            "useDocUnwarping": "false",
            "useDocOrientationClassify": "false",
            "useSealRecognition": "true",
            "formatBlockContent": "true",
            "showFormulaNumber": "true",
            "markdownIgnoreLabels": "[]",
            "modelId": model_id,
        }
        if model_id == "paddleocr-vl-1.8" and models[model_id].get("managed", True):
            fields["visualize"] = "false"
        if pages:
            fields["pages"] = pages
        for attempt in range(1, 4):
            sent = time.monotonic()
            response = self.client.post(
                "/api/parse", data=fields,
                files={"file": (filename, content, "application/pdf" if is_pdf else "application/octet-stream")},
            )
            if response.status_code not in {409, 429, 503} or attempt == 3:
                break
            # Somebody else selected another model, or the service restarted.
            time.sleep(POLL_SECONDS * attempt)
            self.ensure_model(model_id, deploy=deploy)
        result = checked(response).json()
        self.seconds = {
            "start": round(ready - started, 3), "convert": round(converted - ready, 3), "parse": round(time.monotonic() - sent, 3),
        }
        return result


def markdown_fragments(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        markdown = value.get("markdown")
        if isinstance(markdown, str) and markdown.strip():
            yield markdown.strip()
        elif isinstance(markdown, dict) and isinstance(markdown.get("text"), str) and markdown["text"].strip():
            yield markdown["text"].strip()
        for key, nested in value.items():
            if key != "markdown":
                yield from markdown_fragments(nested)
    elif isinstance(value, list):
        for item in value:
            yield from markdown_fragments(item)


def result_markdown(result: dict[str, Any]) -> str:
    top_level = result.get("markdown")
    if isinstance(top_level, str) and top_level.strip():
        return top_level.strip()
    if isinstance(top_level, dict):
        text = top_level.get("text")
        if isinstance(text, str) and text.strip():
            return text.strip()
    pages = result.get("layoutParsingResults")
    if isinstance(pages, list) and pages and all(isinstance(page, dict) for page in pages):
        # De-duplicate alternate representations of the same page only.
        return "\n\n".join(
            fragment for page in pages for fragment in dict.fromkeys(markdown_fragments(page))
        )

    seen: set[str] = set()
    fragments = []
    for fragment in markdown_fragments(result):
        if fragment not in seen:
            seen.add(fragment)
            fragments.append(fragment)
    return "\n\n".join(fragments)


def output_stem(path: Path, model_id: str) -> str:
    safe_model = "".join(char if char.isalnum() or char in "-_" else "-" for char in model_id)
    return f"{path.stem}.{safe_model}"


def result_images(value: Any) -> dict[str, str]:
    collected: dict[str, str] = {}
    if isinstance(value, dict):
        images = value.get("images")
        if isinstance(images, dict):
            for name, payload in images.items():
                if isinstance(name, str) and isinstance(payload, str):
                    collected.setdefault(name, payload)
        for key, nested in value.items():
            if key != "images":
                for name, payload in result_images(nested).items():
                    collected.setdefault(name, payload)
    elif isinstance(value, list):
        for item in value:
            for name, payload in result_images(item).items():
                collected.setdefault(name, payload)
    return collected


def safe_image_path(name: str) -> PurePosixPath:
    normalized = name.replace("\\", "/")
    raw_parts = normalized.split("/")
    path = PurePosixPath(normalized)
    if (
        not normalized
        or path.is_absolute()
        or any(part in {"", ".", ".."} or ":" in part for part in raw_parts)
    ):
        raise ValueError(f"Unsafe image path in OCR response: {name}")
    return path


def decode_image_payload(payload: str) -> bytes:
    encoded = payload.split(",", 1)[1] if payload.startswith("data:") and "," in payload else payload
    try:
        return base64.b64decode("".join(encoded.split()), validate=True)
    except (binascii.Error, ValueError) as err:
        raise ValueError("Invalid base64 image payload in OCR response") from err


def write_result_images(
    output_dir: Path, stem: str, result: dict[str, Any], markdown: str,
) -> tuple[str, list[str], list[str]]:
    """Write the images. Without one of them the recognized text is still worth keeping."""
    references, resources, warnings = {}, [], []
    for name, payload in result_images(result).items():
        if payload.startswith(("http://", "https://")):
            references[name] = payload
            warnings.append(f"Image not downloaded: {name}")
            continue
        try:
            relative = safe_image_path(name)
            data = decode_image_payload(payload)
        except ValueError as err:
            warnings.append(str(err))
            continue
        destination = output_dir.joinpath(f"{stem}.assets", *relative.parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        references[name] = PurePosixPath(f"{stem}.assets", *relative.parts).as_posix()
        resources.append(references[name])
    return rewrite_image_references(markdown, references), resources, warnings


class OutputState:
    """Which source file and model an output belongs to, kept in the output folder.

    Without it a second run would give the name of one document to another one
    of the same name, and could not tell finished files from new ones.
    """

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.path = folder / ".pandocr-state.json"
        self.claimed: dict[tuple[str, str], str] = {}
        self.loaded: tuple[Any, dict[str, dict[str, dict[str, Any]]]] = (None, {})

    def entries(self) -> dict[str, dict[str, dict[str, Any]]]:
        try:
            stat = self.path.stat()
            if self.loaded[0] != (stat.st_mtime_ns, stat.st_size):
                files = json.loads(self.path.read_text(encoding="utf-8"))["files"]
                self.loaded = ((stat.st_mtime_ns, stat.st_size), files)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError) as err:
            raise RuntimeError(f"Could not read {self.path} ({err}). If it is damaged, delete it to start again.") from err
        return self.loaded[1]

    def get(self, source: Path, model_id: str) -> dict[str, Any]:
        return self.entries().get(str(source.resolve()), {}).get(model_id, {})

    def update(self, source: Path, model_id: str, **values: Any) -> None:
        files = self.entries()
        files.setdefault(str(source.resolve()), {}).setdefault(model_id, {}).update(values)
        self.folder.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f"{self.path.name}.{os.getpid()}")
        temporary.write_text(json.dumps({"version": 1, "files": files}, ensure_ascii=False, indent=1), encoding="utf-8")
        temporary.replace(self.path)

    def stem(self, source: Path, model_id: str, wanted: str | None = None) -> str:
        """A name for the outputs that no other document or model uses. It stays the same."""
        owner = (str(source.resolve()), model_id)
        files = self.entries()
        own = self.claimed.get(owner) or files.get(owner[0], {}).get(model_id, {}).get("stem")
        if not own:
            taken = [entry.get("stem", "") for models in files.values() for entry in models.values()]
            used = {name.casefold() for name in [*taken, *self.claimed.values()]}
            wanted = wanted or output_stem(source, model_id)
            unique = f"{wanted}-{hashlib.sha256(owner[0].encode('utf-8')).hexdigest()[:8]}"
            names = chain([wanted, unique], (f"{unique}-{number}" for number in count(2)))
            own = self.claimed[owner] = next(name for name in names if name.casefold() not in used)
        return own


def fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def keep_edited_text(output_dir: Path, stem: str, written: str | None) -> str | None:
    """Set aside a text that is not the one this program wrote, such as a corrected one."""
    target = output_dir / f"{stem}.md"
    if not target.is_file() or fingerprint(target) == written:
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    copy = output_dir / f"{stem}.edited-{stamp}.md"
    shutil.copy2(target, copy)
    return copy.name


def remove_old_images(output_dir: Path, stem: str, previous: dict[str, Any], resources: list[str]) -> None:
    """Remove the images of the previous result that the new one does not contain."""
    folder = output_dir / f"{stem}.assets"
    for name in result_images(previous):
        with suppress(ValueError, OSError):
            path = folder.joinpath(*safe_image_path(name).parts)
            if path.relative_to(output_dir).as_posix() not in resources:
                path.unlink()
                for parent in path.parents:
                    if parent == output_dir:
                        break
                    parent.rmdir()  # Fails, and stops here, unless it is empty.


def _publish_files(staged: Path, output_dir: Path, names: list[str]) -> None:
    """Publish fully written files. Undo earlier replacements if a later one fails."""
    with ExitStack() as rollback:
        for index, name in enumerate(names):
            target = output_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            backup = staged / f".previous-{index}"
            if target.exists():
                shutil.copy2(target, backup)
            (staged / name).replace(target)
            if backup.exists():
                rollback.callback(backup.replace, target)
            else:
                rollback.callback(target.unlink, missing_ok=True)
        rollback.pop_all()


def _write_document(
    output_dir: Path, stem: str, markdown: str, data: dict | list, written: str | None = None,
) -> tuple[str, list[str], list[str]]:
    """Publish a text and its data together, and return the text, its images and warnings."""
    output_dir.mkdir(parents=True, exist_ok=True)
    previous: Any = None
    with suppress(OSError, ValueError):
        previous = json.loads((output_dir / f"{stem}.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(dir=output_dir, prefix=".pandocr-") as folder:
        staged = Path(folder)
        resources, warnings = [], []
        if isinstance(data, dict):
            markdown, resources, warnings = write_result_images(staged, stem, data, markdown)
        (staged / f"{stem}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        (staged / f"{stem}.md").write_text(markdown, encoding="utf-8")
        edited = keep_edited_text(output_dir, stem, written)
        try:
            _publish_files(staged, output_dir, [*resources, f"{stem}.json", f"{stem}.md"])
        except BaseException:
            if edited:  # The text itself is still in place.
                (output_dir / edited).unlink(missing_ok=True)
            raise
    if edited:
        warnings.append(f"The previous text was changed after it was written. It is kept as {edited}")
    elif isinstance(previous, dict):
        remove_old_images(output_dir, stem, previous, resources)
    return markdown, resources, warnings


def write_result(
    state: OutputState, path: Path, model_id: str, result: dict[str, Any], elapsed: float, seconds: dict[str, float] | None = None,
    pages: str = "",
) -> dict[str, Any]:
    # Some pages are written next to the whole document, not in its place.
    selection = re.sub(r"[^0-9-]+", "_", pages).strip("_")
    version = f"{model_id} pages {selection}" if selection else model_id
    stem = state.stem(path, version, f"{output_stem(path, model_id)}.p{selection}" if selection else None)
    output_dir = state.folder
    markdown, resources, warnings = _write_document(
        output_dir, stem, result_markdown(result), result, state.get(path, version).get("text"))
    state.update(path, version, stem=stem, text=fingerprint(output_dir / f"{stem}.md"))
    seconds = seconds or {}
    return {
        "status": "success",
        "file": str(path),
        "model": model_id,
        "elapsedSeconds": round(elapsed, 3),
        "startSeconds": seconds.get("start"),
        "convertSeconds": seconds.get("convert"),
        "parseSeconds": seconds.get("parse"),
        "outputCharacters": len(markdown),
        "markdown": f"{stem}.md",
        "json": f"{stem}.json",
        "resources": resources,
        **({"warnings": [*result.get("warnings", []), *warnings]} if warnings or result.get("warnings") else {}),
    }


def failure(path: Path, model_id: str, elapsed: float, err: BaseException) -> dict[str, Any]:
    return {
        "status": "error", "file": str(path), "model": model_id, "elapsedSeconds": round(elapsed, 3),
        "outputCharacters": 0, "markdown": None, "json": None, "resources": [], "error": str(err) or type(err).__name__,
    }


def print_json(value: Any, indent: int | None = None) -> None:
    """Print JSON that the console can show. A file name must not turn a success into an error."""
    text = json.dumps(value, ensure_ascii=False, indent=indent)
    try:
        text.encode(sys.stdout.encoding or "utf-8")
    except UnicodeEncodeError:
        text = json.dumps(value, indent=indent)
    print(text, flush=True)


CLIENT_ERRORS = (httpx.HTTPError, OSError, RuntimeError, ValueError)


def parse_files(
    client: PandOCRClient, paths: list[Path], model_id: str, output_dir: Path, deploy: bool, *, fail_fast: bool = False,
    pages: str = "",
) -> list[dict[str, Any]]:
    """Parse every file. One that cannot be read does not stop the others."""
    summaries = []
    state = OutputState(output_dir)
    for path in paths:
        started = time.monotonic()
        try:
            result = client.parse(path, model_id, deploy=deploy, pages=pages)
            summary = write_result(state, path, model_id, result, time.monotonic() - started, client.seconds, pages)
        except CLIENT_ERRORS as err:
            summary = failure(path, model_id, time.monotonic() - started, err)
        summaries.append(summary)
        print_json(summary)
        if summary["status"] == "error":
            print(f"Failed: {path}: {summary['error']}", file=sys.stderr)
            if fail_fast:
                break
    skipped = len(paths) - len(summaries)
    if skipped:
        print(f"{skipped} more file(s) not parsed", file=sys.stderr)
    return summaries


def compare_file(client: PandOCRClient, path: Path, model_ids: list[str], output_dir: Path, deploy: bool) -> list[dict[str, Any]]:
    summaries = []
    state = OutputState(output_dir)
    report_id = "comparison report"
    report_stem = state.stem(path, report_id, f"{path.stem}.comparison")
    for model_id in model_ids:
        started = time.monotonic()
        try:
            result = client.parse(path, model_id, deploy=deploy)
            summary = write_result(state, path, model_id, result, time.monotonic() - started, client.seconds)
        except CLIENT_ERRORS as err:
            summary = failure(path, model_id, time.monotonic() - started, err)
        summaries.append(summary)
        print_json(summary)

    def duration(value: float | None) -> str:
        return "-" if value is None else f"{value}s"

    report = [
        "# PaddleOCR Local comparison",
        "",
        f"- Source: {path.name}",
        f"- Generated: {datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}",
        "",
        "Parse time is the recognition request alone. Starting the model is listed separately.",
        "",
        "| Model | Status | Parse time | Model start | Output characters | Markdown | JSON |",
        "| --- | --- | ---: | ---: | ---: | --- | --- |",
    ]
    for item in summaries:
        markdown_link = f"[{item['markdown']}]({item['markdown']})" if item["markdown"] else "-"
        json_link = f"[{item['json']}]({item['json']})" if item["json"] else "-"
        report.append(
            f"| {item['model']} | {item['status']} | {duration(item.get('parseSeconds'))} | "
            f"{duration(item.get('startSeconds'))} | {item['outputCharacters']} | {markdown_link} | {json_link} |"
        )
    for item in summaries:
        if item.get("error"):
            report.extend(["", f"> {item['model']}: {item['error']}"])
    _write_document(output_dir, report_stem, "\n".join(report), summaries, state.get(path, report_id).get("text"))
    state.update(path, report_id, stem=report_stem, text=fingerprint(output_dir / f"{report_stem}.md"))
    return summaries


def discover_files(folder: Path, recursive: bool) -> list[Path]:
    """Documents in the folder, without hidden files and the lock files of Office."""
    return sorted(
        path for path in (folder.rglob("*") if recursive else folder.glob("*"))
        if path.suffix.lower() in SUPPORTED_EXTENSIONS and path.is_file() and not path.name.startswith("~$")
        and not any(part.startswith(".") for part in path.relative_to(folder).parts)
    )


def watch_folder(
    client: PandOCRClient, folder: Path, model_id: str | None, output_dir: Path, deploy: bool, recursive: bool,
    once: bool, interval: float, force: bool = False,
) -> int:
    """Parse files that are new or changed since the last run, whenever that was."""
    state = OutputState(output_dir)
    interval = max(interval, 0.5)
    # Files to try again: their size and time, attempts, next attempt, and a result that could not be written.
    waiting: dict[Path, tuple[list[int], int, float, tuple | None]] = {}
    finished: set[tuple[Path, int, int]] = set()  # In this run, for --force.
    output_root = output_dir.resolve()
    nested_output = output_root.is_relative_to(folder.resolve()) and output_root != folder.resolve()
    resolved = None
    while True:
        failures = 0
        try:
            resolved = resolved or (client.resolve_model(model_id) if model_id else client.default_model("pp-ocrv6"))
            files = discover_files(folder, recursive)
        except CLIENT_ERRORS as err:
            if isinstance(err, ValueError) or getattr(err, "status", 0) == 401:
                raise  # Waiting does not help against a wrong model name or token.
            failures, files = 1, []
            print(f"Failed: {err}", file=sys.stderr)
        for path in files:
            source = path.resolve()
            if source.is_relative_to(output_root):
                relative = source.relative_to(output_root)
                if nested_output or (len(relative.parts) > 1 and relative.parts[0].endswith(".assets")):
                    continue
            signature, attempts, result = [], 0, None
            started = time.monotonic()
            try:
                stat = path.stat()
                signature = [stat.st_mtime_ns, stat.st_size]
                if force:
                    known = {"seen": signature} if (source, *signature) in finished else {}
                else:
                    known = state.get(source, resolved)
                if known.get("seen") == signature and (
                        force or known.get("error") or (output_dir / f"{known.get('stem')}.md").is_file()):
                    continue
                failed, attempts, next_attempt, result = waiting.get(source, (signature, 0, 0, None))
                if failed != signature:
                    attempts, next_attempt, result = 0, 0, None
                if attempts and time.monotonic() < next_attempt:
                    continue
                result = result or (client.parse(path, resolved, deploy=deploy), time.monotonic() - started, client.seconds)
                summary = write_result(state, path, resolved, *result)
                state.update(source, resolved, seen=signature, error=None)
                waiting.pop(source, None)
                finished.add((source, *signature))
                print_json(summary)
            except Exception as err:  # keep watching after one bad file
                failures += 1
                print(f"Failed: {path}: {err}", file=sys.stderr)
                if isinstance(err, ServerError) and err.status in UNUSABLE_FILE:
                    # Trying the same content again cannot help.
                    state.update(source, resolved, seen=signature, error=str(err))
                    finished.add((source, *signature))
                else:
                    delay = min(interval * 2 ** attempts, 600)
                    waiting[source] = (signature, attempts + 1, time.monotonic() + delay, result)
        if once:
            return 1 if failures else 0
        time.sleep(interval)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pandocr", description="PaddleOCR Local CLI")
    parser.add_argument("--url", default=os.getenv("PANDOCR_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--token", default=os.getenv("PANDOCR_API_TOKEN"))
    parser.add_argument("--proxy", default=os.getenv("PANDOCR_PROXY"),
                        help="Proxy to the server. The proxy of the system is not used")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("doctor", help="Print server, model, and runtime information")

    parse_parser = subparsers.add_parser("parse", help="Parse one or more files")
    parse_parser.add_argument("paths", nargs="+", type=Path)
    parse_parser.add_argument("--model", help="Model ID (managed PaddleOCR-VL 1.8 if available, else server default)")
    parse_parser.add_argument("--output", type=Path, default=Path("output/cli"))
    parse_parser.add_argument("--deploy", action="store_true")
    parse_parser.add_argument("--pages", default="", help="Only these pages of a PDF or Office file, for example 1-3,8,20-")
    parse_parser.add_argument("--fail-fast", action="store_true", help="Stop at the first file that fails")

    compare_parser = subparsers.add_parser("compare", help="Run one file through multiple models")
    compare_parser.add_argument("path", type=Path)
    compare_parser.add_argument("--models", required=True, help="Comma-separated model ids")
    compare_parser.add_argument("--output", type=Path, default=Path("output/compare"))
    compare_parser.add_argument("--deploy", action="store_true")

    watch_parser = subparsers.add_parser("watch", help="Parse new or changed files in a folder")
    watch_parser.add_argument("folder", type=Path)
    watch_parser.add_argument("--model", help="Model ID (managed PP-OCRv6 if available, else server default)")
    watch_parser.add_argument("--output", type=Path, default=Path("output/watch"))
    watch_parser.add_argument("--deploy", action="store_true")
    watch_parser.add_argument("--recursive", action="store_true")
    watch_parser.add_argument("--once", action="store_true", help="Parse what is new or changed since the last run, then stop")
    watch_parser.add_argument("--force", action="store_true", help="Parse files again that are already done")
    watch_parser.add_argument("--interval", type=float, default=3.0)
    return parser


def validate_paths(paths: Iterable[Path]) -> None:
    for path in paths:
        if not path.is_file():
            raise FileNotFoundError(path)
        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            raise ValueError(f"Unsupported file type: {path}")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    client = None
    try:
        client = PandOCRClient(args.url, args.token, proxy=args.proxy)
        if args.command == "doctor":
            print_json({"models": client.models(), "runtime": client.runtime()}, indent=2)
        elif args.command == "parse":
            validate_paths(args.paths)
            model_id = args.model or client.default_model("paddleocr-vl-1.8")
            model_id = client.resolve_model(model_id)
            client.ensure_model(model_id, deploy=args.deploy)
            summaries = parse_files(client, args.paths, model_id, args.output, args.deploy, fail_fast=args.fail_fast,
                                    pages=args.pages)
            return int(any(item["status"] == "error" for item in summaries))
        elif args.command == "compare":
            validate_paths([args.path])
            model_ids = [item.strip() for item in args.models.split(",") if item.strip()]
            if len(model_ids) < 2:
                raise ValueError("compare requires at least two model ids")
            if len(set(model_ids)) != len(model_ids):
                raise ValueError("compare model ids must be unique")
            resolved = [client.resolve_model(model_id) for model_id in model_ids]
            if len(set(resolved)) != len(resolved):
                raise ValueError(f"{', '.join(model_ids)} are names of the same model: {', '.join(dict.fromkeys(resolved))}")
            summaries = compare_file(client, args.path, resolved, args.output, args.deploy)
            if any(item["status"] == "error" for item in summaries):
                return 1
        elif args.command == "watch":
            if not args.folder.is_dir():
                raise NotADirectoryError(args.folder)
            return watch_folder(client, args.folder, args.model, args.output, args.deploy, args.recursive,
                                args.once, args.interval, args.force)
        return 0
    except (*CLIENT_ERRORS, httpx.InvalidURL) as err:
        print(f"pandocr: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        if client:
            client.close()


if __name__ == "__main__":
    raise SystemExit(main())
