"""Native HPD uses a single-device pipeline. No model weights are needed here."""

import base64
import importlib
import io
import os
import sys
import threading
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image


@pytest.fixture
def native(tmp_path):
    (tmp_path / "image_preprocess.py").write_text(
        "from types import SimpleNamespace\n"
        "def load_image(path):\n"
        "    with open(path, 'rb') as f: assert f.read(4) == b'\\x89PNG'\n"
        "    return SimpleNamespace(to=lambda **options: options)\n",
        encoding="utf-8",
    )
    hub = ModuleType("huggingface_hub")
    hub.snapshot_download = Mock(return_value=str(tmp_path))
    transformers = ModuleType("transformers")
    utils = transformers.modeling_utils = ModuleType("transformers.modeling_utils")
    utils.PreTrainedModel = type("PreTrainedModel", (), {})
    model = Mock()
    model.eval.return_value.to.return_value = model
    model.generate_hpd.return_value = "result"
    tokenizer = Mock(return_value="tokenizer")
    transformers.AutoModel = SimpleNamespace(from_pretrained=Mock(return_value=model))
    transformers.AutoTokenizer = SimpleNamespace(from_pretrained=tokenizer)
    torch = ModuleType("torch")
    torch.backends = SimpleNamespace(mps=SimpleNamespace(is_available=lambda: True))
    torch.float16 = "float16"
    with (
        patch.dict(
            sys.modules,
            {
                "torch": torch,
                "transformers": transformers,
                "huggingface_hub": hub,
                "transformers.modeling_utils": utils,
            },
        ),
        patch.dict(
            os.environ,
            {
                "HPD_PARSING_MODEL_NAME": "PaddlePaddle/HPD-Parsing",
                "HPD_PARSING_MODEL_REVISION": "pinned-revision",
                "HPD_PARSING_DEVICE": "mps",
                "HPD_PARSING_USE_MTP": "1",
                "HPD_PARSING_MAX_TOKENS": "256",
                "HPD_PARSING_HF_HOME": str(tmp_path / "cache"),
            },
        ),
    ):
        sys.modules.pop("hpd_parsing_macos_server", None)
        sys.modules.pop("image_preprocess", None)
        before = sys.path[:]
        try:
            runtime = importlib.import_module("hpd_parsing_macos_server")
            yield runtime, hub, model, tokenizer
        finally:
            sys.path[:] = before


def image_url():
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


def message(url):
    return {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "read page"},
                    {"type": "image_url", "image_url": {"url": url}},
                ],
            }
        ],
        "max_tokens": 50,
    }


def test_native_startup_is_atomic_pinned_and_can_be_retried(native):
    runtime, hub, model, tokenizer = native
    client = TestClient(runtime.app)
    assert client.get("/health").status_code == 503
    tokenizer.side_effect = RuntimeError("tokenizer absent")
    with pytest.raises(RuntimeError, match="tokenizer absent"):
        runtime.load_runtime()
    assert client.get("/health").status_code == 503
    tokenizer.side_effect = None
    before = sys.path[:]
    with TestClient(runtime.app) as client:
        assert client.get("/health").json()["status"] == "ok"
        assert client.get("/v1/models").json()["data"][0]["id"] == "HPD-Parsing"
        assert hub.snapshot_download.call_args.kwargs["revision"] == "pinned-revision"
        assert tokenizer.call_count == 2
        assert sys.path == before
        model.load_mtp_weights.assert_called_once()
        r = client.post("/v1/chat/completions", json=message(image_url()))
        assert r.json()["choices"][0]["message"]["content"] == "result"
        assert model.generate_hpd.call_args.args[1]["device"] == "mps"
        assert model.generate_hpd.call_args.args[2] == "read page"
        assert model.generate_hpd.call_args.args[3] == {"max_new_tokens": 50}
        assert tokenizer.call_count == 2


def test_missing_tokenizer_never_publishes_a_half_loaded_runtime(native):
    runtime, _, _, tokenizer = native
    tokenizer.side_effect = RuntimeError("retry me")
    with pytest.raises(RuntimeError, match="retry me"):
        runtime.load_runtime()
    tokenizer.side_effect = None
    runtime.load_runtime()
    assert tokenizer.call_count == 2


def test_native_bad_requests_are_client_errors_without_loading_the_model(native):
    runtime, hub, _, _ = native
    client = TestClient(runtime.app, raise_server_exceptions=False)
    for payload in [
        {},
        {"messages": ["empty"]},
        {"messages": [{"content": []}]},
        message("invalid"),
        message("data:image/png;base64,bm90LXBuZw=="),
        message("data:image/png;base64,!!!"),
        dict(message(image_url()), max_tokens=-2),
    ]:
        assert client.post("/v1/chat/completions", json=payload).status_code in {400, 422}
    hub.snapshot_download.assert_not_called()


