"""`s3quirks aws-profile`: the block it prints, and what botocore and boto3 make of it."""

import io
import json
import warnings

import boto3
import pytest
from aws_partitions import PARTITIONS, partition_s3_hosts
from botocore.awsrequest import AWSResponse
from botocore.configloader import load_config
from readme import section

import s3quirks
from s3quirks import cli
from s3quirks.aws import AWS_SAMPLE_HOSTS
from s3quirks.profiles import load_profiles

CUSTOM = "https://storage.example.net"
STORJ = "https://gateway.storjshare.io"
# Every bundled provider except aws, and the generic fallback. Self-hosted ones need --provider.
ENDPOINTS = {
    "cloudflare-r2": "https://abc123.r2.cloudflarestorage.com",
    "backblaze-b2": "https://s3.us-west-004.backblazeb2.com",
    "digitalocean-spaces": "https://nyc3.digitaloceanspaces.com",
    "hetzner": "https://fsn1.your-objectstorage.com",
    "scaleway": "https://s3.fr-par.scw.cloud",
    "ovhcloud": "https://s3.gra.io.cloud.ovh.net",
    "akamai-linode": "https://us-ord-1.linodeobjects.com",
    "storj": STORJ,
    "minio": "https://storage.mycompany.com",
    "ceph-rgw": "http://10.0.0.5:7480",
    "garage": "http://localhost:3900",
    "seaweedfs": "http://localhost:8333/base/path",
    "huggingface": "https://s3.hf.co/my-org",
    "custom": CUSTOM,
}
every_provider = pytest.mark.parametrize("provider", ENDPOINTS)

FAKE_SECRETS = {
    "AWS_ACCESS_KEY_ID": "AKIAS3QUIRKSFAKE0001",
    "AWS_SECRET_ACCESS_KEY": "fake-secret-access-key",
    "AWS_SESSION_TOKEN": "fake-session-token",
}


@pytest.fixture
def run(capsys):
    """Run `s3quirks aws-profile` and return (exit code, stdout, stderr)."""

    def run(*argv, command="aws-profile"):
        try:
            code = cli.main([command, *argv])
        except SystemExit as e:  # argparse exits on its own errors
            code = e.code
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run


def arguments(provider, name="work"):
    return [ENDPOINTS[provider], "--provider", provider, "--name", name]


def comments(text):
    return [line for line in text.splitlines() if line.startswith("#")]


def test_every_provider_has_an_endpoint_here():
    assert set(ENDPOINTS) == {*load_profiles(), "custom"} - {"aws"}


# --- the block ---


def test_the_whole_output(run):
    code, out, err = run(STORJ, "--name", "storj")
    assert (code, err) == (0, "")
    assert out == (
        "# Settings for Storj (storj). Paste them into ~/.aws/config.\n"
        "# Credentials are not included. To add yours: aws configure --profile storj\n"
        "# Left out: signature_version = s3v4, which s3quirks.client() also sets. The AWS SDK and "
        "AWS CLI docs have no key for it.\n"
        "# Warning: Storj's docs say when_required may not work, and prefer a downgrade: only "
        "boto3 up to 1.35.99 works normally, and the AWS CLI is affected too.\n"
        "[profile storj]\n"
        "region = us-east-1\n"
        "request_checksum_calculation = when_required\n"
        "response_checksum_validation = when_required\n"
        "services = s3quirks-storj\n"
        "s3 =\n"
        "  addressing_style = path\n"
        "\n"
        "[services s3quirks-storj]\n"
        "s3 =\n"
        "  endpoint_url = https://gateway.storjshare.io\n"
    )


@every_provider
def test_botocore_parses_the_block(run, aws_config_file, provider):
    code, out, _ = run(*arguments(provider))
    assert code == 0
    assert out.isascii()
    detected = json.loads(
        run(ENDPOINTS[provider], "--provider", provider, "--json", command="detect")[1]
    )["settings"]

    aws_config_file.write_text(out, encoding="utf-8")
    parsed = load_config(str(aws_config_file))
    # Exactly the documented keys, with the values that `detect` shows.
    assert parsed["profiles"] == {
        "work": {
            "region": detected["region"]["value"],
            "request_checksum_calculation": detected["request_checksum_calculation"]["value"],
            "response_checksum_validation": detected["response_checksum_validation"]["value"],
            "services": "s3quirks-work",
            "s3": {"addressing_style": detected["addressing_style"]["value"]},
        }
    }
    assert parsed["services"] == {"s3quirks-work": {"s3": {"endpoint_url": ENDPOINTS[provider]}}}


