"""s3fs_options() with the real s3fs, and config_for() with the real aiobotocore. No network.

aiobotocore needs an older botocore than the normal test run uses, so it has its own
dependency group (skipped in the normal test run):

    uv run --isolated --no-dev --group aio pytest tests/test_aio.py

With S3QUIRKS_IT_REQUIRED=1 (set in CI), a missing package fails instead of skipping.
"""

import asyncio
import os
import sys
import types

import pytest
from botocore.config import Config
from readme import run_example, section

import s3quirks

if os.environ.get("S3QUIRKS_IT_REQUIRED") != "1":
    pytest.importorskip("aiobotocore", reason="needs the aio dependency group")

import fsspec
import s3fs
from aiobotocore.awsrequest import AioAWSResponse
from aiobotocore.config import AioConfig
from aiobotocore.httpsession import AIOHTTPSession
from aiobotocore.session import get_session

B2 = "https://s3.us-west-004.backblazeb2.com"
DO = "https://nyc3.digitaloceanspaces.com"
AWS = "https://s3.eu-west-1.amazonaws.com"
CSV = b"a,b\n1,2\n"


@pytest.fixture(autouse=True)
def fake_credentials(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAS3QUIRKSFAKE0001")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fake")
    s3fs.S3FileSystem.clear_instance_cache()  # instances are cached by their arguments


class FakeBody:
    """What aiobotocore needs from an aiohttp response body."""

    def __init__(self, data: bytes):
        self.data = data
        self.content = self

    async def read(self, amount: int = -1) -> bytes:
        amount = len(self.data) if amount is None or amount < 0 else amount
        chunk, self.data = self.data[:amount], self.data[amount:]
        return chunk

    def close(self):
        pass


@pytest.fixture
def sent(monkeypatch):
    """Answers every request with a small CSV object instead of sending it."""
    requests = []

    async def send(self, request):
        requests.append(request)
        data = CSV if request.method == "GET" else b""
        size = len(CSV) if request.method in ("GET", "HEAD") else 0
        headers = {
            "content-length": str(size),
            "etag": '"abc"',
            "last-modified": "Thu, 10 Dec 2026 00:00:00 GMT",
        }
        return AioAWSResponse(request.url, 200, headers, FakeBody(data))

    monkeypatch.setattr(AIOHTTPSession, "send", send)
    return requests


def client_settings(client) -> dict:
    names = (
        "s3",
        "signature_version",
        "request_checksum_calculation",
        "response_checksum_validation",
    )
    return {
        "endpoint_url": client.meta.endpoint_url,
        "region_name": client.meta.region_name,
        **{name: getattr(client.meta.config, name) for name in names},
    }


def s3fs_settings(options: dict) -> dict:
    return client_settings(s3fs.S3FileSystem(**options).s3)


def aio_client(use, **kwargs):
    """Create an aiobotocore client and return use(client)."""

    async def run():
        async with get_session().create_client("s3", **kwargs) as client:
            return use(client)

    return asyncio.run(run())


def assert_spaces_settings(found: dict):
    assert found["endpoint_url"] == DO
    assert found["region_name"] == "nyc3"
    assert found["s3"]["addressing_style"] == "virtual"
    assert found["signature_version"] == "s3v4"
    assert found["request_checksum_calculation"] == "when_supported"
    assert found["response_checksum_validation"] == "when_supported"


# --- s3fs ---


def test_s3fs_client_gets_every_setting():
    assert_spaces_settings(s3fs_settings(s3quirks.s3fs_options(DO)))


def test_s3fs_forced_provider_and_region():
    found = s3fs_settings(
        s3quirks.s3fs_options(
            "https://storage.mycompany.com", provider="minio", region_name="eu-example-1"
        )
    )
    assert found["region_name"] == "eu-example-1"
    assert found["s3"]["addressing_style"] == "path"


@pytest.mark.parametrize("disabled", [False, True])
def test_s3fs_aws_and_kill_switch_match_plain_s3fs(monkeypatch, disabled):
    url = B2 if disabled else AWS
    if disabled:
        monkeypatch.setenv("S3QUIRKS_DISABLE", "1")
    ours = s3fs_settings(s3quirks.s3fs_options(url))
    s3fs.S3FileSystem.clear_instance_cache()
    assert ours == s3fs_settings({"endpoint_url": url})
    assert ours["request_checksum_calculation"] == "when_supported"


@pytest.mark.parametrize(
    ("options", "sends_checksum"),
    [(s3quirks.s3fs_options(B2), False), ({"endpoint_url": B2}, True)],
    ids=["s3quirks", "plain"],
)
def test_s3fs_default_checksum_headers_on_upload(sent, options, sends_checksum):
    fs = s3fs.S3FileSystem(**options)
    fs.pipe_file("my-bucket/a.txt", b"hi")
    (put,) = [request for request in sent if request.method == "PUT"]
    headers = " ".join(put.headers).lower()
    assert ("x-amz-checksum" in headers or "x-amz-trailer" in headers) == sends_checksum


def test_readme_pandas_example(monkeypatch, sent):
    # pandas isn't a test dependency. This does what it does with an s3:// path: pass
    # storage_options to fsspec, which gives them to s3fs.
    def read_csv(path, storage_options):
        with fsspec.open(path, "rb", **storage_options) as file:
            return file.read()

    monkeypatch.setitem(sys.modules, "pandas", types.SimpleNamespace(read_csv=read_csv))
    example = run_example("Use with pandas")
    assert example["df"] == CSV
    assert client_settings(example["fs"].s3)["region_name"] == "us-west-004"
    assert "GET" in {request.method for request in sent}
    assert {request.url for request in sent} == {f"{B2}/my-bucket/data.csv"}


# --- aiobotocore ---


def test_aiobotocore_client_gets_every_setting():
    config = s3quirks.config_for(DO)
    assert_spaces_settings(aio_client(client_settings, endpoint_url=DO, config=config))


def test_user_aio_config_keeps_its_async_options():
    user_config = AioConfig(connector_args={"force_close": True}, read_timeout=5)
    config = s3quirks.config_for(DO, config=user_config)
    assert isinstance(config, AioConfig)
    assert config.connector_args["force_close"] is True
    client_config = aio_client(lambda c: c.meta.config, endpoint_url=DO, config=config)
    assert client_config.connector_args["force_close"] is True
    assert client_config.read_timeout == 5
    assert client_config.request_checksum_calculation == "when_supported"


@pytest.mark.parametrize("user_config", [None, Config(read_timeout=5)])
@pytest.mark.parametrize("disabled", [False, True])
def test_aiobotocore_aws_and_kill_switch_match_plain(monkeypatch, disabled, user_config):
    url = B2 if disabled else AWS
    if disabled:
        monkeypatch.setenv("S3QUIRKS_DISABLE", "1")
    config = s3quirks.config_for(url, config=user_config)
    ours = aio_client(client_settings, endpoint_url=url, config=config)
    assert ours == aio_client(client_settings, endpoint_url=url, config=user_config)
    assert ours["request_checksum_calculation"] == "when_supported"


def test_readme_aiobotocore_example(sent):
    assert "asyncio.run(main())" in section("Use with aiobotocore")
    run_example("Use with aiobotocore")
    (put,) = sent
    assert put.method == "PUT"
    assert put.url == f"{B2}/my-bucket/hello.txt"
    assert "/us-west-004/s3/aws4_request" in put.headers["Authorization"].decode()
    assert not any(name.lower().startswith("x-amz-checksum") for name in put.headers)
