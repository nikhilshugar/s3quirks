"""django_options() and s3fs_options(), without the libraries they are for.

test_django_storages.py and test_aio.py pass the same options to the real libraries.
"""

import json
import warnings

import pytest
from aws_partitions import PARTITIONS, partition_s3_hosts
from botocore.config import Config

import s3quirks
from s3quirks.aws import AWS_SAMPLE_HOSTS

B2 = "https://s3.us-west-004.backblazeb2.com"
R2 = "https://abc123.r2.cloudflarestorage.com"
DO = "https://nyc3.digitaloceanspaces.com"
CUSTOM = "https://storage.example.net"

HELPERS = [s3quirks.django_options, s3quirks.s3fs_options]
both_helpers = pytest.mark.parametrize("helper", HELPERS, ids=lambda h: h.__name__)

FAKE_SECRETS = {
    "AWS_ACCESS_KEY_ID": "AKIAS3QUIRKSFAKE0001",
    "AWS_SECRET_ACCESS_KEY": "fake-secret-access-key",
    "AWS_SESSION_TOKEN": "fake-session-token",
}


def region(options: dict) -> str | None:
    """The region in either helper's options."""
    return options.get("region_name") or options.get("client_kwargs", {}).get("region_name")


def everything_in(options: dict) -> str:
    """All of the options as text, including what is inside the Config."""
    return repr(options) + repr(vars(options.get("client_config", Config())))


# --- shape ---


def test_django_options_shape():
    options = s3quirks.django_options(DO)
    assert set(options) == {"endpoint_url", "region_name", "client_config"}
    assert options["endpoint_url"] == DO
    assert options["region_name"] == "nyc3"
    config = options["client_config"]
    # django-storages ignores its own options for these two when client_config is set.
    assert config.s3 == {"addressing_style": "virtual"}
    assert config.signature_version == "s3v4"
    assert config.request_checksum_calculation == "when_supported"
    assert config.response_checksum_validation == "when_supported"


def test_s3fs_options_shape():
    options = s3quirks.s3fs_options(DO)
    assert options == {
        "endpoint_url": DO,
        "client_kwargs": {"region_name": "nyc3"},
        "config_kwargs": {
            "signature_version": "s3v4",
            "s3": {"addressing_style": "virtual"},
            "request_checksum_calculation": "when_supported",
            "response_checksum_validation": "when_supported",
        },
    }
    assert json.loads(json.dumps(options)) == options  # plain data, safe to send to workers


# --- precedence ---


@both_helpers
def test_region_order(monkeypatch, helper):
    assert region(helper(R2)) == "auto"  # profile
    assert region(helper(CUSTOM)) == "us-east-1"  # fallback
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    assert region(helper(R2)) == "eu-west-1"  # environment beats profile
    assert region(helper(B2)) == "us-west-004"  # hostname beats environment
    assert region(helper(B2, region_name="eu-central-003")) == "eu-central-003"


@both_helpers
def test_forced_provider(helper):
    options = helper("https://storage.mycompany.com", provider="minio")
    s3 = (
        options["client_config"].s3
        if "client_config" in options
        else options["config_kwargs"]["s3"]
    )
    assert s3 == {"addressing_style": "path"}


def test_django_user_config_wins(monkeypatch):
    monkeypatch.setenv("AWS_REQUEST_CHECKSUM_CALCULATION", "when_required")
    user_config = Config(
        region_name="eu-central-003",
        signature_version="s3",
        request_checksum_calculation="when_supported",
        s3={"addressing_style": "path"},
        proxies={"https": "proxy.example.net:3128"},
    )
    options = s3quirks.django_options(DO, config=user_config)
    assert options["region_name"] == "eu-central-003"
    config = options["client_config"]
    assert config.signature_version == "s3"
    assert config.request_checksum_calculation == "when_supported"
    assert config.response_checksum_validation == "when_supported"
    assert config.s3 == {"addressing_style": "path"}
    assert config.proxies == {"https": "proxy.example.net:3128"}


