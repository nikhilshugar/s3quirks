"""Runs the probe against a real S3-compatible server. Skipped unless configured.

Start SeaweedFS in Docker, with any key and secret you make up (its quick start creates the
bucket; CI pins the image by digest, see .github/workflows/ci.yml):

    docker run --rm -p 8333:8333 -e AWS_ACCESS_KEY_ID=<any-key> `
      -e AWS_SECRET_ACCESS_KEY=<any-secret> -e S3_BUCKET=probe-bucket chrislusf/seaweedfs

Then, in PowerShell (use `export` instead of `$env:` in bash):

    $env:S3QUIRKS_IT_ENDPOINT = "http://localhost:8333"
    $env:S3QUIRKS_IT_BUCKET = "probe-bucket"
    $env:S3QUIRKS_IT_ACCESS_KEY_ID = "<any-key>"
    $env:S3QUIRKS_IT_SECRET_ACCESS_KEY = "<any-secret>"
    uv run pytest -m integration

Credentials come only from these env vars. With S3QUIRKS_IT_REQUIRED=1 (set in CI), a
missing configuration fails the test instead of skipping it.
"""

import os
import time

import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from s3quirks import probe

ENDPOINT = os.environ.get("S3QUIRKS_IT_ENDPOINT")
BUCKET = os.environ.get("S3QUIRKS_IT_BUCKET")
REQUIRED = os.environ.get("S3QUIRKS_IT_REQUIRED") == "1"
CREDENTIALS = {
    "aws_access_key_id": os.environ.get("S3QUIRKS_IT_ACCESS_KEY_ID"),
    "aws_secret_access_key": os.environ.get("S3QUIRKS_IT_SECRET_ACCESS_KEY"),
}
STARTUP_SECONDS = 90

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (ENDPOINT and BUCKET) and not REQUIRED,
        reason="set S3QUIRKS_IT_ENDPOINT and S3QUIRKS_IT_BUCKET",
    ),
]


def wait_for_bucket(session) -> None:
    """Wait until the freshly started server answers HeadBucket for the test bucket."""
    s3 = session.client(
        "s3",
        endpoint_url=ENDPOINT,
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}, retries={"total_max_attempts": 1}),
    )
    deadline = time.monotonic() + STARTUP_SECONDS
    while True:
        try:
            s3.head_bucket(Bucket=BUCKET)
            return
        except (ClientError, BotoCoreError):
            if time.monotonic() > deadline:
                raise
            time.sleep(2)


def test_probe_against_a_live_server():
    assert ENDPOINT and BUCKET, "S3QUIRKS_IT_REQUIRED=1 but the server is not configured"
    session = boto3.session.Session(**CREDENTIALS)
    wait_for_bucket(session)

    report = probe.run_probe(ENDPOINT, BUCKET, multipart=True, session=session)
    for check in report.checks:
        print(f"{check.number} {check.name}: {check.status} - {check.detail}")
    statuses = {check.number: check.status for check in report.checks}

    assert statuses[1] == "pass", report.check(1).detail
    assert statuses[3] in ("pass", "fail")
    assert statuses[4] in ("pass", "fail")
    assert statuses[6] == "pass", report.check(6).detail
    assert statuses[7] == "pass", report.check(7).detail
    assert report.cleanup_errors == []
    assert report.has_suggestion

    # Nothing is left under the probe's prefix (the probe itself never lists).
    s3 = session.client(
        "s3",
        endpoint_url=ENDPOINT,
        region_name=report.region,
        config=Config(s3={"addressing_style": "path"}),
    )
    assert s3.list_objects_v2(Bucket=BUCKET, Prefix=report.prefix).get("KeyCount", 0) == 0
    uploads = s3.list_multipart_uploads(Bucket=BUCKET, Prefix=report.prefix)
    assert uploads.get("Uploads", []) == []