class EmptyBody(io.BytesIO):
    def stream(self, **kwargs):
        yield b""


def sent_by(s3) -> dict:
    """What `s3` sends for an upload and a download: URLs, signing scope, checksum headers."""
    sent = {}

    def record(request, event_name, **kwargs):
        headers = {k.lower(): v for k, v in request.headers.items()}
        authorization = headers["authorization"]
        if isinstance(authorization, bytes):
            authorization = authorization.decode()
        scope = authorization.split("Credential=")[1].split(",")[0].split("/")[2:]
        checksums = sorted(k for k in headers if "checksum" in k or k == "x-amz-trailer")
        sent[event_name] = (request.url, scope, checksums)
        return AWSResponse(request.url, 200, {}, EmptyBody())

    s3.meta.events.register("before-send.s3.PutObject", record)
    s3.meta.events.register("before-send.s3.HeadObject", record)
    s3.put_object(Bucket="my-bucket", Key="a.txt", Body=b"hi")
    s3.head_object(Bucket="my-bucket", Key="a.txt")
    assert len(sent) == 2
    return sent


@every_provider
def test_plain_boto3_with_the_profile_matches_our_client(
    run, aws_config_file, tmp_path, provider, monkeypatch
):
    endpoint = ENDPOINTS[provider]
    for name, value in FAKE_SECRETS.items():
        monkeypatch.setenv(name, value)
    ours = s3quirks.client(endpoint, provider=provider)

    aws_config_file.write_text(run(*arguments(provider))[1], encoding="utf-8")
    keys = "".join(f"{name.lower()} = {value}\n" for name, value in FAKE_SECRETS.items())
    (tmp_path / "credentials").write_text(f"[work]\n{keys}", encoding="utf-8")
    plain = boto3.session.Session(profile_name="work").client("s3")

    assert plain.meta.endpoint_url == ours.meta.endpoint_url == endpoint
    assert plain.meta.region_name == ours.meta.region_name
    for name in ("s3", "request_checksum_calculation", "response_checksum_validation"):
        value = getattr(plain.meta.config, name)
        assert value is not None and value == getattr(ours.meta.config, name), name
    assert sent_by(plain) == sent_by(ours)


def test_left_out_setting_is_named(run):
    out = run(CUSTOM, "--name", "work")[1]
    assert "signature_version" in "".join(comments(out))
    assert "signature_version" not in "".join(set(out.splitlines()) - set(comments(out)))
    data = json.loads(run(CUSTOM, "--name", "work", "--json")[1])
    assert data["left_out"] == ["signature_version"]


@every_provider
def test_warning_when_the_docs_say_the_workaround_may_not_be_enough(run, provider):
    found = [c for c in comments(run(*arguments(provider))[1]) if c.startswith("# Warning: ")]
    assert len(found) == (1 if provider in ("storj", "akamai-linode") else 0)


def test_default_profile_has_its_own_section_form(run, aws_config_file):
    out = run(CUSTOM, "--name", "default")[1]
    assert "\n[default]\n" in out and "[profile" not in out
    aws_config_file.write_text(out, encoding="utf-8")
    assert boto3.session.Session().client("s3").meta.endpoint_url == CUSTOM


def test_region_option_wins_over_the_hostname(run):
    endpoint = ENDPOINTS["backblaze-b2"]
    assert "\nregion = us-west-004\n" in run(endpoint, "--name", "b2")[1]
    assert "\nregion = eu-1\n" in run(endpoint, "--name", "b2", "--region", "eu-1")[1]


def test_json(run):
    code, out, _ = run(STORJ, "--name", "storj", "--json")
    data = json.loads(out)
    assert code == 0
    assert data["endpoint_host"] == "gateway.storjshare.io"
    assert data["provider"]["id"] == "storj"
    assert data["name"] == "storj"
    assert data["changes_nothing"] is False
    assert data["settings"]["addressing_style"] == {"value": "path", "source": "provider profile"}
    assert data["warning"].startswith("Storj's docs say")
    assert data["config"] + "\n" == run(STORJ, "--name", "storj")[1]


def test_readme_lists_every_key(run, aws_config_file):
    aws_config_file.write_text(run(CUSTOM, "--name", "work")[1], encoding="utf-8")
    parsed = load_config(str(aws_config_file))
    text = section("Use with the AWS CLI and other AWS SDKs")
    for key in [*parsed["profiles"]["work"], "addressing_style", "endpoint_url"]:
        assert f"`{key}" in text, key
    assert "credentials" in text