def test_django_leaves_checksum_env_to_botocore(monkeypatch):
    monkeypatch.setenv("AWS_REQUEST_CHECKSUM_CALCULATION", "when_supported")
    config = s3quirks.django_options(B2)["client_config"]
    assert config.request_checksum_calculation is None  # botocore reads the env var
    assert config.response_checksum_validation == "when_required"


def test_s3fs_checksum_env_beats_profile(monkeypatch):
    monkeypatch.setenv("AWS_REQUEST_CHECKSUM_CALCULATION", "when_supported")
    config = s3quirks.s3fs_options(B2)["config_kwargs"]
    assert config["request_checksum_calculation"] == "when_supported"
    assert config["response_checksum_validation"] == "when_required"


# --- S2 and S7: AWS endpoints and the kill switch give back only what the user passed ---


def assert_only_user_values(url):
    expected = {"endpoint_url": url} if url else {}
    assert s3quirks.django_options(url) == expected
    assert s3quirks.s3fs_options(url) == expected

    config = Config(read_timeout=5)
    options = s3quirks.django_options(url, region_name="eu-west-1", config=config)
    assert options == {**expected, "region_name": "eu-west-1", "client_config": config}
    assert options["client_config"] is config
    options = s3quirks.s3fs_options(url, region_name="eu-west-1")
    assert options == {**expected, "client_kwargs": {"region_name": "eu-west-1"}}


@pytest.mark.parametrize("host", [None, *AWS_SAMPLE_HOSTS])
def test_aws_changes_nothing(monkeypatch, host):
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    assert_only_user_values(host and f"https://{host}")


@pytest.mark.parametrize("partition", PARTITIONS, ids=lambda p: p["id"])
def test_every_aws_partition_changes_nothing(partition):
    for host in partition_s3_hosts(partition):
        url = f"https://{host}"
        assert s3quirks.django_options(url) == {"endpoint_url": url}
        assert s3quirks.s3fs_options(url) == {"endpoint_url": url}


@pytest.mark.parametrize("url", [None, B2, "http://storage.example.net"])
def test_kill_switch_changes_nothing(monkeypatch, url):
    monkeypatch.setenv("S3QUIRKS_DISABLE", "1")
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # no http:// warning either
        assert_only_user_values(url)


# --- S1, S3, S6, S11 ---


@both_helpers
@pytest.mark.parametrize(
    "url",
    [
        "https://FAKEKEYID:fake-secret-value@s3.us-west-004.backblazeb2.com",
        "http://FAKEKEYID:fake-secret-value@storage.example.net",
        "https://FAKEKEYID:fake-secret-value@s3.us-east-1.amazonaws.com",
        "https://FAKEKEYID:fake/secret-value@storage.example.net",
    ],
)
def test_userinfo_rejected_without_echo(helper, url):
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        with pytest.raises(ValueError) as info:
            helper(url)
    for text in [str(info.value), *(str(w.message) for w in record)]:
        assert "FAKEKEYID" not in text
        assert "secret-value" not in text


@both_helpers
def test_look_alike_host_is_not_aws(helper):
    assert region(helper("https://s3.amazonaws.com.evil.example")) == "us-east-1"


@both_helpers
def test_warns_on_public_http_at_the_callers_line(helper):
    with pytest.warns(UserWarning, match="plain http://") as record:
        options = helper("http://storage.example.net")
    assert record[0].filename == __file__
    assert "verify" not in everything_in(options)


@both_helpers
@pytest.mark.parametrize("url", [None, B2, CUSTOM, "https://s3.us-east-1.amazonaws.com"])
@pytest.mark.parametrize("source", ["env", "credentials file"])
def test_s11_no_credentials_in_options(monkeypatch, tmp_path, helper, url, source):
    if source == "env":
        for name, value in FAKE_SECRETS.items():
            monkeypatch.setenv(name, value)
    else:  # conftest points AWS_SHARED_CREDENTIALS_FILE here
        lines = [f"{name.lower()} = {value}" for name, value in FAKE_SECRETS.items()]
        (tmp_path / "credentials").write_text("\n".join(["[default]", *lines]), encoding="utf-8")
    text = everything_in(helper(url))
    for secret in FAKE_SECRETS.values():
        assert secret not in text
