"""What the controller does to a machine, checked against a Docker daemon in memory."""

import asyncio
import importlib
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import HTTPException

from fake_docker import GIB, FakeDocker, reply

VL, OCR, OVIS, NAVI, UNLIMITED, HPD = "paddleocr-vl-1.8", "pp-ocrv6", "ovisocr2", "navidc-ocr", "unlimited-ocr", "hpd-parsing"
ALL_MODELS = [VL, OCR, UNLIMITED, OVIS, HPD, NAVI]
VL_CONTAINERS = {"paddleocr-vlm-server", "paddleocr-vl-api"}


@pytest.fixture
def server():
    return importlib.import_module("server")


@pytest.fixture
def docker(server, tmp_path):
    fake = FakeDocker(server)
    configs = {model_id: config for model_id, config in server.MODEL_RUNTIME_CONFIG.items()}
    groups = server.MODEL_RUNTIME_CONTAINER_GROUPS
    for model_id in ALL_MODELS:
        configs.setdefault(model_id, {
            "health_url": f"http://{model_id}/health", "gpu_memory": {"minimum_mib": 4096, "minimum_free_mib": 4096},
            "containers": [name for name in groups[model_id]["containers"] if name != "unlimited-ocr-sglang"],
            "start_order": [name for name in groups[model_id]["start_order"] if name != "unlimited-ocr-sglang"],
            "stop_order": groups[model_id]["stop_order"],
        })
    replaced = {
        "docker_api_request": fake.request, "fetch_http_health": fake.health,
        "call_unlimited_ocr_adapter_control": AsyncMock(return_value={}),
        "model_control_available": lambda: True, "save_runtime_settings": lambda settings: None,
        "MODEL_RUNTIME_CONFIG": configs, "MODEL_CATALOG_IDS": list(configs), "PANDOCR_GPU_DEVICE_ID": "0",
        "GPU_RELEASE_SAMPLE_INTERVAL_SECONDS": 0, "model_runtime_lock": asyncio.Lock(), "gpu_probe_lock": asyncio.Lock(),
        "model_runtime_task": None, "ocr_active_count": 0, "unlimited_ocr_runtime_backend": "transformers",
        "gpu_preflight_cache": {"updated_at": 0.0, "data": None, "seen": None}, "MODEL_CONTROL_MODE": "docker",
        "model_runtime_operation": {"targetModelId": VL, "state": "idle", "message": "", "warning": None},
    }
    real_sleep = asyncio.sleep
    with patch.multiple(server, **replaced), patch.object(server.asyncio, "sleep", lambda _: real_sleep(0)):
        yield fake


def run(coroutine):
    return asyncio.run(coroutine)


def operation(server):
    return server.model_runtime_operation


# --- switching ---------------------------------------------------------------------


def test_a_switch_leaves_only_the_new_model_running(server, docker):
    async def scenario():
        await docker.deploy(VL, running=True)
        await docker.deploy(OCR)
        assert docker.running() == VL_CONTAINERS
        assert await server.activate_model_runtime(OCR)

    run(scenario())
    assert docker.running() == {"paddleocr-ocr-api"}
    assert operation(server)["state"] == "ready" and not operation(server)["warning"]
    assert not [name for name in docker.containers if name.startswith("pandocr-gpu-preflight")]


def test_switching_to_the_running_model_does_not_restart_it(server, docker):
    async def scenario():
        await docker.deploy(OCR, running=True)
        docker.calls.clear()
        assert await server.activate_model_runtime(OCR)

    run(scenario())
    assert docker.running() == {"paddleocr-ocr-api"}
    assert not docker.called(r"paddleocr-ocr-api/(start|stop)")


@pytest.mark.parametrize("problem, message", [
    ("not deployed", "not deployed yet"),
    ("small GPU", "needs"),
    ("no image", "could not resolve host"),
])
def test_what_can_be_checked_first_never_stops_the_running_model(server, docker, problem, message):
    async def scenario():
        await docker.deploy(OCR, running=True)
        if problem == "small GPU":
            await docker.deploy(VL)
            docker.gpu["total"] = 8 * GIB
        if problem == "no image":
            docker.unreachable.add(server.docker_image_name_for("navidc-ocr-api"))
        docker.calls.clear()
        target = VL if problem == "small GPU" else NAVI
        assert not await server.activate_model_runtime(target, deploy=problem == "no image")

    run(scenario())
    assert docker.running() == {"paddleocr-ocr-api"}
    assert not docker.called("paddleocr-ocr-api/stop")
    assert operation(server)["state"] == "error" and message in operation(server)["message"]


