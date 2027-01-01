import secrets

import boto3
import live
import pytest

AWS_ENV = (
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWS_PROFILE",
    "AWS_DEFAULT_PROFILE",
    "AWS_REQUEST_CHECKSUM_CALCULATION",
    "AWS_RESPONSE_CHECKSUM_VALIDATION",
    "AWS_ENDPOINT_URL",
    "AWS_ENDPOINT_URL_S3",
    "AWS_IGNORE_CONFIGURED_ENDPOINT_URLS",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "S3QUIRKS_DISABLE",
)


@pytest.fixture(autouse=True)
def aws_config_file(monkeypatch, tmp_path):
    """Isolate every test from the developer's real AWS env vars and ~/.aws files."""
    for name in AWS_ENV:
        monkeypatch.delenv(name, raising=False)
    config_file = tmp_path / "config"
    config_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config_file))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setattr(boto3, "DEFAULT_SESSION", None)
    return config_file


@pytest.fixture(scope="session")
def ready_server():
    live.wait_until_ready()


@pytest.fixture
def server(ready_server, aws_config_file, monkeypatch):
    """The live server for a journey test, with its credentials in the usual AWS env vars."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", live.VALUES["ACCESS_KEY_ID"])
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", live.VALUES["SECRET_ACCESS_KEY"])
    prefix = f"journey-{secrets.token_hex(6)}/"
    yield live.Server(
        provider=live.VALUES["PROVIDER"],
        endpoint=live.VALUES["ENDPOINT"],
        bucket=live.VALUES["BUCKET"],
        region=live.region(),
        prefix=prefix,
    )
    s3 = live.connect()
    for key in live.keys_under(prefix):
        s3.delete_object(Bucket=live.VALUES["BUCKET"], Key=key)