def test_readme_example_is_the_real_output(run):
    out = run(ENDPOINTS["backblaze-b2"], "--name", "b2")[1]
    block = out.removeprefix("\n".join(comments(out)) + "\n")
    assert f"```ini\n{block}```" in section("Use with the AWS CLI and other AWS SDKs")


# --- the output depends only on the arguments ---


@every_provider
def test_environment_and_shared_config_are_ignored(run, aws_config_file, monkeypatch, provider):
    clean = [run(*arguments(provider)), run(*arguments(provider), "--json")]
    for name, value in {
        "AWS_REGION": "eu-west-1",
        "AWS_DEFAULT_REGION": "eu-west-2",
        "AWS_REQUEST_CHECKSUM_CALCULATION": "when_supported",
        "AWS_RESPONSE_CHECKSUM_VALIDATION": "when_supported",
        "AWS_ENDPOINT_URL": "https://other.example.net",
        "AWS_ENDPOINT_URL_S3": "https://other.example.net",
    }.items():
        monkeypatch.setenv(name, value)
    aws_config_file.write_text(
        "[default]\nregion = eu-west-3\nrequest_checksum_calculation = when_supported\n"
        "s3 =\n  addressing_style = virtual\n",
        encoding="utf-8",
    )
    assert [run(*arguments(provider)), run(*arguments(provider), "--json")] == clean
    # Not even a broken setup matters.
    monkeypatch.setenv("AWS_PROFILE", "no-such-profile")
    aws_config_file.write_text("not a config file", encoding="utf-8")
    assert [run(*arguments(provider)), run(*arguments(provider), "--json")] == clean


# --- untrusted input can't add settings to a config file ---

UNSAFE = {
    "line feed": "\n",
    "carriage return": "\r",
    "null": "\0",
    "escape": "\x1b",
    "tab": "\t",
    "delete": "\x7f",
    "next line": "\x85",
    "line separator": "\u2028",
    "vertical tab": "\v",
    "opening bracket": "[",
    "closing bracket": "]",
    "space": " ",
    "hash": "#",
    "semicolon": ";",
    "equals": "=",
    "quote": '"',
    "not ascii": "\u00e9",
}


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("position", ["start", "middle", "end"])
@pytest.mark.parametrize("unsafe", UNSAFE)
@pytest.mark.parametrize("target", ["name", "region", "host", "path", "aws host"])
def test_unsafe_characters_are_rejected(run, target, unsafe, position, as_json):
    value = {
        "start": "{}injected",
        "middle": "x{}injected",
        "end": "injected{}",
    }[position].format(UNSAFE[unsafe])
    argv = {
        "name": [CUSTOM, f"--name={value}"],
        "region": [CUSTOM, "--name=work", f"--region={value}"],
        "host": [f"https://{value}.example.net", "--name=work"],
        "path": [f"{CUSTOM}/{value}", "--name=work"],
        "aws host": [f"https://s3.amazonaws.com/{value}", "--name=work"],
    }[target]
    code, out, err = run(*argv, *(["--json"] if as_json else []))
    assert (code, out) == (2, "")
    assert "injected" not in err
    assert len(err.splitlines()) == 1


@pytest.mark.parametrize(
    "argv",
    [
        [CUSTOM, "--name", "a]\ncredential_process = evil\n[profile b"],
        [CUSTOM, "--name", "a", "--region", "x\ncredential_process = evil"],
        [f"{CUSTOM}\n[profile b]\ncredential_process = evil", "--name", "a"],
        [f"{CUSTOM}/\n\n[default]\ncredential_process = evil", "--name", "a"],
    ],
)
def test_injected_settings_are_rejected(run, argv):
    code, out, err = run(*argv)
    assert (code, out) == (2, "")
    assert "evil" not in err


@pytest.mark.parametrize("name", ["", "a b", "a.b", "a/b", "--json", "-x", "a" * 65])
def test_bad_names(run, name):
    code, out, err = run(CUSTOM, f"--name={name}")
    assert (code, out) == (2, "")
    assert "--name must be" in err


@pytest.mark.parametrize("region", ["", "-eu", "eu-", "eu_1", "eu.1", "123", "a" * 64])
def test_bad_regions(run, region):
    code, out, err = run(CUSTOM, "--name=work", f"--region={region}")
    assert (code, out) == (2, "")
    assert "--region must be" in err