def test_a_failed_start_brings_the_previous_model_back(server, docker):
    async def scenario():
        await docker.deploy(OCR, running=True)
        await docker.deploy(VL)
        docker.broken.add("paddleocr-vlm-server")
        assert not await server.activate_model_runtime(VL)

    run(scenario())
    assert docker.running() == {"paddleocr-ocr-api"}
    message = operation(server)["message"]
    assert "paddleocr-vlm-server stopped while starting (exit code 1)" in message
    assert "pp-ocrv6 is running again" in message
    assert "log of paddleocr-vlm-server" in str(operation(server)["diagnostics"])


def test_when_neither_model_starts_nothing_keeps_the_gpu(server, docker):
    async def scenario():
        await docker.deploy(OCR, running=True)
        await docker.deploy(VL)
        docker.broken |= {"paddleocr-vlm-server", "paddleocr-ocr-api"}
        assert not await server.activate_model_runtime(VL)

    run(scenario())
    assert docker.running() == set()
    assert "pp-ocrv6 could not be started again" in operation(server)["message"]


def test_nothing_starts_while_the_gpu_memory_is_not_released(server, docker):
    async def scenario():
        await docker.deploy(VL)
        docker.occupied = 23 * GIB
        with patch.object(server, "GPU_RELEASE_TIMEOUT", 0.05):
            assert not await server.activate_model_runtime(VL)

    run(scenario())
    assert not docker.called(r"paddleocr-vlm-server/start")
    assert "GPU" in operation(server)["message"]


def test_nothing_starts_beside_a_model_that_does_not_stop(server, docker):
    async def scenario():
        await docker.deploy(OCR, running=True)
        await docker.deploy(VL)
        docker.unstoppable.add("paddleocr-ocr-api")
        assert not await server.activate_model_runtime(VL)

    run(scenario())
    assert not docker.called(r"paddleocr-vlm-server/start")
    assert "Failed to stop" in operation(server)["message"]


def test_two_running_models_are_reduced_to_the_requested_one(server, docker):
    async def scenario():
        await docker.deploy(OCR, running=True)
        await docker.deploy(VL, running=True)
        assert (await server.runtime_exclusivity_snapshot())["exclusivityViolation"]
        assert await server.activate_model_runtime(VL)

    run(scenario())
    assert docker.running() == VL_CONTAINERS


def test_a_failed_backend_change_returns_to_the_old_backend(server, docker):
    async def scenario():
        await docker.deploy(UNLIMITED, running=True)
        docker.broken.add("unlimited-ocr-sglang")
        with patch.object(docker, "health", AsyncMock(side_effect=lambda url: (
            "unlimited-ocr-api" in docker.running(), {"transformers": {"preloadEnabled": True, "modelLoaded": True}, "sglang": {}},
        ))), patch.object(server, "fetch_http_health", lambda url: docker.health(url)):
            assert not await server.activate_model_runtime(UNLIMITED, backend="sglang", deploy=True)

    run(scenario())
    assert server.unlimited_ocr_runtime_backend == "transformers"
    assert docker.running() == {"unlimited-ocr-api"}
    assert "UNLIMITED_OCR_BACKEND=transformers" in docker.containers["unlimited-ocr-api"]["Config"]["Env"]


@pytest.mark.parametrize("busy", ["ocr", "lease", "switch"])
def test_a_busy_runtime_answers_at_once(server, docker, busy):
    async def scenario():
        if busy == "ocr":
            server.ocr_active_count = 1
        if busy == "switch":
            await server.model_runtime_lock.acquire()
            server.model_runtime_task = asyncio.get_running_loop().create_future()
        leases = {"one": {"modelId": OCR}} if busy == "lease" else {}
        with patch.object(server, "controller_ocr_lease_count", lambda: len(leases)):
            for request in (server.schedule_model_runtime_activation(VL), server.schedule_model_runtime_deploy(VL)):
                with pytest.raises(HTTPException) as error:
                    await asyncio.wait_for(request, 1)
                assert error.value.status_code == 409

    run(scenario())


