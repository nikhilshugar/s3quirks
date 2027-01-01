"""The S3-compatible server that the journey tests (test_journey_*.py) talk to.

It is described by env vars, listed with an example in CONTRIBUTING.md:

    S3QUIRKS_IT_PROVIDER            provider id, such as seaweedfs or garage
    S3QUIRKS_IT_ENDPOINT            endpoint URL
    S3QUIRKS_IT_BUCKET              an existing bucket
    S3QUIRKS_IT_ACCESS_KEY_ID       credentials come only from these two
    S3QUIRKS_IT_SECRET_ACCESS_KEY

Without them the journeys are skipped. With S3QUIRKS_IT_REQUIRED=1 (set in CI) nothing is
skipped: a missing server or library is a failure, and s3quirks must be the installed wheel.
"""

import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

import s3quirks
from s3quirks.profiles import load_profiles

NAMES = ("PROVIDER", "ENDPOINT", "BUCKET", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY")
VALUES = {name: os.environ.get(f"S3QUIRKS_IT_{name}") for name in NAMES}
REQUIRED = os.environ.get("S3QUIRKS_IT_REQUIRED") == "1"
STARTUP_SECONDS = 90
SOURCE_TREE = Path(__file__).resolve().parent.parent / "src"

journey = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not all(VALUES.values()) and not REQUIRED, reason="S3QUIRKS_IT_* env vars are not set"
    ),
]


@dataclass(frozen=True)
class Server:
    provider: str
    endpoint: str
    bucket: str
    region: str
    prefix: str  # every test writes only under its own prefix


def connect():
    """A plain boto3 client for setup and checks, so they don't depend on s3quirks.client()."""
    return boto3.client(
        "s3",
        endpoint_url=VALUES["ENDPOINT"],
        region_name=region(),
        aws_access_key_id=VALUES["ACCESS_KEY_ID"],
        aws_secret_access_key=VALUES["SECRET_ACCESS_KEY"],
        config=Config(
            s3={"addressing_style": "path"}, retries={"total_max_attempts": 1}, connect_timeout=5
        ),
    )


def region() -> str:
    return load_profiles()[VALUES["PROVIDER"]].default_region


def wait_until_ready() -> None:
    """Return once the server answers HeadBucket for the test bucket."""
    missing = [f"S3QUIRKS_IT_{name}" for name, value in VALUES.items() if not value]
    assert not missing, f"not set: {', '.join(missing)}"
    if REQUIRED:
        installed = Path(s3quirks.__file__).resolve()
        assert not installed.is_relative_to(SOURCE_TREE), "s3quirks is not the installed wheel"
    s3 = connect()
    deadline = time.monotonic() + STARTUP_SECONDS
    while True:
        try:
            s3.head_bucket(Bucket=VALUES["BUCKET"])
            return
        except (ClientError, BotoCoreError):
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)  # between two tries


def find_command(name: str, path: str | None = None) -> str:
    """Where a command is installed. If it is missing, the test is skipped, or fails in CI."""
    command = shutil.which(name, path=path)
    if command is None:
        (pytest.fail if REQUIRED else pytest.skip)(f"the {name} command is not installed")
    return command


def keys_under(prefix: str) -> list[str]:
    response = connect().list_objects_v2(Bucket=VALUES["BUCKET"], Prefix=prefix)
    return [item["Key"] for item in response.get("Contents", [])]
