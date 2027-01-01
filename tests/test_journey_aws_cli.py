"""User journey with the AWS CLI, against a real server (see live.py).

The CLI gets its settings only from the output of `s3quirks aws-profile`: no --endpoint-url, no
--region, and no other AWS_* env vars.
"""

import os
import subprocess
import sysconfig

import live
import pytest

pytestmark = live.journey

NAME = "journey"


@pytest.fixture
def aws(server, tmp_path):
    """Run the AWS CLI with the generated profile, and the user's own credentials file."""
    command = live.find_command("aws")
    s3quirks = live.find_command("s3quirks", path=sysconfig.get_path("scripts"))
    argv = ["aws-profile", server.endpoint, "--name", NAME, "--provider", server.provider]
    profile = subprocess.run([s3quirks, *argv], capture_output=True, timeout=60, check=True).stdout

    config, credentials = tmp_path / "generated-config", tmp_path / "own-credentials"
    config.write_bytes(profile)
    credentials.write_text(
        f"[{NAME}]\naws_access_key_id = {live.VALUES['ACCESS_KEY_ID']}\n"
        f"aws_secret_access_key = {live.VALUES['SECRET_ACCESS_KEY']}\n",
        encoding="utf-8",
    )
    env = {name: value for name, value in os.environ.items() if not name.startswith("AWS_")}
    env |= {
        "AWS_CONFIG_FILE": str(config),
        "AWS_SHARED_CREDENTIALS_FILE": str(credentials),
        "AWS_EC2_METADATA_DISABLED": "true",
        "AWS_PAGER": "",
    }

    def run(*args):
        done = subprocess.run(
            [command, *map(str, args), "--profile", NAME],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert done.returncode == 0, done.stderr

    return run


def stored(server, key) -> bytes:
    """The object as plain boto3 sees it, so an upload is not only checked by the CLI."""
    return live.connect().get_object(Bucket=server.bucket, Key=key)["Body"].read()


# The CLI starts a multipart upload at 8 MB.
@pytest.mark.parametrize("data", [b"hi", bytes(range(256)) * (9 * 4096)], ids=["small", "large"])
def test_s3_cp(server, aws, tmp_path, data):
    source, copy = tmp_path / "source.bin", tmp_path / "copy.bin"
    source.write_bytes(data)
    key = server.prefix + "cp.bin"
    aws("s3", "cp", source, f"s3://{server.bucket}/{key}")
    assert stored(server, key) == data
    aws("s3", "cp", f"s3://{server.bucket}/{key}", copy)
    assert copy.read_bytes() == data


def test_s3api_put_object(server, aws, tmp_path):
    source, copy = tmp_path / "source.txt", tmp_path / "copy.txt"
    source.write_bytes(b"hi from s3api")
    target = ["--bucket", server.bucket, "--key", server.prefix + "put-object.txt"]
    aws("s3api", "put-object", *target, "--body", source)
    assert stored(server, target[-1]) == b"hi from s3api"
    aws("s3api", "get-object", *target, copy)
    assert copy.read_bytes() == b"hi from s3api"
