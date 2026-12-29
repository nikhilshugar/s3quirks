import datetime
import importlib
import io
import warnings

import boto3
import botocore.session
import pytest
from aws_partitions import PARTITIONS, partition_s3_hosts
from botocore.awsrequest import AWSResponse
from botocore.config import Config

import s3quirks
from s3quirks.aws import AWS_SAMPLE_HOSTS
from s3quirks.factory import (
    FROM_ARGUMENT,
    FROM_CONFIG,
    FROM_ENVIRONMENT,
    FROM_FALLBACK,
    FROM_HOSTNAME,
    FROM_PROFILE,
    FROM_S3QUIRKS,
    resolve,
)
from s3quirks.profiles import Profile

B2 = "https://s3.us-west-004.backblazeb2.com"
R2 = "https://abc123.r2.cloudflarestorage.com"
DO = "https://nyc3.digitaloceanspaces.com"
HF = "https://my-org.s3.hf.co"
CUSTOM = "https://storage.example.net"

# s3quirks.detect is shadowed by the detect() function, so fetch the module itself.
detect_module = importlib.import_module("s3quirks.detect")


def shared_config(path, **values):
    lines = ["[default]"] + [f"{key} = {value}" for key, value in values.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def example_profile(monkeypatch):
    """Replace the bundled profiles with one whose values all differ from the fallback."""
    profile = Profile(
        id="example",
        name="Example Storage",
        last_verified=datetime.date(2026, 12, 10),
        endpoint_patterns=(r"^s3\.example\.com$",),
        default_region="eu-example-1",
        addressing_style="virtual",
        request_checksum_calculation="when_supported",
        response_checksum_validation="when_supported",
        sources=("https://docs.example.com",),
    )
    monkeypatch.setattr(detect_module, "_bundled_profiles", lambda: (profile,))
    return "https://s3.example.com"


# --- region: argument > hostname > env / shared config > profile > us-east-1 ---


def test_region_argument_beats_hostname():
    s3 = s3quirks.client(B2, region_name="eu-central-003")
    assert s3.meta.region_name == "eu-central-003"
    assert resolve(B2, region_name="eu-central-003").sources["region"] == FROM_ARGUMENT


def test_config_region_beats_hostname():
    cfg = s3quirks.config_for(B2, config=Config(region_name="eu-central-003"))
    assert cfg.region_name == "eu-central-003"
    assert resolve(B2, config=Config(region_name="x")).sources["region"] == FROM_CONFIG


def test_hostname_region_beats_aws_region_env(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    s3 = s3quirks.client(B2)
    assert s3.meta.region_name == "us-west-004"
    assert resolve(B2).sources["region"] == FROM_HOSTNAME


def test_hostname_region_beats_aws_default_region_env(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    assert s3quirks.client(DO).meta.region_name == "nyc3"


def test_hostname_region_beats_shared_config(aws_config_file):
    shared_config(aws_config_file, region="us-east-1")
    assert s3quirks.client(B2).meta.region_name == "us-west-004"


@pytest.mark.parametrize("env_var", ["AWS_REGION", "AWS_DEFAULT_REGION"])
def test_env_region_beats_profile_default(monkeypatch, env_var):
    monkeypatch.setenv(env_var, "eu-west-1")
    assert s3quirks.client(R2).meta.region_name == "eu-west-1"
    assert resolve(R2).sources["region"] == FROM_ENVIRONMENT


def test_shared_config_region_beats_profile_default(aws_config_file):
    shared_config(aws_config_file, region="eu-west-1")
    assert s3quirks.client(R2).meta.region_name == "eu-west-1"


def test_aws_region_beats_aws_default_region(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-2")
    assert s3quirks.client(R2).meta.region_name == "eu-west-1"


def test_profile_default_region_beats_fallback():
    assert s3quirks.client(R2).meta.region_name == "auto"
    assert resolve(R2).sources["region"] == FROM_PROFILE


def test_region_fallback():
    s3 = s3quirks.client("https://storage.mycompany.com", provider="minio")
    assert s3.meta.region_name == "us-east-1"
    assert resolve(CUSTOM).sources["region"] == FROM_FALLBACK


# --- checksums: user Config > env / shared config > profile > fallback ---


@pytest.mark.parametrize("name", ["request_checksum_calculation", "response_checksum_validation"])
def test_checksum_fallback(name):
    assert getattr(s3quirks.client(B2).meta.config, name) == "when_required"
    assert resolve(B2).sources[name] == FROM_FALLBACK


@pytest.mark.parametrize("name", ["request_checksum_calculation", "response_checksum_validation"])
def test_checksum_profile_beats_fallback(example_profile, name):
    assert getattr(s3quirks.client(example_profile).meta.config, name) == "when_supported"
    assert resolve(example_profile).sources[name] == FROM_PROFILE


@pytest.mark.parametrize("name", ["request_checksum_calculation", "response_checksum_validation"])
def test_checksum_env_beats_profile(monkeypatch, name):
    monkeypatch.setenv(f"AWS_{name.upper()}", "when_supported")
    assert getattr(s3quirks.client(HF).meta.config, name) == "when_supported"
    assert resolve(HF).sources[name] == FROM_ENVIRONMENT


@pytest.mark.parametrize("name", ["request_checksum_calculation", "response_checksum_validation"])
def test_checksum_shared_config_beats_profile(aws_config_file, name):
    shared_config(aws_config_file, **{name: "when_supported"})
    assert getattr(s3quirks.client(HF).meta.config, name) == "when_supported"


@pytest.mark.parametrize("name", ["request_checksum_calculation", "response_checksum_validation"])
def test_checksum_user_config_beats_env(monkeypatch, name):
    monkeypatch.setenv(f"AWS_{name.upper()}", "when_required")
    s3 = s3quirks.client(HF, config=Config(**{name: "when_supported"}))
    assert getattr(s3.meta.config, name) == "when_supported"
    assert resolve(HF, config=Config(**{name: "x"})).sources[name] == FROM_CONFIG


UPLOADS = {
    "put_object": lambda s3, path: s3.put_object(Bucket="b", Key="k", Body=path.read_bytes()),
    "upload_file": lambda s3, path: s3.upload_file(str(path), "b", "k"),
    "upload_fileobj": lambda s3, path: s3.upload_fileobj(io.BytesIO(path.read_bytes()), "b", "k"),
}


def upload_headers(s3, upload, tmp_path) -> set[str]:
    """The lowercase header names of the PUT that `upload` makes. Nothing is sent."""
    requests = []

    def respond(request, **_):
        requests.append(request)
        response = AWSResponse(request.url, 200, {}, io.BytesIO())
        response._content = b""  # already read
        return response

    s3.meta.events.register("before-send.s3", respond)
    path = tmp_path / "hello.txt"
    path.write_bytes(b"hi")
    UPLOADS[upload](s3, path)
    (put,) = requests
    return {name.lower() for name in put.headers}


@pytest.mark.parametrize("upload", UPLOADS)
@pytest.mark.parametrize("url", [B2, CUSTOM, "http://localhost:9000"])
def test_uploads_send_no_checksum_headers(url, upload, tmp_path):
    # s3transfer before 0.11.2 ignores "when_required" in upload_file() and upload_fileobj().
    s3 = s3quirks.client(url, aws_access_key_id="AKIAS3QUIRKSFAKE0001", aws_secret_access_key="x")
    headers = upload_headers(s3, upload, tmp_path)
    assert "x-amz-trailer" not in headers
    assert not [name for name in headers if "checksum" in name]


@pytest.mark.parametrize("upload", UPLOADS)
def test_plain_boto3_uploads_do_send_a_trailer(upload, tmp_path):
    # So the test above can't pass just because it looks for the wrong header.
    s3 = boto3.client(
        "s3",
        endpoint_url=B2,
        region_name="us-east-1",
        aws_access_key_id="AKIAS3QUIRKSFAKE0001",
        aws_secret_access_key="x",
    )
    assert "x-amz-trailer" in upload_headers(s3, upload, tmp_path)


# --- addressing: user Config > profile > fallback ---


def test_user_addressing_beats_profile():
    s3 = s3quirks.client(DO, config=Config(s3={"addressing_style": "path"}))
    assert s3.meta.config.s3["addressing_style"] == "path"


def test_profile_addressing_beats_fallback(example_profile):
    assert s3quirks.config_for(example_profile).s3 == {"addressing_style": "virtual"}


def test_addressing_fallback():
    assert s3quirks.config_for(B2).s3 == {"addressing_style": "auto"}
    assert s3quirks.config_for("http://localhost:9000").s3 == {"addressing_style": "path"}


def test_user_s3_options_are_kept_next_to_ours():
    cfg = s3quirks.config_for(HF, config=Config(s3={"use_dualstack_endpoint": False}))
    assert cfg.s3 == {"addressing_style": "path", "use_dualstack_endpoint": False}


def test_other_user_config_options_are_kept():
    cfg = s3quirks.config_for(B2, config=Config(retries={"max_attempts": 7}, read_timeout=5))
    assert cfg.retries == {"max_attempts": 7}
    assert cfg.read_timeout == 5
    assert cfg.request_checksum_calculation == "when_required"


def test_sources_are_recorded():
    assert resolve(B2).sources == {
        "region": FROM_HOSTNAME,
        "addressing_style": FROM_FALLBACK,
        "request_checksum_calculation": FROM_FALLBACK,
        "response_checksum_validation": FROM_FALLBACK,
        "signature_version": FROM_S3QUIRKS,
    }


# --- signature version: SigV4 for every non-AWS endpoint, unless the user's config says ---


@pytest.mark.parametrize("url", [B2, R2, DO, HF, CUSTOM, "http://localhost:9000"])
def test_sigv4_for_non_aws_endpoints(url):
    assert s3quirks.config_for(url).signature_version == "s3v4"
    assert resolve(url).signature_version == "s3v4"


def test_user_signature_version_wins():
    cfg = s3quirks.config_for(CUSTOM, config=Config(signature_version="s3"))
    assert cfg.signature_version == "s3"
    assert (
        resolve(CUSTOM, config=Config(signature_version="s3")).sources["signature_version"]
        == FROM_CONFIG
    )


def test_user_unsigned_config_wins():
    cfg = s3quirks.config_for(CUSTOM, config=Config(signature_version=botocore.UNSIGNED))
    assert cfg.signature_version is botocore.UNSIGNED


@pytest.mark.parametrize("url", [CUSTOM, B2, "http://localhost:9000"])
def test_presigned_url_uses_sigv4(url):
    s3 = s3quirks.client(
        url, aws_access_key_id="AKIAS3QUIRKSFAKE0001", aws_secret_access_key="fake"
    )
    presigned = s3.generate_presigned_url(
        "get_object", Params={"Bucket": "my-bucket", "Key": "a.txt"}, ExpiresIn=60
    )
    assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in presigned
    assert "AWSAccessKeyId=" not in presigned  # the SigV2 form


def test_aws_signature_version_untouched():
    s3 = s3quirks.client(
        "https://s3.us-east-1.amazonaws.com",
        aws_access_key_id="AKIAS3QUIRKSFAKE0001",
        aws_secret_access_key="fake",
    )
    plain = boto3.client(
        "s3",
        endpoint_url="https://s3.us-east-1.amazonaws.com",
        aws_access_key_id="AKIAS3QUIRKSFAKE0001",
        aws_secret_access_key="fake",
    )
    # Whatever botocore picks for AWS by itself, s3quirks picks the same.
    assert s3.meta.config.signature_version == plain.meta.config.signature_version
    assert s3quirks.config_for("https://s3.us-east-1.amazonaws.com").signature_version is None


# --- forcing a provider ---


def test_forced_provider_on_custom_domain():
    settings = resolve("https://storage.mycompany.com", provider="minio")
    assert settings.profile.id == "minio"
    assert settings.addressing_style == "path"
    assert settings.sources["addressing_style"] == FROM_PROFILE


def test_forced_provider_aws_changes_nothing():
    assert resolve(CUSTOM, provider="aws").changes_nothing


def test_unknown_provider_rejected():
    with pytest.raises(ValueError, match="unknown provider 'nope'"):
        s3quirks.config_for(CUSTOM, provider="nope")


def test_provider_without_endpoint_rejected():
    with pytest.raises(ValueError, match="needs an endpoint_url"):
        s3quirks.client(provider="minio")


def test_provider_on_aws_endpoint_rejected():
    with pytest.raises(ValueError, match="never changes AWS settings"):
        s3quirks.config_for("https://s3.us-east-1.amazonaws.com", provider="minio")


def test_botocore_session_accepted(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    s3 = s3quirks.client(R2, session=botocore.session.get_session())
    assert s3.meta.region_name == "eu-west-1"


# --- S2: AWS endpoints get no changes ---


def assert_untouched(cfg):
    assert cfg.region_name is None
    assert cfg.s3 is None
    assert cfg.request_checksum_calculation is None
    assert cfg.response_checksum_validation is None
    assert cfg.signature_version is None


def test_no_endpoint_changes_nothing():
    assert_untouched(s3quirks.config_for(None))
    assert s3quirks.client().meta.config.request_checksum_calculation == "when_supported"
    assert resolve(None).changes_nothing


@pytest.mark.parametrize("host", AWS_SAMPLE_HOSTS)
def test_aws_endpoints_change_nothing(host):
    url = f"https://{host}"
    assert_untouched(s3quirks.config_for(url))
    user_config = Config(read_timeout=5)
    assert s3quirks.config_for(url, config=user_config) is user_config
    s3 = s3quirks.client(url)
    assert s3.meta.config.request_checksum_calculation == "when_supported"
    assert s3.meta.config.response_checksum_validation == "when_supported"


@pytest.mark.parametrize("partition", PARTITIONS, ids=lambda p: p["id"])
def test_every_partition_s3_host_changes_nothing(partition):
    # S2: the regional and dualstack S3 hostnames of every AWS partition, including the
    # European Sovereign Cloud and the isolated partitions outside amazonaws.com.
    user_config = Config(read_timeout=5)
    for host in partition_s3_hosts(partition):
        url = f"https://{host}"
        assert resolve(url).changes_nothing, host
        assert_untouched(s3quirks.config_for(url))
        assert s3quirks.config_for(url, config=user_config) is user_config


@pytest.mark.parametrize(
    "url", ["https://s3.eusc-de-east-1.amazonaws.eu", "https://s3.us-iso-east-1.c2s.ic.gov"]
)
def test_client_for_partition_outside_amazonaws_com_changes_nothing(url):
    ours = s3quirks.client(url).meta
    plain = boto3.client("s3", endpoint_url=url).meta
    assert ours.config.request_checksum_calculation == "when_supported"
    assert ours.config.response_checksum_validation == "when_supported"
    for name in ("signature_version", "s3", "region_name"):
        assert getattr(ours.config, name) == getattr(plain.config, name), name
    assert ours.region_name == plain.region_name


def test_aws_endpoint_ignores_env_region_logic(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-1")
    assert s3quirks.client("https://s3.eu-west-1.amazonaws.com").meta.region_name == "eu-west-1"
    assert resolve("https://s3.eu-west-1.amazonaws.com").changes_nothing


# --- S6: TLS ---


# Nothing connects to these: only a Config is built.
@pytest.mark.parametrize("url", ["http://storage.example.net", "http://8.8.8.8:9000"])
def test_warns_on_public_http(url):
    with pytest.warns(UserWarning, match="plain http://"):
        s3quirks.config_for(url)


def test_client_warns_on_public_http():
    with pytest.warns(UserWarning, match="plain http://"):
        s3quirks.client("http://storage.example.net")


@pytest.mark.parametrize(
    "url",
    [
        "https://storage.example.net",
        "http://localhost:9000",
        "http://127.0.0.1:9000",
        "http://10.0.0.5",
        "http://172.16.0.9",
        "http://192.168.1.10:9000",
        "http://[::1]:9000",
    ],
)
def test_no_warning_for_https_or_local_http(url):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        s3quirks.config_for(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://FAKEKEYID:fake-secret-value@storage.example.net",
        "https://FAKEKEYID:fake-secret-value@s3.us-west-004.backblazeb2.com",
        "https://FAKEKEYID:fake-secret-value@bad_host.example.com",
        "https://FAKEKEYID@s3.us-east-1.amazonaws.com",
    ],
)
@pytest.mark.parametrize("build", [s3quirks.config_for, s3quirks.client], ids=["config", "client"])
def test_userinfo_in_endpoint_rejected(url, build):
    # S3: credentials in the URL would end up in botocore's messages ("Invalid endpoint: ...").
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")
        with pytest.raises(ValueError, match="must not contain a username or password") as info:
            build(url)
    for text in [str(info.value), *(str(w.message) for w in record)]:
        assert "FAKEKEYID" not in text
        assert "fake-secret-value" not in text


@pytest.fixture
def captured_client_kwargs(monkeypatch):
    calls = []
    real_client = boto3.session.Session.client

    def recording_client(self, service_name, **kwargs):
        calls.append((service_name, kwargs))
        return real_client(self, service_name, **kwargs)

    monkeypatch.setattr(boto3.session.Session, "client", recording_client)
    return calls


def test_tls_verification_never_disabled(captured_client_kwargs):
    s3quirks.client(HF)
    s3quirks.client("http://localhost:9000")
    for _, kwargs in captured_client_kwargs:
        assert "verify" not in kwargs


def test_user_verify_passes_through(captured_client_kwargs):
    s3quirks.client(HF, verify="ca-bundle.pem")
    assert captured_client_kwargs[0][1]["verify"] == "ca-bundle.pem"


# --- S7: kill switch ---


def test_kill_switch_config_for(monkeypatch):
    monkeypatch.setenv("S3QUIRKS_DISABLE", "1")
    user_config = Config(read_timeout=5)
    assert s3quirks.config_for(B2, config=user_config) is user_config
    assert_untouched(s3quirks.config_for(B2))


def test_kill_switch_client_is_plain_boto3(monkeypatch, captured_client_kwargs):
    monkeypatch.setenv("S3QUIRKS_DISABLE", "1")
    s3quirks.client(B2, region_name="r", use_ssl=True)
    assert captured_client_kwargs == [
        ("s3", {"endpoint_url": B2, "region_name": "r", "config": None, "use_ssl": True})
    ]


def test_kill_switch_real_client(monkeypatch):
    monkeypatch.setenv("S3QUIRKS_DISABLE", "1")
    s3 = s3quirks.client(B2)
    assert s3.meta.config.request_checksum_calculation == "when_supported"
    assert s3.meta.region_name != "us-west-004"


def test_kill_switch_skips_http_warning(monkeypatch):
    monkeypatch.setenv("S3QUIRKS_DISABLE", "1")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        s3quirks.config_for("http://storage.example.net")
        s3quirks.client("http://storage.example.net")


def test_kill_switch_resolve_changes_nothing(monkeypatch):
    monkeypatch.setenv("S3QUIRKS_DISABLE", "1")
    assert resolve(B2).changes_nothing


@pytest.mark.parametrize("value", ["0", "", "true", "yes"])
def test_kill_switch_only_for_exactly_1(monkeypatch, value):
    monkeypatch.setenv("S3QUIRKS_DISABLE", value)
    assert s3quirks.config_for(B2).request_checksum_calculation == "when_required"