@pytest.mark.parametrize("request_it, status", [
    (lambda server: server.schedule_model_runtime_activation("unknown"), 400),
    (lambda server: server.schedule_unlimited_ocr_backend_activation("unknown"), 400),
])
def test_unknown_names_are_refused(server, docker, request_it, status):
    with patch.object(server, "ENABLE_UNLIMITED_OCR", True), pytest.raises(HTTPException) as error:
        run(request_it(server))
    assert error.value.status_code == status


def test_without_docker_nothing_is_switched(server, docker):
    with patch.object(server, "model_control_available", lambda: False):
        with pytest.raises(HTTPException) as error:
            run(server.schedule_model_runtime_activation(OCR))
        assert error.value.status_code == 503
        with pytest.raises(RuntimeError, match="not available"):
            run(server.activate_model_runtime(OCR))
    with pytest.raises(ValueError, match="Unknown model"):
        run(server.activate_model_runtime("unknown"))
    with patch.object(server, "ENABLE_UNLIMITED_OCR", False), pytest.raises(HTTPException) as error:
        run(server.schedule_unlimited_ocr_backend_activation("sglang"))
    assert error.value.status_code == 404


@pytest.mark.parametrize("running", [True, False])
def test_a_backend_is_applied_now_or_with_the_next_start(server, docker, running):
    async def scenario():
        await docker.deploy(UNLIMITED, running=running)
        docker.add_current_image("unlimited-ocr-sglang")
        server.model_runtime_task = None
        with (
            patch.object(server, "ENABLE_UNLIMITED_OCR", True), patch.object(server, "save_runtime_settings") as saved,
            patch.object(server, "UNLIMITED_OCR_SUPPORTED_BACKENDS", {"transformers", "sglang"}),
        ):
            await server.schedule_unlimited_ocr_backend_activation("sglang")
            if running:
                assert await server.model_runtime_task
            saved.assert_called_once_with({"unlimitedOcrBackend": "sglang"})
        assert server.unlimited_ocr_runtime_backend == "sglang"

    run(scenario())
    assert docker.running() == ({"unlimited-ocr-api", "unlimited-ocr-sglang"} if running else set())


# --- containers ----------------------------------------------------------------------


def env_of(container):
    return dict(item.split("=", 1) for item in container["Config"]["Env"])


def test_new_containers_belong_to_compose_and_drop_privileges(server, docker):
    run(docker.deploy(HPD))
    model, adapter = docker.containers["hpd-parsing-server"], docker.containers["hpd-parsing-api"]
    assert model["Config"]["Labels"]["com.docker.compose.project"] == "demo"
    assert model["Config"]["Labels"]["com.docker.compose.service"] == "hpd-parsing-server"
    # Compose leaves a container without a hash behind on "down" and does not show it in "ps".
    assert model["Config"]["Labels"]["com.docker.compose.config-hash"] == "pandocr"
    assert all(bind.startswith("D:/demo/") for bind in model["HostConfig"]["Binds"])
    for container in (model, adapter):
        assert container["HostConfig"]["CapDrop"] == ["ALL"]
        assert container["HostConfig"]["SecurityOpt"] == ["no-new-privileges:true"]
        assert container["HostConfig"]["LogConfig"]["Config"]["max-size"]
    assert model["HostConfig"]["DeviceRequests"] and "DeviceRequests" not in adapter["HostConfig"]


@pytest.mark.parametrize("change", ["settings", "image", "network", "gpu", "nothing"])
def test_a_container_of_ours_is_replaced_exactly_when_it_is_outdated(server, docker, change):
    async def scenario():
        await docker.deploy(OCR)
        before = docker.containers["paddleocr-ocr-api"]["Id"]
        if change == "settings":
            server.PPOCR_V6_API_PORT = "9999"
        if change == "image":
            docker.add_current_image("paddleocr-ocr-api")
        if change == "network":
            docker.containers["pandocr-web"]["NetworkSettings"]["Networks"] = {
                "demo_paddleocr-network": {"NetworkID": "another"}}
        if change == "gpu":
            server.PANDOCR_GPU_DEVICE_ID = "1"
        await server.ensure_runtime_service_created("paddleocr-ocr-api")
        assert (docker.containers["paddleocr-ocr-api"]["Id"] != before) == (change != "nothing")

    with patch.object(server, "PPOCR_V6_API_PORT", server.PPOCR_V6_API_PORT):
        run(scenario())
    removed = docker.called(r"^DELETE /containers/paddleocr")
    assert all(call.endswith("?v=0") for call in removed) and len(removed) == (change != "nothing")


