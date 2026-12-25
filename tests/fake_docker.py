"""A Docker daemon in memory, at the level of server.docker_api_request().

It keeps images, containers and networks, so that tests can describe a machine
and check what is on it afterwards instead of the order of internal calls.
"""

import io
import json
import re
import tarfile
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

GIB = 1024
NETWORK = "demo_paddleocr-network"


def reply(status=200, payload=None, content=None, text=None):
    request = httpx.Request("GET", "http://docker/")
    if payload is not None:
        return httpx.Response(status, json=payload, request=request)
    if content is not None:
        return httpx.Response(status, content=content, request=request)
    return httpx.Response(status, text=text or "", request=request)


def archive(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"app/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class FakeDocker:
    def __init__(self, server):
        self.server = server
        self.images, self.containers, self.calls, self.builds = {}, {}, [], []
        self.gpu = {"name": "RTX Test", "total": 24 * GIB, "capability": "8.9", "driver": "580.65"}
        self.gpus = None  # Lines of nvidia-smi, if more than the selected GPU is visible.
        self.model_memory = 10 * GIB  # What every running GPU container occupies.
        self.broken = set()  # Containers that exit right after they were started.
        self.unstoppable = set()  # Containers that keep running when they are stopped.
        self.occupied = 0  # GPU memory another program uses.
        self.unreachable = set()  # Images that cannot be pulled or built.
        self.serial = 0
        self.add_container("pandocr-web", image="pandocr-web:latest", running=True, labels={
            "com.docker.compose.project": "demo", "com.docker.compose.project.working_dir": "D:\\demo",
            "com.docker.compose.config-hash": "web",
        })

    # --- describing the machine -------------------------------------------------
    def add_image(self, name, files=None, labels=None, history=(), layers=5):
        self.serial += 1
        image = {
            "Id": f"sha256:{self.serial:064x}", "Config": {"Labels": labels or {}},
            "RootFS": {"Layers": ["layer"] * layers}, "files": files or {},
            "history": [{"CreatedBy": command} for command in history],
        }
        self.images[name] = self.images[image["Id"]] = image
        return image

    def add_current_image(self, service):
        """An image as this version of the project builds it."""
        server = self.server
        if server.image_is_published(service):
            return self.add_image(server.docker_image_name_for(service))
        return self.add_image(
            server.docker_image_name_for(service), files=server.image_source_files(service),
            labels={server.IMAGE_ARGS_LABEL: server.image_args_label(service)},
        )

    def add_container(self, name, image, running=False, labels=None, env=(), network=NETWORK, gpu="0"):
        self.serial += 1
        host = {"DeviceRequests": [{"DeviceIDs": [gpu]}]} if name != "pandocr-web" else {}
        self.containers[name] = {
            "Id": f"{self.serial:064x}", "Name": f"/{name}", "Image": self.images.get(image, {}).get("Id", ""),
            "Config": {"Image": image, "Labels": labels or {}, "Env": list(env)}, "HostConfig": host, "Mounts": [],
            "State": {"Running": running, "Status": "running" if running else "created", "ExitCode": 0},
            "NetworkSettings": {"Networks": {network: {"NetworkID": f"id-of-{network}"}}}, "RestartCount": 0,
        }
        return self.containers[name]

    async def deploy(self, model_id, running=False):
        """Install a model the way the controller does."""
        for service in self.server.services_for_model_deploy(model_id):
            self.add_current_image(service)
            await self.server.ensure_runtime_service_created(service)
            if running:
                self.start(service)

    # --- state ----------------------------------------------------------------------
    def running(self):
        return {name for name, item in self.containers.items() if item["State"]["Running"]} - {"pandocr-web"}

    def called(self, pattern):
        return [call for call in self.calls if re.search(pattern, call)]

    def start(self, name):
        state = self.containers[name]["State"]
        if name in self.broken:
            state.update(Running=False, Status="exited", ExitCode=1)
        else:
            state.update(Running=True, Status="running", Health={"Status": "healthy"})

    async def health(self, url):
        for model_id, config in self.server.MODEL_RUNTIME_CONFIG.items():
            if config["health_url"] == url:
                ok = set(config["containers"]) <= self.running()
                return ok, {"sglang": {"ready": "unlimited-ocr-sglang" in self.running()}} if ok else {}
        return "unlimited-ocr-api" in self.running(), {}

    def nvidia_smi(self):
        if self.gpus:
            return "\n".join(self.gpus)
        used = self.occupied + self.model_memory * bool(self.running())
        gpu = self.gpu
        return f"0, GPU-1, {gpu['name']}, {gpu['total']}, {gpu['total'] - used}, {gpu['capability']}, {gpu['driver']}"

    # --- the API ----------------------------------------------------------------------
    async def request(self, method, path, *, timeout=30, on_event=None, json=None, content=None, headers=None):
        url = urlsplit(path)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        parts = url.path.strip("/").split("/")
        self.calls.append(f"{method} {unquote(path)}")
        if parts[0] == "build":
            return self.build(query, content, on_event)
        if parts[:2] == ["images", "create"]:
            return self.pull(query, on_event)
        if parts[0] == "images":
            image = self.images.get(unquote(parts[1]))
            if not image:
                return reply(404, {"message": "No such image"})
            return reply(payload=image["history"] if parts[2] == "history" else {k: image[k] for k in ("Id", "Config", "RootFS")})
        if parts[:2] == ["containers", "create"]:
            return self.create(query.get("name"), json)
        return self.container(method, unquote(parts[1]), parts[2] if len(parts) > 2 else "")

    def create(self, name, payload):
        name = name or f"unnamed-{self.serial}"
        if name in self.containers:
            return reply(409, {"message": f"The container name {name} is already in use"})
        container = self.add_container(name, payload["Image"], labels=payload.get("Labels"), env=payload.get("Env") or ())
        container["HostConfig"] = payload.get("HostConfig") or {}
        if name.startswith("unnamed"):
            self.containers[container["Id"]] = container
        return reply(201, {"Id": container["Id"]})

    def container(self, method, name, action):
        container = self.containers.get(name)
        if not container:
            return reply(404, {"message": "No such container"})
        if method == "DELETE":
            if container["State"]["Running"]:
                return reply(409, {"message": "container is running"})
            self.containers = {key: item for key, item in self.containers.items() if item is not container}
            return reply(204)
        if action == "json":
            return reply(payload=container)
        if action == "archive":
            files = self.images[container["Config"]["Image"]]["files"]
            return reply(content=archive(files)) if files else reply(404, {"message": "no such path"})
        if action == "start":
            if not name.startswith("pandocr-gpu-preflight"):
                self.start(name)
            return reply(204)
        if action == "stop" and name in self.unstoppable:
            return reply(500, {"message": "cannot stop"})
        if action == "stop":
            container["State"].update(Running=False, Status="exited", Health={})
            return reply(204)
        if action == "wait":
            return reply(payload={"StatusCode": 0})
        if action == "logs":
            return reply(text=self.nvidia_smi() if name.startswith("pandocr-gpu-preflight") else f"log of {name}")
        raise AssertionError(f"unexpected {method} {name} {action}")

    def stream(self, on_event, *events):
        for event in events:
            on_event(json.dumps(event))
        return reply(text="\n".join(json.dumps(event) for event in events))

    def pull(self, query, on_event):
        separator = "" if "@" in query["fromImage"] else f":{query['tag']}"
        name = query["fromImage"] + separator
        if name in self.unreachable:
            return self.stream(on_event, {"status": "Pulling"}, {"error": "connection refused"})
        self.add_image(name)
        return self.stream(
            on_event, {"id": "a", "status": "Downloading", "progressDetail": {"current": 2**30, "total": 2**31}},
        )

    def build(self, query, content, on_event):
        if query["t"] in self.unreachable:
            return self.stream(on_event, {"stream": "Step 1"}, {"errorDetail": {"message": "could not resolve host"}})
        with tarfile.open(fileobj=io.BytesIO(content)) as tar:
            files = {member.name: tar.extractfile(member).read() for member in tar.getmembers()}
        recipe = files["Dockerfile"].decode()
        labels = json.loads(query.get("labels", "{}"))
        layers = 5
        if match := re.match(r"FROM (sha256:\w+)\nLABEL ([\w.-]+)=(.*)\n", recipe):
            base = self.images[match[1]]
            files = {**base["files"], **files}
            labels = {match[2]: json.loads(match[3])}
            layers = len(base["RootFS"]["Layers"]) + 1
        self.builds.append(recipe)
        self.add_image(query["t"], files=files, labels=labels, layers=layers)
        return self.stream(on_event, {"stream": "Successfully built"})