def test_health_endpoint_stays_responsive_while_generating(native):
    runtime, _, model, _ = native
    started, finish = threading.Event(), threading.Event()

    def generate(*args, **kwargs):
        started.set()
        assert finish.wait(5)
        return "done"

    model.generate_hpd.side_effect = generate
    with TestClient(runtime.app) as client:
        response = []
        worker = threading.Thread(
            target=lambda: response.append(client.post("/v1/chat/completions", json=message(image_url())))
        )
        worker.start()
        try:
            assert started.wait(3)
            assert client.get("/health").status_code == 200
            assert worker.is_alive()
        finally:
            finish.set()
            worker.join(timeout=5)
        assert response[0].status_code == 200
        model.generate_hpd.side_effect = RuntimeError("device error")
        assert client.post("/v1/chat/completions", json=message(image_url())).status_code == 500


def test_new_transformers_cache_uses_discard_count_only_inside_hpd(native):
    runtime, _, _, _ = native
    module = ModuleType("synthetic_hpd_model")

    class Cache:
        length = 6000

        def get_seq_length(self):
            return self.length

        def crop(self, tokens_to_remove):
            assert tokens_to_remove < 0
            self.length += tokens_to_remove

    module.DynamicCache = Cache
    model = type("InternVLChatModel", (), {"__module__": module.__name__})()
    with patch.dict(sys.modules, {module.__name__: module}):
        with pytest.raises(RuntimeError, match="generation"):
            with runtime.hpd_cache_compat(model):
                cache = module.DynamicCache()
                cache.crop(5729)
                assert cache.length == 5729
                cache.crop(5729)
                cache.crop(8000)
                assert cache.length == 5729
                cache.crop(-9)
                assert cache.length == 5720
                cache.crop(0)
                assert cache.length == 0
                assert Cache is not module.DynamicCache
                raise RuntimeError("generation")
        assert module.DynamicCache is Cache

        class LegacyCache:
            def crop(self, max_length):
                return max_length

        module.DynamicCache = LegacyCache
        with runtime.hpd_cache_compat(model):
            assert module.DynamicCache is LegacyCache


def test_runtime_does_not_leave_hpd_compatibility_on_transformers(native):
    runtime, _, model, _ = native
    transformers = sys.modules["transformers"]
    base = transformers.modeling_utils.PreTrainedModel
    assert not hasattr(base, "all_tied_weights_keys")
    transformers.AutoModel.from_pretrained.side_effect = RuntimeError("load failed")
    with pytest.raises(RuntimeError, match="load failed"):
        runtime.load_runtime()
    assert not hasattr(base, "all_tied_weights_keys")
    transformers.AutoModel.from_pretrained.side_effect = None
    runtime.load_runtime()
    assert model.all_tied_weights_keys == {}
    assert not hasattr(base, "all_tied_weights_keys")


def test_hpd_local_path_uses_explicit_device_and_empty_revision_guard(native, monkeypatch, tmp_path):
    runtime, hub, _, _ = native
    model_dir = tmp_path / "model"
    monkeypatch.setattr(runtime, "MODEL_REVISION", None)
    with pytest.raises(RuntimeError, match="REVISION"):
        runtime.load_runtime()
    model_dir.mkdir(exist_ok=True)
    (model_dir / "image_preprocess.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(runtime, "MODEL_ID", str(model_dir))
    monkeypatch.setenv("HPD_PARSING_DEVICE", "cuda:0")
    with TestClient(runtime.app) as client:
        assert client.get("/health").json()["backend"] == "transformers-cuda"
    hub.snapshot_download.assert_not_called()


def test_a_truncated_branch_is_noticed_and_the_model_is_left_as_it_was(native):
    runtime = native[0]
    answers = iter([([1, 2, 3], "cut off"), ([1, 9], "ended"), ([1, 2, 9], "ended at the limit")])
    model = SimpleNamespace(_decode_from=lambda cache, embeds, eos, limit: next(answers))
    original = model._decode_from
    with pytest.raises(RuntimeError), runtime.truncation_watch(model) as truncated:
        for _ in range(3):
            model._decode_from(None, None, {9}, 3)
        assert truncated == [3]
        raise RuntimeError("generation failed")
    assert model._decode_from is original


@pytest.mark.parametrize("payload", [
    {}, {"messages": []}, {"messages": ["text"]}, {"messages": [{"content": "text"}]},
    {"messages": [{"content": [{"type": "text", "text": "no image"}]}]}, {"messages": [{"content": [{"type": "image_url"}]}]},
])
def test_requests_without_an_image_are_explained(native, payload):
    with TestClient(native[0].app) as client:
        assert client.post("/v1/chat/completions", json=payload).status_code == 400
