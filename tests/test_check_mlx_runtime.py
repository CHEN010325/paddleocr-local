import importlib.metadata
import importlib.util
import io
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "check-mlx-runtime.py"
SPEC = importlib.util.spec_from_file_location("check_mlx_runtime", SCRIPT_PATH)
CHECK_MLX_RUNTIME = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(CHECK_MLX_RUNTIME)


class CheckMlxRuntimeTests(unittest.TestCase):
    def test_required_versions_reads_only_exact_pins(self):
        with tempfile.TemporaryDirectory() as directory:
            requirements = Path(directory) / "requirements.txt"
            requirements.write_text(
                "mlx-lm==1.2.3\n"
                "mlx-vlm >= 2.0\n"
                "# comment\n"
                "transformers==4.5.6  # pinned\n",
                encoding="utf-8",
            )
            with patch.object(CHECK_MLX_RUNTIME, "REQUIREMENTS_FILE", requirements):
                self.assertEqual(
                    CHECK_MLX_RUNTIME.required_versions(),
                    [("mlx-lm", "1.2.3"), ("transformers", "4.5.6")],
                )

    def test_check_runtime_returns_verified_versions(self):
        with (
            patch.object(
                CHECK_MLX_RUNTIME,
                "required_versions",
                return_value=[("mlx-lm", "1.2.3"), ("mlx-vlm", "2.3.4")],
            ),
            patch.object(
                CHECK_MLX_RUNTIME.importlib.metadata,
                "version",
                side_effect=lambda package: {
                    "mlx-lm": "1.2.3",
                    "mlx-vlm": "2.3.4",
                }[package],
            ),
            patch.object(CHECK_MLX_RUNTIME.importlib, "import_module"),
        ):
            versions = CHECK_MLX_RUNTIME.check_runtime()

        self.assertEqual(versions, "mlx-lm=1.2.3, mlx-vlm=2.3.4")

    def test_check_runtime_fails_for_missing_or_mismatched_package(self):
        with (
            patch.object(
                CHECK_MLX_RUNTIME,
                "required_versions",
                return_value=[("mlx-lm", "1.2.3")],
            ),
            patch.object(
                CHECK_MLX_RUNTIME.importlib.metadata,
                "version",
                side_effect=importlib.metadata.PackageNotFoundError,
            ),
        ):
            with self.assertRaises(SystemExit):
                CHECK_MLX_RUNTIME.check_runtime()

    def test_python_version_import_failure_and_main(self):
        version = SimpleNamespace(major=3, minor=11, micro=9)
        version.__getitem__ = lambda *_: None

        class Version:
            major = 3
            minor = 11
            micro = 9

            def __getitem__(self, item):
                return (3, 11, 9)[item]

        with patch.object(CHECK_MLX_RUNTIME.sys, "version_info", Version()):
            with self.assertRaises(SystemExit):
                CHECK_MLX_RUNTIME.check_runtime()

        with patch.object(CHECK_MLX_RUNTIME, "required_versions", return_value=[]), patch.object(
            CHECK_MLX_RUNTIME.importlib, "import_module", side_effect=RuntimeError("broken")
        ):
            with self.assertRaises(SystemExit):
                CHECK_MLX_RUNTIME.check_runtime()

        output = io.StringIO()
        with patch.object(CHECK_MLX_RUNTIME, "check_runtime", return_value="mlx-lm=1"), redirect_stdout(output):
            CHECK_MLX_RUNTIME.main()
        self.assertIn("passed", output.getvalue())

    def test_script_main_guard(self):
        output = io.StringIO()
        module_globals = {"check_runtime": lambda: "unused"}
        with patch("importlib.metadata.version", return_value="0"), patch(
            "importlib.import_module"
        ), patch.object(Path, "read_text", return_value=""), patch.object(
            sys, "argv", [str(SCRIPT_PATH)]
        ), redirect_stdout(output):
            runpy.run_path(str(SCRIPT_PATH), run_name="__main__", init_globals=module_globals)
        self.assertIn("MLX runtime check passed", output.getvalue())

        with (
            patch.object(
                CHECK_MLX_RUNTIME,
                "required_versions",
                return_value=[("mlx-lm", "1.2.3")],
            ),
            patch.object(
                CHECK_MLX_RUNTIME.importlib.metadata,
                "version",
                return_value="9.9.9",
            ),
        ):
            with self.assertRaises(SystemExit):
                CHECK_MLX_RUNTIME.check_runtime()


    def test_cli_rejects_incomplete_model_option(self):
        with patch.object(sys, "argv", [str(SCRIPT_PATH), "--model"]), self.assertRaises(SystemExit) as error:
            runpy.run_path(str(SCRIPT_PATH), run_name="__main__")
        self.assertEqual(error.exception.code, 2)


def test_checks_actual_installed_profiles_and_nested_pins(monkeypatch):
    import pytest
    check = CHECK_MLX_RUNTIME
    monkeypatch.setenv("PANDOCR_MACOS_BACKEND", "mlx")
    monkeypatch.setenv("PADDLEPADDLE_VERSION", "3.3.0")
    for profile, expected in {
        "paddleocr-vl-1.8": {"paddlex": "3.8.0", "paddleocr": "3.8.0", "mlx-vlm": "0.6.5",
                             "paddlepaddle": "3.3.0", "sentencepiece": "0.2.2"},
        "pp-ocrv6": {"paddlex": "3.8.0", "paddlepaddle": "3.3.0"},
        "ovisocr2": {"playwright": "1.58.0", "mlx-vlm": "0.6.7"},
        "unlimited-ocr": {"addict": "2.4.0", "transformers": "5.27.1", "requests": "2.34.2"},
        "hpd-parsing": {"timm": "1.0.32", "einops": "0.8.2"},
    }.items():
        pins, imports = check.model_requirements(profile)
        assert expected.items() <= pins.items()
        assert ("mlx_vlm.server" in imports) == (profile == "paddleocr-vl-1.8")
        assert ("sentencepiece.sentencepiece_model_pb2" in imports) == (profile in ("pp-ocrv6", "paddleocr-vl-1.8"))
        with patch.object(check.importlib.metadata, "version", side_effect=pins.get), \
                patch.object(check.importlib, "import_module") as load:
            check.main(profile)
            assert {call.args[0] for call in load.call_args_list} == set(imports)
        with patch.object(check.importlib.metadata, "version", return_value="stale"), pytest.raises(SystemExit):
            check.check_runtime(profile)
    monkeypatch.setenv("PANDOCR_MACOS_BACKEND", "native")
    assert "mlx-vlm" not in check.model_requirements("paddleocr-vl-1.8")[0]
    with pytest.raises(SystemExit):
        check.model_requirements("unknown")


if __name__ == "__main__":
    unittest.main()