@pytest.mark.parametrize("model_id, service, image", [
    (OVIS, "ovisocr2-api", "pandocr-ovisocr2:latest"),
    (UNLIMITED, "unlimited-ocr-api", "pandocr-unlimited-ocr:latest"),
    (VL, "paddleocr-vl-api", "registry/paddleocr-vl:3.7"),
])
def test_containers_of_an_earlier_model_generation_are_replaced(server, docker, model_id, service, image):
    async def scenario():
        await docker.deploy(model_id)
        docker.add_image(image)
        old = docker.add_container(service, image, running=True, labels={"com.docker.compose.config-hash": "abc"})
        await server.ensure_runtime_service_created(service)
        assert docker.containers[service] is not old
        assert docker.containers[service]["Config"]["Image"] == server.docker_image_name_for(service)
        assert docker.containers[service]["HostConfig"]["Binds"]

    run(scenario())
    assert docker.called(rf"^DELETE /containers/{service}\?v=0$")


def test_a_compose_container_keeps_its_own_settings_but_says_so(server, docker):
    async def scenario():
        docker.add_current_image("ovisocr2-api")
        container = docker.add_container(
            "ovisocr2-api", server.docker_image_name_for("ovisocr2-api"),
            labels={"com.docker.compose.config-hash": "abc"}, env=["OVISOCR2_MAX_TOKENS=99", "CUDA_VISIBLE_DEVICES=0"],
        )
        await server.ensure_runtime_service_created("ovisocr2-api")
        assert docker.containers["ovisocr2-api"] is container
        assert "OVISOCR2_MAX_TOKENS" in operation(server)["warning"]
        container["HostConfig"]["DeviceRequests"][0]["DeviceIDs"] = ["7"]
        await server.ensure_runtime_service_created("ovisocr2-api")
        assert docker.containers["ovisocr2-api"] is not container

    run(scenario())


def test_all_gpus_visible_as_on_wsl_selects_the_configured_one(server, docker):
    docker.gpus = [
        "0, GPU-a, Small, 8192, 8000, 8.6, 580.1",
        "1, GPU-b, Large, 24576, 24000, 8.9, 580.1",
    ]
    server.PANDOCR_GPU_DEVICE_ID = "GPU-b"
    run(docker.deploy(OCR))
    env = env_of(docker.containers["paddleocr-ocr-api"])
    assert env["CUDA_VISIBLE_DEVICES"] == "1" and env["CUDA_DEVICE_ORDER"] == "PCI_BUS_ID"
    assert server.gpu_preflight_cache["data"]["gpus"][0]["name"] == "Large"


# --- images ----------------------------------------------------------------------------


def image_of(docker, server, service):
    return docker.images[server.docker_image_name_for(service)]


def test_changed_sources_add_a_layer_and_need_no_network(server, docker):
    old = {**server.image_source_files("navidc-ocr-api"), "navidc_ocr_adapter.py": b"old"}
    docker.add_image(server.NAVIDC_OCR_IMAGE, files=old, labels={server.IMAGE_ARGS_LABEL: ""})
    run(server.docker_build_image("navidc-ocr-api"))
    assert docker.builds[0].startswith("FROM sha256:")
    assert image_of(docker, server, "navidc-ocr-api")["files"]["navidc_ocr_adapter.py"] != b"old"
    run(server.docker_build_image("navidc-ocr-api"))
    assert len(docker.builds) == 1


