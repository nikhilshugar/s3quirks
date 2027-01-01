"""S8: checks on the GitHub Actions workflows.

Line-based on purpose (no YAML library): the workflows are small and keep a plain layout.
"""

import re
from pathlib import Path

import live
import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE_FILE, RELEASE_JOB = "release.yml", "publish"

_USES_RE = re.compile(r"^\s*(?:-\s*)?uses:\s*(\S+)(.*)$")
_JOB_RE = re.compile(r"^  ([A-Za-z0-9_-]+):\s*$")
_IMAGE_RE = re.compile(r"^\s*(?:image|[A-Z0-9_]*_IMAGE):\s*(\S+)")
_PINNED_ACTION_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
_PINNED_IMAGE_RE = re.compile(r"@sha256:[0-9a-f]{64}$")


def problems(name: str, text: str) -> list[str]:
    """Every S8 rule that the workflow `text` (file `name`) breaks."""
    found = []
    lines = text.splitlines()
    if "pull_request_target" in text:
        found.append("uses pull_request_target")
    if "secrets." in text:
        found.append("references secrets")
    if _top_level_permissions(lines) != ["contents: read"]:
        found.append("top-level permissions must be exactly 'contents: read'")

    in_jobs, job = False, None
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" "):  # a top-level key
            in_jobs, job = line.startswith("jobs:"), None
        elif in_jobs and (match := _JOB_RE.match(line)):
            job = match.group(1)
        if (match := _USES_RE.match(line)) and not match.group(1).startswith("./"):
            ref, rest = match.groups()
            if not _PINNED_ACTION_RE.match(ref):
                found.append(f"action not pinned to a commit SHA: {ref}")
            elif not re.search(r"#\s*v\d", rest):
                found.append(f"pinned action without a version comment: {ref}")
        if (match := _IMAGE_RE.match(line)) and not _PINNED_IMAGE_RE.search(match.group(1)):
            found.append(f"container image not pinned by digest: {match.group(1)}")
        if re.match(r"^\s*id-token:\s*write", line) and (name, job) != (RELEASE_FILE, RELEASE_JOB):
            found.append(f"id-token: write outside the release job (job {job!r})")
    return found


def _top_level_permissions(lines: list[str]) -> list[str] | None:
    for i, line in enumerate(lines):
        if line.startswith("permissions:"):
            if line.split(":", 1)[1].strip():
                return [line.split(":", 1)[1].strip()]
            block = []
            for nxt in lines[i + 1 :]:
                if not nxt.startswith(" "):
                    break
                block.append(nxt.split("#")[0].strip())
            return [entry for entry in block if entry]
    return None


def workflow_files():
    files = sorted(WORKFLOWS.glob("*.yml"))
    assert {f.name for f in files} >= {"ci.yml", "release.yml"}
    return files


@pytest.mark.parametrize("path", workflow_files(), ids=lambda p: p.name)
def test_workflow_follows_s8(path):
    assert problems(path.name, path.read_text(encoding="utf-8")) == []


def test_release_publishes_with_trusted_publishing_from_protected_env():
    text = (WORKFLOWS / RELEASE_FILE).read_text(encoding="utf-8")
    assert re.search(r"^  push:\n    tags: \[\"v\*\"\]", text, re.M)
    assert "name: pypi" in text
    assert "pypa/gh-action-pypi-publish@" in text
    assert "id-token: write" in text
    assert "password" not in text  # no API token


def ci_job(name: str) -> str:
    """The text of one job in ci.yml."""
    text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    _, found, rest = text.partition(f"\n  {name}:\n")
    assert found, f"ci.yml has no job {name!r}"
    return re.split(r"^  [a-z0-9-]+:$", rest, maxsplit=1, flags=re.M)[0]


def test_ci_runs_every_journey_on_every_server():
    job = ci_job("journeys")
    assert "server: [seaweedfs, garage]" in job
    for path in (ROOT / "tests").glob("test_journey_*.py"):
        assert f"tests/{path.name} }}" in job
    for group in ("django-storages", "django-storages-s3", "aio"):
        assert f'--group {group}"' in job
    assert "uv build --wheel" in job and "dist/*.whl" in job  # from the wheel, not the source
    assert 'S3QUIRKS_IT_REQUIRED: "1"' in job  # a skip would hide a broken setup
    assert "if: failure()\n        run: docker logs server" in job
    assert "sleep" not in job


