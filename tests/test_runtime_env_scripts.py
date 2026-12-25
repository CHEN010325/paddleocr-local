import os
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
TOKEN_KEY = "PANDOCR_MODEL_CONTROLLER_TOKEN"
UNSAFE_TOKENS = {
    "",
    "pandocr-internal-controller-v1",
    "change-this-to-a-random-long-value",
    "请替换为随机长值",
}


@pytest.mark.parametrize('compute,memory,driver,backend,expected', [
    (12.0,16303,'617.14','auto',('sglang',32768,5)),
    (8.6,12288,'590.01','auto',('transformers',16384,2)),
    (8.9,24564,'590.01','auto',('sglang',65536,10)),
    (8.6,16384,'590.01','transformers',('transformers',32768,5)),
    (8.6,12288,'590.01','sglang',None),
    (8.6,8192,'590.01','auto',None),
    (7.5,16384,'590.01','auto',None),
    (None,16384,'590.01','auto',None),
    (8.6,16384,'579.99','auto',None),
    (8.6,16384,'580.88','auto',('sglang',32768,5)),
])
def test_ocr2_hardware_profiles_are_selected_before_deployment(tmp_path,compute,memory,driver,backend,expected):
    powershell=shutil.which('powershell') or shutil.which('pwsh')
    if not powershell: pytest.skip('PowerShell unavailable')
    source=str(ROOT/'scripts/windows-one-click.ps1').replace("'","''")
    code="""
$ErrorActionPreference='Stop'
$ast=[System.Management.Automation.Language.Parser]::ParseFile('SOURCE',[ref]$null,[ref]$null)
$definition=$ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Get-UnlimitedOcrHardwareProfile'},$true)
. ([scriptblock]::Create($definition.Extent.Text))
$gpu=[pscustomobject]@{ComputeCapability=COMPUTE;TotalMiB=MEMORY}
try { Get-UnlimitedOcrHardwareProfile $gpu 'BACKEND' 'DRIVER' | ConvertTo-Json -Compress }
catch { @{Error=$_.Exception.Message} | ConvertTo-Json -Compress }
""".replace('SOURCE',source).replace('COMPUTE','$null' if compute is None else str(compute)).replace('MEMORY',str(memory)).replace('BACKEND',backend).replace('DRIVER',driver)
    probe=tmp_path/'profile.ps1';probe.write_text(code,encoding='utf8')
    result=subprocess.run([powershell,'-NoProfile','-ExecutionPolicy','Bypass','-File',str(probe)],capture_output=True,text=True,check=True)
    profile=json.loads(result.stdout)
    if expected is None:
        assert profile.get('Error')
    else:
        assert (profile['Backend'],profile['ContextLength'],profile['PdfBatchSize']) == expected
        assert profile['MaxTokens'] < profile['ContextLength']
        if memory < 15360: assert profile['SupportedBackends']=='transformers'


def clean_environment(**updates: str) -> dict[str, str]:
    environment = os.environ.copy()
    environment.pop(TOKEN_KEY, None)
    environment.update(updates)
    return environment


def read_token(runtime_env: Path) -> str:
    entries = [
        line.split("=", 1)[1]
        for line in runtime_env.read_text(encoding="utf-8").splitlines()
        if line.startswith(f"{TOKEN_KEY}=")
    ]
    assert len(entries) == 1
    return entries[0]


def run_shell_helper(
    bash: str,
    base_env: Path,
    runtime_env: Path,
    *,
    environment: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            bash,
            "scripts/prepare-runtime-env.sh",
            base_env.relative_to(ROOT).as_posix(),
            runtime_env.relative_to(ROOT).as_posix(),
        ],
        cwd=ROOT,
        env=environment or clean_environment(),
        text=True,
        capture_output=True,
        check=False,
    )