@pytest.mark.parametrize("reason", ["dockerfile", "arguments", "layers", "requirements"])
def test_other_changes_build_the_image_again(server, docker, reason):
    service = {"arguments": "paddleocr-ocr-api", "requirements": "ovisocr2-api"}.get(reason, "navidc-ocr-api")
    files = server.image_source_files(service)
    if reason == "dockerfile":
        files[server.dockerfile_path_for(service).name] = b"FROM something-else"
    if reason == "requirements":
        files["requirements-ovisocr3-render.txt"] = b"old==1"
    label = "other" if reason == "arguments" else server.image_args_label(service)
    docker.add_image(server.docker_image_name_for(service), files=files, layers=101 if reason == "layers" else 5,
                     labels={server.IMAGE_ARGS_LABEL: label})
    run(server.docker_build_image(service))
    assert not docker.builds[0].startswith("FROM sha256:")
    assert run(server.image_difference(service)) == ""


@pytest.mark.parametrize("same", [True, False])
def test_an_image_from_before_this_version_is_recognized_by_its_history(server, docker, same):
    recipe = server.dockerfile_path_for("navidc-ocr-api").read_text(encoding="utf-8").replace("\r", "").replace("\\\n", " ")
    steps = [f"/bin/sh -c {line[4:]} # buildkit" for line in recipe.splitlines() if line.startswith("RUN ")]
    files = {name: data for name, data in server.image_source_files("navidc-ocr-api").items() if not name.startswith("Dockerfile")}
    docker.add_image(server.NAVIDC_OCR_IMAGE, files=files, history=steps if same else ["/bin/sh -c pip install old"])
    assert run(server.image_difference("navidc-ocr-api")) == ("sources" if same else "recipe")


def test_line_endings_of_the_checkout_do_not_matter(server, docker):
    files = {name: data.replace(b"\r\n", b"\n") for name, data in server.image_source_files("hpd-parsing-api").items()}
    docker.add_image(server.HPD_PARSING_ADAPTER_IMAGE, files=files, labels={server.IMAGE_ARGS_LABEL: ""})
    assert run(server.image_difference("hpd-parsing-api")) == ""


def test_an_offline_machine_keeps_its_older_image(server, docker):
    name = server.docker_image_name_for("navidc-ocr-api")
    old = docker.add_image(name, files={"Dockerfile.navidc-ocr": b"FROM old"})
    docker.unreachable.add(name)
    run(server.docker_build_image("navidc-ocr-api"))
    assert docker.images[name] is old
    assert "older image stays in use" in operation(server)["warning"]


def test_published_images_are_pulled_and_errors_in_the_stream_count(server, docker):
    with patch.object(server, "NAVIDC_OCR_IMAGE", "ghcr.io/example/navidc:1"):
        docker.unreachable.add("ghcr.io/example/navidc:1")
        with pytest.raises(RuntimeError, match="connection refused"):
            run(server.prepare_service_image("navidc-ocr-api"))
        docker.unreachable.clear()
        run(server.prepare_service_image("navidc-ocr-api"))
        assert operation(server)["progress"]["detail"] == "1.0 / 2.0 GB"
        assert run(server.image_difference("navidc-ocr-api")) == ""
    assert not docker.builds


def test_the_progress_of_a_download_ends_with_it(server, docker):
    seen = []
    start = server.start_model_containers

    async def spy(model_id):
        seen.append(operation(server)["progress"])
        await start(model_id)

    async def scenario():
        await docker.deploy(OCR)
        server.docker_progress("build", "an-image")(json.dumps({"stream": "\x1b[91mW: old key\x1b[0m ━━━━ 3.1/3.1 MB\n"}))
        assert operation(server)["progress"]["detail"] == "W: old key  3.1/3.1 MB"
        with patch.object(server, "set_model_runtime_operation"), patch.object(server, "start_model_containers", spy):
            assert await server.activate_model_runtime(OCR)

    run(scenario())
    assert seen == [None]


# --- GPU -------------------------------------------------------------------------------


