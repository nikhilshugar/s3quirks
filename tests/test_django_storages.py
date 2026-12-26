"""django_options() with the real django-storages or django-storages-s3. No network.

Both install a package called "storages", so each has its own dependency group. Run once per
group (skipped in the normal test run):

    uv run --isolated --group django-storages pytest tests/test_django_storages.py
    uv run --isolated --python 3.14 --group django-storages-s3 pytest tests/test_django_storages.py

With S3QUIRKS_IT_REQUIRED=1 (set in CI), a missing package fails instead of skipping.
"""

import importlib.util
import io
import os

import pytest
from botocore.awsrequest import AWSResponse
from botocore.config import Config
from readme import run_example

import s3quirks

if os.environ.get("S3QUIRKS_IT_REQUIRED") != "1":
    pytest.importorskip("storages", reason="needs a django-storages dependency group")

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage.handler import StorageHandler

DJANGO_STORAGES = "storages.backends.s3.S3Storage"
DJANGO_STORAGES_S3 = "storages.s3.S3Storage"
BACKEND = DJANGO_STORAGES if importlib.util.find_spec("storages.backends") else DJANGO_STORAGES_S3

B2 = "https://s3.us-west-004.backblazeb2.com"
DO = "https://nyc3.digitaloceanspaces.com"
AWS = "https://s3.eu-west-1.amazonaws.com"

if not settings.configured:
    settings.configure()


@pytest.fixture(autouse=True)
def fake_credentials(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAS3QUIRKSFAKE0001")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fake")


def storage_for(options: dict):
    """The storage Django builds from a STORAGES entry with these OPTIONS."""
    entry = {"BACKEND": BACKEND, "OPTIONS": {"bucket_name": "my-bucket", **options}}
    return StorageHandler({"default": entry})["default"]


def client_of(storage):
    return storage.connection.meta.client


def client_settings(storage) -> dict:
    meta = client_of(storage).meta
    names = (
        "s3",
        "signature_version",
        "request_checksum_calculation",
        "response_checksum_validation",
        "read_timeout",
        "proxies",
    )
    return {
        "endpoint_url": meta.endpoint_url,
        "region_name": meta.region_name,
        **{name: getattr(meta.config, name) for name in names},
    }


def test_client_gets_every_setting():
    found = client_settings(storage_for(s3quirks.django_options(DO)))
    assert found["endpoint_url"] == DO
    assert found["region_name"] == "nyc3"
    assert found["s3"]["addressing_style"] == "virtual"
    assert found["signature_version"] == "s3v4"
    assert found["request_checksum_calculation"] == "when_supported"
    assert found["response_checksum_validation"] == "when_supported"


def test_forced_provider_and_user_config():
    options = s3quirks.django_options(
        "https://storage.mycompany.com",
        provider="minio",
        region_name="eu-example-1",
        config=Config(read_timeout=5, response_checksum_validation="when_supported"),
    )
    found = client_settings(storage_for(options))
    assert found["region_name"] == "eu-example-1"
    assert found["s3"]["addressing_style"] == "path"
    assert found["read_timeout"] == 5
    assert found["response_checksum_validation"] == "when_supported"


def test_checksum_env_var_reaches_the_client(monkeypatch):
    monkeypatch.setenv("AWS_REQUEST_CHECKSUM_CALCULATION", "when_supported")
    found = client_settings(storage_for(s3quirks.django_options(B2)))
    assert found["request_checksum_calculation"] == "when_supported"


def test_signed_url():
    url = storage_for(s3quirks.django_options(DO)).url("a.txt")
    assert url.startswith("https://my-bucket.nyc3.digitaloceanspaces.com/a.txt?")
    assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in url
    assert "%2Fnyc3%2Fs3%2Faws4_request" in url


@pytest.mark.parametrize(
    ("options", "sends_checksum"),
    [(s3quirks.django_options(B2), False), ({"endpoint_url": B2}, True)],
    ids=["s3quirks", "plain"],
)
def test_default_checksum_headers_on_upload(options, sends_checksum):
    storage = storage_for(options)
    requests = []

    def respond(request, **_):  # answers the request, so nothing is sent
        requests.append(request)
        response = AWSResponse(request.url, 200, {}, io.BytesIO())
        response._content = b""  # already read
        return response

    client = client_of(storage)
    client.meta.events.register("before-send.s3.PutObject", respond)
    client.meta.events.register("before-send.s3.HeadObject", respond)
    storage.save("a.txt", ContentFile(b"hi"))
    (put,) = [request for request in requests if request.method == "PUT"]
    headers = " ".join(put.headers).lower()
    assert ("x-amz-checksum" in headers or "x-amz-trailer" in headers) == sends_checksum


@pytest.mark.parametrize("disabled", [False, True])
def test_aws_and_kill_switch_match_a_plain_storage(monkeypatch, disabled):
    url = B2 if disabled else AWS
    if disabled:
        monkeypatch.setenv("S3QUIRKS_DISABLE", "1")
    ours = client_settings(storage_for(s3quirks.django_options(url)))
    assert ours == client_settings(storage_for({"endpoint_url": url}))
    assert ours["request_checksum_calculation"] == "when_supported"


def test_readme_example():
    entries = run_example("Use with Django")["STORAGES"]
    assert entries["default"]["BACKEND"] == DJANGO_STORAGES
    entries["default"]["BACKEND"] = BACKEND  # the README names the other one in the text
    storage = StorageHandler(entries)["default"]
    assert storage.bucket_name == "my-bucket"
    assert client_settings(storage)["region_name"] == "us-west-004"