@pytest.mark.parametrize(
    ("required", "outcome"), [(True, pytest.fail.Exception), (False, pytest.skip.Exception)]
)
def test_a_missing_command_fails_the_journey_only_in_ci(monkeypatch, tmp_path, required, outcome):
    monkeypatch.setattr(live, "REQUIRED", required)
    with pytest.raises(outcome, match="the aws command is not installed"):
        live.find_command("aws", path=str(tmp_path))


def test_ci_starts_only_pinned_images():
    text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    images = re.findall(r"(?:chrislusf/seaweedfs|dxflrs/garage):\S*", text)
    assert len(images) == 2
    assert all(_PINNED_IMAGE_RE.search(image) for image in images)
    # docker run takes the image from those variables, never from a name of its own.
    runs = re.findall(r"docker run (?:.*\\\n)*.*", text)
    assert len(runs) == 2
    assert all(re.search(r'^ +"\$[A-Z]+_IMAGE"', run, re.M) for run in runs)


def test_ci_covers_every_python_version_and_system():
    job = ci_job("test")
    metadata = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    versions = re.findall(r'"Programming Language :: Python :: (3\.\d+)"', metadata)
    assert versions[-1] == "3.15"
    assert "python-version: [" + ", ".join(f'"{v}"' for v in versions) + "]" in job
    assert "os: [ubuntu-latest, windows-latest, macos-latest]" in job


def test_ci_tests_the_oldest_and_newest_boto3():
    job = ci_job("boto3-versions")
    metadata = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"boto3>=1.36"' in metadata and '"s3transfer>=0.11.2"' in metadata
    assert '"boto3==1.36.0 botocore==1.36.0 s3transfer==0.11.2"' in job
    assert '"boto3 botocore s3transfer"' in job
    assert "--locked" not in job


def test_ci_runs_every_library_group():
    text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    for group in ("django-storages", "django-storages-s3", "aio"):
        assert f'--group {group}"' in ci_job("libraries")
    # Both the libraries and the journeys job: a skip would hide a missing package.
    assert text.count('S3QUIRKS_IT_REQUIRED: "1"') == 2


def test_dependabot_covers_actions_and_uv():
    text = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    assert "package-ecosystem: github-actions" in text
    assert "package-ecosystem: uv" in text


# --- the checker itself catches each rule ---

GOOD = """\
name: x
on:
  pull_request:
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
"""


def test_checker_accepts_good_workflow():
    assert problems("ci.yml", GOOD) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (GOOD.replace("@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1", "@v7"), "not pinned"),
        (GOOD.replace(" # v7.0.1", ""), "version comment"),
        (GOOD.replace("permissions:\n  contents: read\n", ""), "top-level permissions"),
        (GOOD.replace("contents: read", "contents: write"), "top-level permissions"),
        (GOOD.replace("permissions:\n  contents: read", "permissions: write-all"), "top-level"),
        (GOOD.replace("pull_request:", "pull_request_target:"), "pull_request_target"),
        (GOOD + "        env:\n          T: ${{ secrets.TOKEN }}\n", "references secrets"),
        (GOOD + "    env:\n      APP_IMAGE: chrislusf/seaweedfs:latest\n", "not pinned by digest"),
        (GOOD + "    container:\n      image: ubuntu:24.04\n", "not pinned by digest"),
        (
            GOOD.replace("    runs-on", "    permissions:\n      id-token: write\n    runs-on"),
            "id-token",
        ),
    ],
)
def test_checker_catches(text, expected):
    assert any(expected in problem for problem in problems("ci.yml", text))


def test_checker_allows_id_token_only_in_release_publish_job():
    text = GOOD.replace("  test:", "  publish:").replace(
        "    runs-on", "    permissions:\n      id-token: write\n    runs-on"
    )
    assert problems("release.yml", text) == []
    assert problems("ci.yml", text) != []
    assert problems("release.yml", text.replace("  publish:", "  build:")) != []