@pytest.mark.parametrize("gpu, model_id, reason", [
    ({"total": 8188}, VL, "8188 MiB"),
    ({"capability": "7.5"}, UNLIMITED, "compute capability is 7.5"),
    ({"driver": "566.36"}, UNLIMITED, "driver is 566.36"),
    ({"capability": "12.0"}, OCR, "12.0"),
])
def test_unsuitable_hardware_is_named(server, docker, gpu, model_id, reason):
    docker.gpu.update(gpu)
    limits = {"minimum_mib": 11264, "minimum_free_mib": 9000, "minimum_compute_capability": "8.0", "minimum_driver": "580"}
    if model_id == UNLIMITED:
        server.MODEL_RUNTIME_CONFIG[model_id] = {**server.MODEL_RUNTIME_CONFIG[model_id], "gpu_memory": limits}
    if model_id == OCR:
        limits = {"minimum_mib": 4096, "maximum_compute_capability": "11.99", "other_images": "the sm120 images"}
        server.MODEL_RUNTIME_CONFIG[model_id] = {**server.MODEL_RUNTIME_CONFIG[model_id], "gpu_memory": limits}
    docker.add_current_image("paddleocr-ocr-api")
    with pytest.raises(RuntimeError, match=reason):
        run(server.ensure_model_gpu_compatible(model_id))


def test_the_probe_reports_the_gpu_and_leaves_nothing_behind(server, docker):
    docker.add_current_image("paddleocr-ocr-api")
    docker.gpu["name"] = "NVIDIA GeForce RTX 3060, Laptop"
    result = run(server.probe_gpu_preflight(VL))
    assert result["status"] == "ready"
    assert result["gpus"] == [{
        "index": 0, "deviceId": "0", "uuid": "GPU-1", "name": "NVIDIA GeForce RTX 3060, Laptop", "totalMiB": 24576,
        "freeMiB": 24576, "computeCapability": "8.9", "driverVersion": "580.65",
    }]
    assert list(docker.containers) == ["pandocr-web"]


def test_open_pages_share_one_probe(server, docker):
    docker.add_current_image("paddleocr-ocr-api")

    async def scenario():
        results = await asyncio.gather(*(server.probe_gpu_preflight() for _ in range(5)))
        assert {result["status"] for result in results} == {"ready"}

    run(scenario())
    assert len(docker.called(r"/start$")) == 1


# --- status ------------------------------------------------------------------------------


@pytest.mark.parametrize("states, message", [
    ([("restarting", 137, 0), ("running", 0, 1), ("running", 0, 2)], "(exit code 137)"),
    ([("running", 0, 0), ("running", 0, 2)], "(started 3 times)"),
    ([("exited", 0, 0)], "(exit code 0)"),
])
def test_the_exit_code_of_a_restarted_service_is_kept(server, states, message):
    """Docker reports exit code 0 as soon as it has started the service again."""
    found = [{"exists": True, "running": state == "running", "health": "starting", "state": state,
              "exitCode": code, "restartCount": count} for state, code, count in states]
    with patch.object(server, "inspect_container", AsyncMock(side_effect=found)), \
            patch.object(server.asyncio, "sleep", AsyncMock()), pytest.raises(RuntimeError) as error:
        run(server.wait_container_runtime_ready("navidc-ocr-api", 30))
    assert message in str(error.value)


def test_a_healthy_api_does_not_hide_its_model_server(server, docker):
    async def scenario():
        await docker.deploy(VL, running=True)
        docker.containers["paddleocr-vlm-server"]["State"]["Health"] = {"Status": "unhealthy"}
        assert (await server.model_runtime_status(VL))["state"] == "unhealthy"
        docker.containers["paddleocr-vlm-server"]["State"].update(Status="restarting")
        docker.containers["paddleocr-vlm-server"]["RestartCount"] = 4
        status = await server.model_runtime_status(VL)
        assert status["state"] == "error" and not status["ready"]

    run(scenario())


@pytest.mark.parametrize("error, expected, text", [
    (httpx.ReadTimeout(""), TimeoutError, "did not answer GET /info within 30 seconds"),
    (httpx.ConnectError(""), RuntimeError, "could not be reached"),
])
def test_docker_transport_errors_have_a_text(server, error, expected, text):
    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def request(self, *_, **__):
            raise error

    with patch.object(server, "internal_client", lambda *_, **__: Client()), pytest.raises(expected, match=text):
        run(server.docker_api_request("GET", "/info?x=1"))


def test_the_fake_refuses_what_docker_refuses(docker):
    docker.add_container("one", "image", running=True)
    assert docker.create("one", {"Image": "image"}).status_code == 409
    assert docker.container("DELETE", "one", "").status_code == 409
    assert reply(404).status_code == 404
