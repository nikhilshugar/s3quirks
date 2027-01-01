"""User journeys with boto3 and the command line, against a real server (see live.py)."""

import json
import shutil
import subprocess
import sysconfig
import urllib.request

import live
from boto3.s3.transfer import TransferConfig

import s3quirks
from s3quirks.profiles import load_profiles

pytestmark = live.journey

MIB = 1024 * 1024


def test_quickstart(server):
    s3 = s3quirks.client(server.endpoint, provider=server.provider)
    key = server.prefix + "hello.txt"
    s3.put_object(Bucket=server.bucket, Key=key, Body=b"hi")
    assert s3.get_object(Bucket=server.bucket, Key=key)["Body"].read() == b"hi"

    url = s3.generate_presigned_url(
        "get_object", Params={"Bucket": server.bucket, "Key": key}, ExpiresIn=60
    )
    with urllib.request.urlopen(url, timeout=30) as response:
        assert response.read() == b"hi"


def test_upload_and_download_files(server, tmp_path):
    s3 = s3quirks.client(server.endpoint, provider=server.provider)
    # 6 MiB in 5 MiB parts makes a multipart upload.
    config = TransferConfig(multipart_threshold=5 * MIB, multipart_chunksize=5 * MIB)
    for name, data in {"small.bin": b"hi", "large.bin": bytes(range(256)) * (6 * 4096)}.items():
        source, copy = tmp_path / name, tmp_path / f"copy-{name}"
        source.write_bytes(data)
        key = server.prefix + name
        s3.upload_file(str(source), server.bucket, key, Config=config)
        s3.download_file(server.bucket, key, str(copy), Config=config)
        assert copy.read_bytes() == data

        with source.open("rb") as file:
            s3.upload_fileobj(file, server.bucket, key + "-obj", Config=config)
        assert s3.get_object(Bucket=server.bucket, Key=key + "-obj")["Body"].read() == data


def test_probe_command(server):
    command = shutil.which("s3quirks", path=sysconfig.get_path("scripts"))
    assert command, "the s3quirks command is not installed"
    argv = ["probe", "--endpoint", server.endpoint, "--bucket", server.bucket]
    argv += ["--region", server.region, "--multipart", "--json"]
    done = subprocess.run([command, *argv], capture_output=True, text=True, timeout=120)
    assert done.stdout, done.stderr
    report = json.loads(done.stdout)
    for check in report["checks"]:  # shown when the test fails
        print(f"{check['number']} {check['name']}: {check['status']} - {check['detail']}")

    # The only check that may fail is number 5, and only if the profile says so.
    unsupported = load_profiles()[server.provider].unsupported
    expected = {5} if "conditional_writes" in unsupported else set()
    statuses = {check["number"]: check["status"] for check in report["checks"]}
    assert {number for number, status in statuses.items() if status == "fail"} == expected
    assert statuses[7] == "pass"  # the multipart upload ran
    assert statuses[2] == "warn"  # neither server is set up for virtual-host requests
    assert done.returncode == (1 if expected else 0)

    # Nothing is left under the probe's prefix (the probe itself never lists).
    assert report["cleanup_errors"] == []
    assert live.keys_under(report["prefix"]) == []
    uploads = live.connect().list_multipart_uploads(Bucket=server.bucket, Prefix=report["prefix"])
    assert uploads.get("Uploads", []) == []
