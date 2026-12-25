"""The scripts behind the audit and release workflows."""
import datetime
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from shells import bash

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not bash(), reason="Bash is not available")


@pytest.fixture
def repository(tmp_path):
    def git(*arguments):
        subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com", *arguments],
                       cwd=tmp_path, check=True, capture_output=True)

    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/release-tag.sh", tmp_path / "scripts")
    (tmp_path / "env.txt").write_bytes(b"PANDOCR_APP_VERSION=1.3.0\r\n")
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "main")
    git("update-ref", "refs/remotes/origin/main", "HEAD")

    def check(tag):
        return subprocess.run([bash(), "scripts/release-tag.sh", tag], cwd=tmp_path, capture_output=True, text=True)

    return git, check


def test_only_the_newest_final_version_becomes_latest(repository):
    git, check = repository
    for tag in ("v1.2.9", "v1.3.0-rc.1", "v1.3.0"):
        git("tag", tag)
    assert check("v1.3.0").stdout == "prerelease=false\nlatest=true\n"
    assert check("v1.3.0-rc.1").stdout == "prerelease=true\nlatest=false\n"
    git("tag", "v1.10.0")
    assert check("v1.3.0").stdout == "prerelease=false\nlatest=false\n"


def test_other_tags_are_not_released(repository):
    git, check = repository
    git("tag", "v1.4.0")
    assert "PANDOCR_APP_VERSION=1.3.0" in check("v1.4.0").stderr
    assert "is not a version" in check("version-1").stderr
    git("commit", "--allow-empty", "-qm", "not on main")
    git("tag", "v1.3.0")
    result = check("v1.3.0")
    assert result.returncode and "not on the main branch" in result.stderr


@pytest.mark.parametrize("days, ignored", [(0, True), (-1, False)])
def test_an_audit_exception_ends(tmp_path, days, ignored):
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/audit-dependencies.sh", tmp_path / "scripts")
    last_day = datetime.datetime.now(datetime.UTC).date() + datetime.timedelta(days=days)
    (tmp_path / "scripts/audit-exceptions.txt").write_text(f"# comment\nCVE-1 {last_day} No fix yet.\n", encoding="utf-8")
    command = 'uv() { :; }; python() { echo "ran: $*"; }; export -f uv python; exec bash scripts/audit-dependencies.sh web'
    result = subprocess.run([bash(), "-c", command], cwd=tmp_path, capture_output=True, text=True)
    # The empty stand-in for uv leaves no packages to count, which ends the script after its messages.
    assert ("Not reported until" in result.stdout) is ignored
    assert ("ended on" in result.stdout) is not ignored


def test_audit_exceptions_are_complete():
    lines = (ROOT / "scripts/audit-exceptions.txt").read_text(encoding="utf-8").splitlines()
    for line in lines:
        assert not line or line.startswith("#") or re.match(r"(CVE|GHSA|PYSEC)-\S+ \d{4}-\d\d-\d\d \S.{20,}", line), line


def test_images_install_locked_dependencies():
    for dockerfile, name in (("Dockerfile", "web"), ("Dockerfile.office-converter", "office"),
                             ("Dockerfile.hpd-parsing-adapter", "hpd-adapter"), ("Dockerfile.cpu", "cpu")):
        recipe = (ROOT / dockerfile).read_text(encoding="utf-8")
        assert f"--require-hashes --only-binary :all: -r requirements-{name}.lock" in recipe
        # Nothing but the installer and the locked files, and Paddle from its own index.
        installs = re.findall(r"pip install [^&]*", recipe.replace("\\\n", " "))
        assert all("--require-hashes" in text or "paddlepaddle==" in text for text in installs), dockerfile
