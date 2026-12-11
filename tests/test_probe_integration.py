"""Runs the probe against a real S3-compatible server. Skipped unless configured.

Start SeaweedFS in Docker (its quick start creates the bucket):

    docker run --rm -p 8333:8333 -e AWS_ACCESS_KEY_ID=probeadmin `
      -e AWS_SECRET_ACCESS_KEY=probesecret -e S3_BUCKET=probe-bucket chrislusf/seaweedfs

Then, in PowerShell (use `export` instead of `$env:` in bash):

    $env:S3QUIRKS_IT_ENDPOINT = "http://localhost:8333"
    $env:S3QUIRKS_IT_BUCKET = "probe-bucket"
    $env:S3QUIRKS_IT_ACCESS_KEY_ID = "probeadmin"
    $env:S3QUIRKS_IT_SECRET_ACCESS_KEY = "probesecret"
    uv run pytest -m integration

Credentials come only from these env vars; none are stored here.
"""

import os

import boto3
import pytest

from s3quirks import probe

ENDPOINT = os.environ.get("S3QUIRKS_IT_ENDPOINT")
BUCKET = os.environ.get("S3QUIRKS_IT_BUCKET")
CREDENTIALS = {
    "aws_access_key_id": os.environ.get("S3QUIRKS_IT_ACCESS_KEY_ID"),
    "aws_secret_access_key": os.environ.get("S3QUIRKS_IT_SECRET_ACCESS_KEY"),
}

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (ENDPOINT and BUCKET), reason="set S3QUIRKS_IT_ENDPOINT and S3QUIRKS_IT_BUCKET"
    ),
]


def test_probe_against_a_live_server():
    session = boto3.session.Session(**CREDENTIALS)
    report = probe.run_probe(ENDPOINT, BUCKET, multipart=True, session=session)
    statuses = {check.number: check.status for check in report.checks}

    assert statuses[1] == "pass", report.check(1).detail
    assert statuses[3] in ("pass", "fail")
    assert statuses[4] in ("pass", "fail")
    assert statuses[6] == "pass", report.check(6).detail
    assert statuses[7] == "pass", report.check(7).detail
    assert report.cleanup_errors == []
    assert report.has_suggestion

    # Nothing is left under the probe's prefix (the probe itself never lists).
    s3 = session.client("s3", endpoint_url=ENDPOINT, region_name=report.region)
    assert s3.list_objects_v2(Bucket=BUCKET, Prefix=report.prefix).get("KeyCount", 0) == 0
    uploads = s3.list_multipart_uploads(Bucket=BUCKET, Prefix=report.prefix)
    assert uploads.get("Uploads", []) == []