def run_powershell_helper(
    powershell: str,
    base_env: Path,
    runtime_env: Path,
    *,
    environment: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    command = [
        powershell,
        "-NoProfile",
    ]
    if Path(powershell).name.lower().startswith("powershell"):
        command.extend(["-ExecutionPolicy", "Bypass"])
    command.extend(
        [
            "-File",
            str(ROOT / "scripts" / "prepare-runtime-env.ps1"),
            "-BaseEnvFile",
            str(base_env),
            "-RuntimeEnvFile",
            str(runtime_env),
        ]
    )
    return subprocess.run(
        command,
        cwd=ROOT,
        env=environment or clean_environment(),
        text=True,
        capture_output=True,
        check=False,
    )


def assert_persistence_and_rejection(run_helper) -> None:
    (ROOT / "tmp").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as temp_dir:
        work = Path(temp_dir)
        base_env = work / "base.env"
        runtime_env = work / "pandocr-runtime.env"
        base_env.write_text(
            "PANDOCR_MODEL_CONTROLLER_TOKEN=change-this-to-a-random-long-value\n"
            "PANDOCR_ACTIVE_MODEL_ON_START=paddleocr-vl-1.8\n",
            encoding="utf-8",
        )

        first = run_helper(base_env, runtime_env)
        assert first.returncode == 0, first.stderr
        assert first.stdout.strip().replace("\\", "/").endswith(
            runtime_env.relative_to(ROOT).as_posix()
        )
        first_token = read_token(runtime_env)
        assert first_token not in UNSAFE_TOKENS
        assert len(first_token) >= 32
        assert runtime_env.read_text(encoding="utf-8").splitlines() == [
            f"{TOKEN_KEY}={first_token}"
        ]

        base_env.write_text(
            "PANDOCR_MODEL_CONTROLLER_TOKEN=\nPANDOCR_ACTIVE_MODEL_ON_START=pp-ocrv6\n",
            encoding="utf-8",
        )
        second = run_helper(base_env, runtime_env)
        assert second.returncode == 0, second.stderr
        assert read_token(runtime_env) == first_token

        mismatch = run_helper(
            base_env,
            runtime_env,
            environment=clean_environment(**{TOKEN_KEY: "different-valid-controller-token-value"}),
        )
        assert mismatch.returncode != 0
        assert "differs from the persisted runtime token" in mismatch.stderr
        assert read_token(runtime_env) == first_token

        runtime_env.unlink()
        for invalid in (
            "",
            "short-token",
            "$COMPOSE_INTERPOLATION_IS_NOT_A_TOKEN",
            "pandocr-internal-controller-v1",
            "change-this-to-a-random-long-value",
            "请替换为随机长值",
        ):
            rejected = run_helper(
                base_env,
                runtime_env,
                environment=clean_environment(**{TOKEN_KEY: invalid}),
            )
            assert rejected.returncode != 0
            assert not runtime_env.exists()

        for invalid in (
            "",
            "   ",
            "short-token",
            "$COMPOSE_INTERPOLATION_IS_NOT_A_TOKEN",
            "pandocr-internal-controller-v1",
            "change-this-to-a-random-long-value",
            "请替换为随机长值",
        ):
            runtime_env.write_text(f"{TOKEN_KEY}={invalid}\n", encoding="utf-8")
            invalid_runtime = run_helper(base_env, runtime_env)
            assert invalid_runtime.returncode != 0
            assert any(
                marker in invalid_runtime.stderr
                for marker in ("empty", "placeholder", "whitespace", "URL-safe")
            )


def test_linux_runtime_env_is_persistent_and_fails_closed():
    bash = shutil.which("bash")
    if os.name == "nt":
        git = shutil.which("git")
        git_bash = Path(git).parents[1] / "bin" / "bash.exe" if git else None
        if git_bash and git_bash.is_file():
            bash = str(git_bash)
    if not bash:
        pytest.skip("bash is not available")
    probe = subprocess.run([bash, "--version"], text=True, capture_output=True, check=False)
    if probe.returncode != 0:
        pytest.skip("a working bash runtime is not available")
    assert_persistence_and_rejection(
        lambda base, runtime, environment=None: run_shell_helper(
            bash, base, runtime, environment=environment
        )
    )


def test_windows_runtime_env_is_persistent_and_fails_closed():
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell is not available")
    assert_persistence_and_rejection(
        lambda base, runtime, environment=None: run_powershell_helper(
            powershell, base, runtime, environment=environment
        )
    )