@pytest.mark.parametrize(
    "url",
    [
        "http://[::1]:9000",  # brackets: an IPv6 address needs a hostname here
        "https://storage.example.net?X-Amz-Signature=0123456789abcdef",
        "https://storage.example.net/#0123456789abcdef",
        "https://bad_host.example.net",
        "https://-bad.example.net",
        "https://storage..example.net",
        "https://storage.example.net:notaport",
        "ftp://storage.example.net",
        "storage.example.net",
    ],
)
def test_bad_endpoints(run, url):
    code, out, err = run(url, "--name=work")
    assert (code, out) == (2, "")
    assert url.split("://")[-1] not in err and "0123456789abcdef" not in err


@pytest.mark.parametrize("host", ["storage.example.net", "s3.us-east-1.amazonaws.com"])
def test_userinfo_rejected_without_echo(run, host):
    code, out, err = run(f"https://FAKEKEYID:fake-secret-value@{host}", "--name=work")
    assert (code, out) == (2, "")
    assert "must not contain a username or password" in err
    assert "FAKEKEYID" not in err and "fake-secret-value" not in err


# --- S2 and S7: nothing to print for AWS endpoints, and with the kill switch ---


def assert_nothing_to_change(run, url):
    code, out, _ = run(url, "--name", "work")
    assert code == 0
    assert comments(out) == out.splitlines() and len(comments(out)) == 1
    data = json.loads(run(url, "--name", "work", "--json")[1])
    assert data["changes_nothing"] is True
    assert (data["config"], data["settings"], data["left_out"]) == (None, {}, [])
    return out


@pytest.mark.parametrize("host", AWS_SAMPLE_HOSTS)
def test_aws_has_nothing_to_change(run, host):
    assert "nothing to change" in assert_nothing_to_change(run, f"https://{host}")


@pytest.mark.parametrize("partition", PARTITIONS, ids=lambda p: p["id"])
def test_every_aws_partition_has_nothing_to_change(run, partition):
    for host in partition_s3_hosts(partition):
        assert "nothing to change" in run(f"https://{host}", "--name", "work")[1], host


def test_aws_endpoint_cannot_be_forced_to_another_provider(run):
    code, out, _ = run("https://s3.amazonaws.com", "--name", "work", "--provider", "minio")
    assert (code, out) == (2, "")


def test_look_alike_host_is_not_aws(run):
    assert "[profile work]" in run("https://s3.amazonaws.com.evil.example", "--name", "work")[1]


@pytest.mark.parametrize("url", [CUSTOM, "http://storage.example.net", "https://s3.amazonaws.com"])
def test_kill_switch(run, monkeypatch, url):
    monkeypatch.setenv("S3QUIRKS_DISABLE", "1")
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # no http:// warning either
        assert "S3QUIRKS_DISABLE=1" in assert_nothing_to_change(run, url)


# --- S3, S6, S11 ---


def test_warns_on_public_http(run):
    with pytest.warns(UserWarning, match="plain http://"):
        code, out, _ = run("http://storage.example.net", "--name", "work")
    assert code == 0
    assert "verify" not in out and "ca_bundle" not in out


@pytest.mark.parametrize("url", ["https://storage.example.net", "http://localhost:9000"])
def test_no_warning_for_https_or_private_hosts(run, url):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert run(url, "--name", "work")[0] == 0


@pytest.mark.parametrize("url", [CUSTOM, STORJ, "https://s3.us-east-1.amazonaws.com"])
@pytest.mark.parametrize("name", ["default", "work"])
def test_s11_no_credentials_in_output(run, aws_config_file, monkeypatch, tmp_path, url, name):
    for variable, value in FAKE_SECRETS.items():
        monkeypatch.setenv(variable, value)
    keys = "".join(f"{key.lower()} = {value}\n" for key, value in FAKE_SECRETS.items())
    (tmp_path / "credentials").write_text(f"[default]\n{keys}[work]\n{keys}", encoding="utf-8")
    aws_config_file.write_text(f"[default]\n{keys}[profile work]\n{keys}", encoding="utf-8")
    for extra in ([], ["--json"]):
        _, out, err = run(url, "--name", name, *extra)
        for secret in [*FAKE_SECRETS.values(), *map(str.lower, FAKE_SECRETS)]:
            assert secret not in out + err


def test_writes_no_files(run, aws_config_file, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for variable in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(variable, str(tmp_path))
    aws_config_file.write_text("[default]\nregion = eu-west-1\n", encoding="utf-8")
    assert run(CUSTOM, "--name", "work")[0] == 0
    assert list(tmp_path.rglob("*")) == [aws_config_file]
    assert aws_config_file.read_text(encoding="utf-8") == "[default]\nregion = eu-west-1\n"
