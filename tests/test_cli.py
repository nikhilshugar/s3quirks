import argparse
import io
import json

import pytest

from s3quirks import cli
from s3quirks.profiles import load_profiles

B2 = "https://s3.us-west-004.backblazeb2.com"
R2 = "https://abc123.r2.cloudflarestorage.com"
DO = "https://nyc3.digitaloceanspaces.com"

# Fake credentials, made up for these tests. They must never appear in any output (S3).
FAKE_KEY_ID = "AKIAS3QUIRKSFAKE0001"
FAKE_SECRET = "s3quirks/FAKE+secret/0000000000000000000"
FAKE_TOKEN = "FAKEs3quirksSessionToken0000"
FAKE_SIGNATURE = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
FORBIDDEN_IN_OUTPUT = (
    FAKE_KEY_ID,
    FAKE_SECRET,
    FAKE_TOKEN,
    FAKE_SIGNATURE,
    "X-Amz-Signature",
    "X-Amz-Credential",
    "X-Amz-Security-Token",
)


def run(capsys, *argv):
    """Run the CLI and return (exit code, stdout, stderr)."""
    try:
        code = cli.main(list(argv))
    except SystemExit as e:  # argparse exits on its own errors
        code = e.code
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def error_line(code, operation, message="details"):
    return (
        f"botocore.exceptions.ClientError: An error occurred ({code}) when calling the "
        f"{operation} operation: {message}"
    )


# --- detect ---


def test_detect_shows_profile_and_settings(capsys):
    code, out, _ = run(capsys, "detect", B2)
    assert code == 0
    assert "Endpoint host:  s3.us-west-004.backblazeb2.com" in out
    assert "Backblaze B2 (backblaze-b2)" in out
    assert "us-west-004" in out
    assert "(endpoint hostname)" in out
    assert "when_required" in out
    assert "https://www.backblaze.com/apidocs/introduction-to-the-s3-compatible-api" in out


def test_detect_json(capsys):
    code, out, _ = run(capsys, "detect", R2, "--json")
    assert code == 0
    data = json.loads(out)
    assert data["provider"]["id"] == "cloudflare-r2"
    assert data["changes_nothing"] is False
    assert data["settings"]["region"] == {"value": "auto", "source": "provider profile"}
    assert data["settings"]["request_checksum_calculation"]["value"] == "when_required"
    assert data["settings"]["signature_version"]["value"] == "s3v4"


def test_detect_aws_changes_nothing(capsys):
    code, out, _ = run(capsys, "detect", "https://s3.dualstack.us-east-2.amazonaws.com")
    assert code == 0
    assert "changes nothing for AWS endpoints" in out
    assert "Settings:" not in out


def test_detect_forced_provider(capsys):
    code, out, _ = run(capsys, "detect", "https://storage.mycompany.com", "--provider", "minio")
    assert code == 0
    data = json.loads(
        run(capsys, "detect", "https://storage.mycompany.com", "--provider", "minio", "--json")[1]
    )
    assert "MinIO (minio)" in out
    assert data["settings"]["addressing_style"] == {"value": "path", "source": "provider profile"}


def test_detect_sources(capsys):
    code, out, _ = run(capsys, "detect", DO, "--sources")
    assert code == 0
    release_notes = "https://docs.digitalocean.com/release-notes/spaces/"
    verified = load_profiles()["digitalocean-spaces"].last_verified.isoformat()
    assert "  request_checksum_calculation = when_supported\n" in out
    assert f"    {release_notes} (last verified {verified})\n" in out


@pytest.mark.parametrize("provider", [p for p in load_profiles() if p != "aws"])
def test_detect_sources_covers_every_profile_value(capsys, provider):
    argv = ("detect", "https://storage.mycompany.com", "--provider", provider, "--sources")
    profile = load_profiles()[provider]
    values = json.loads(run(capsys, *argv, "--json")[1])["profile_values"]
    assert set(values) == set(profile.value_sources)
    out = run(capsys, *argv)[1]
    for name, entry in values.items():
        assert f"  {name} = " in out
        assert entry["sources"]
        assert entry["last_verified"] == profile.last_verified.isoformat()
        for url in entry["sources"]:
            assert f"    {url} (last verified {entry['last_verified']})" in out


def test_detect_sources_without_a_profile(capsys, monkeypatch):
    custom = "https://storage.example.net"
    assert "Values from the profile: none" in run(capsys, "detect", custom, "--sources")[1]
    data = json.loads(run(capsys, "detect", custom, "--sources", "--json")[1])
    assert data["profile_values"] == {}
    assert "profile_values" not in json.loads(run(capsys, "detect", custom, "--json")[1])
    monkeypatch.setenv("S3QUIRKS_DISABLE", "1")
    assert json.loads(run(capsys, "detect", B2, "--sources", "--json")[1])["profile_values"] == {}


def test_detect_sources_aws(capsys):
    code, out, _ = run(capsys, "detect", "https://s3.amazonaws.com", "--sources")
    assert code == 0
    assert "changes nothing for AWS endpoints" in out


def test_detect_sources_prints_no_secrets(capsys, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", FAKE_KEY_ID)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", FAKE_SECRET)
    monkeypatch.setenv("AWS_SESSION_TOKEN", FAKE_TOKEN)
    query = f"X-Amz-Credential={FAKE_KEY_ID}&X-Amz-Signature={FAKE_SIGNATURE}"
    host = DO.removeprefix("https://")
    for url in (f"{DO}/a.txt?{query}", f"https://{FAKE_KEY_ID}:{FAKE_SECRET}@{host}"):
        for extra in ((), ("--json",)):
            _, out, err = run(capsys, "detect", url, "--sources", *extra)
            assert not any(secret in out + err for secret in FORBIDDEN_IN_OUTPUT)


def test_detect_kill_switch(capsys, monkeypatch):
    monkeypatch.setenv("S3QUIRKS_DISABLE", "1")
    code, out, _ = run(capsys, "detect", B2)
    assert code == 0
    assert "S3QUIRKS_DISABLE=1" in out


@pytest.mark.parametrize("url", ["not a url", "ftp://example.com", "https://host:notaport"])
def test_detect_bad_url_exits_2(capsys, url):
    code, out, err = run(capsys, "detect", url)
    assert code == 2
    assert out == ""
    assert "error" in err


def test_detect_unknown_provider_exits_2(capsys):
    code, _, err = run(capsys, "detect", B2, "--provider", "nope")
    assert code == 2
    assert "invalid choice" in err


# --- profiles ---


def test_profiles_lists_every_provider_with_date(capsys):
    code, out, _ = run(capsys, "profiles")
    assert code == 0
    for profile in load_profiles().values():
        line = next(line for line in out.splitlines() if line.startswith(profile.id + " "))
        assert profile.name in line
        assert profile.last_verified.isoformat() in line


def test_profiles_json(capsys):
    code, out, _ = run(capsys, "profiles", "--json")
    assert code == 0
    data = json.loads(out)
    assert [p["id"] for p in data] == list(load_profiles())
    assert all(p["last_verified"] for p in data)


# --- explain: every rule runs once the endpoint is known ---


def test_explain_r1_checksum_with_endpoint(capsys):
    code, out, _ = run(
        capsys, "explain", error_line("SignatureDoesNotMatch", "PutObject"), "--endpoint", B2
    )
    assert code == 0
    assert "Error: SignatureDoesNotMatch (PutObject)" in out
    assert "s3quirks: This provider may reject the checksum headers" in out


def test_explain_r1_needs_the_endpoint(capsys):
    code, out, _ = run(capsys, "explain", error_line("SignatureDoesNotMatch", "PutObject"))
    assert code == 0
    assert "No known cause" in out
    assert "Tip: pass --endpoint" in out


def test_explain_r1_respects_checksum_env_var(capsys, monkeypatch):
    monkeypatch.setenv("AWS_REQUEST_CHECKSUM_CALCULATION", "when_required")
    _, out, _ = run(
        capsys, "explain", error_line("SignatureDoesNotMatch", "PutObject"), "--endpoint", B2
    )
    assert "No known cause" in out
    assert "Tip:" not in out


def test_explain_r1_after_retries(capsys):
    text = (
        "An error occurred (InvalidArgument) when calling the UploadPart operation "
        "(reached max retries: 4): x-amz-sdk-checksum-algorithm not supported"
    )
    _, out, _ = run(capsys, "explain", text, "--endpoint", R2)
    assert "Error: InvalidArgument (UploadPart)" in out
    assert "checksum headers" in out


def test_explain_r2_region_from_xml_without_endpoint(capsys):
    text = (
        "<Error><Code>AuthorizationHeaderMalformed</Code><Message>bad region</Message>"
        "<Region>us-west-004</Region></Error>"
    )
    code, out, _ = run(capsys, "explain", text)
    assert code == 0
    assert "Error: AuthorizationHeaderMalformed" in out
    assert "s3quirks: Fix: pass region_name='us-west-004'." in out


def test_explain_r3_addressing(capsys):
    text = (
        'Could not connect to the endpoint URL: "https://my-bucket.nyc3.digitaloceanspaces.com/a"'
    )
    code, out, _ = run(capsys, "explain", text, "--endpoint", DO)
    assert code == 0
    assert "Error: could not connect to the endpoint" in out
    assert "Could not connect to my-bucket.nyc3.digitaloceanspaces.com" in out


def test_explain_r4_unsupported(capsys):
    text = error_line("NotImplemented", "GetObjectLockConfiguration")
    _, out, _ = run(capsys, "explain", text, "--endpoint", R2)
    assert "s3quirks: Cloudflare R2 doesn't support object lock." in out


def test_explain_r4_forced_provider(capsys):
    text = error_line("MethodNotAllowed", "PutBucketAcl")
    _, out, _ = run(
        capsys,
        "explain",
        text,
        "--endpoint",
        "https://storage.mycompany.com",
        "--provider",
        "minio",
    )
    assert "MinIO doesn't support ACLs" in out


@pytest.mark.parametrize(
    "options", [["--provider", "aws"], ["--endpoint", "https://s3.eu-west-1.amazonaws.com"]]
)
def test_explain_r5_wrong_endpoint(capsys, options):
    _, out, _ = run(capsys, "explain", error_line("InvalidAccessKeyId", "ListObjectsV2"), *options)
    assert "AWS doesn't recognise this access key" in out


def test_explain_r5_not_for_other_providers(capsys):
    text = error_line("InvalidAccessKeyId", "ListObjectsV2")
    _, out, _ = run(capsys, "explain", text, "--endpoint", B2)
    assert "No known cause" in out


def test_explain_unrelated_error(capsys):
    code, out, _ = run(capsys, "explain", error_line("NoSuchKey", "GetObject"), "--endpoint", B2)
    assert code == 0
    assert "No known cause" in out
    assert "s3quirks:" not in out


def test_explain_json(capsys):
    text = error_line("NotImplemented", "GetObjectLockConfiguration")
    code, out, _ = run(capsys, "explain", text, "--endpoint", R2, "--json")
    assert code == 0
    data = json.loads(out)
    assert data["error_code"] == "NotImplemented"
    assert data["operation"] == "GetObjectLockConfiguration"
    assert data["hint"].startswith("Cloudflare R2 doesn't support object lock.")


def test_explain_json_without_hint(capsys):
    _, out, _ = run(capsys, "explain", error_line("NoSuchKey", "GetObject"), "--json")
    assert json.loads(out) == {"error_code": "NoSuchKey", "operation": "GetObject", "hint": None}


def test_explain_reads_stdin(capsys, monkeypatch):
    traceback = "Traceback (most recent call last):\n  ...\n" + error_line("BadDigest", "PutObject")
    monkeypatch.setattr("sys.stdin", io.StringIO(traceback))
    _, out, _ = run(capsys, "explain", "-", "--endpoint", B2)
    assert "checksum headers" in out


def test_explain_unparseable_text_exits_2(capsys):
    code, out, err = run(capsys, "explain", "something went wrong")
    assert code == 2
    assert out == ""
    assert "no S3 error found" in err


def test_explain_provider_without_endpoint_exits_2(capsys):
    code, _, err = run(
        capsys, "explain", error_line("NoSuchKey", "GetObject"), "--provider", "minio"
    )
    assert code == 2
    assert "needs an endpoint_url" in err


def test_explain_bad_endpoint_exits_2(capsys):
    code, _, err = run(
        capsys, "explain", error_line("NoSuchKey", "GetObject"), "--endpoint", "nope"
    )
    assert code == 2
    assert "endpoint_url must look like" in err


# --- S3: no secrets in any output ---


def _leaky_texts():
    """Pasted errors full of secrets, one per rule plus an unrelated one."""
    message = (
        f"Key {FAKE_KEY_ID} secret {FAKE_SECRET} X-Amz-Signature={FAKE_SIGNATURE} "
        f"X-Amz-Credential={FAKE_KEY_ID} X-Amz-Security-Token={FAKE_TOKEN} checksum"
    )
    xml_body = (
        f"<Error><Code>SignatureDoesNotMatch</Code><Message>{message}</Message>"
        f"<AWSAccessKeyId>{FAKE_KEY_ID}</AWSAccessKeyId>"
        f"<StringToSign>AWS4-HMAC-SHA256 {FAKE_KEY_ID}/{FAKE_TOKEN}</StringToSign>"
        f"<SignatureProvided>{FAKE_SIGNATURE}</SignatureProvided>"
        f"<Region>{FAKE_SECRET}</Region></Error>"
    )
    presigned = (
        f"https://my-bucket.nyc3.digitaloceanspaces.com/a?X-Amz-Credential={FAKE_KEY_ID}"
        f"&X-Amz-Signature={FAKE_SIGNATURE}&X-Amz-Security-Token={FAKE_TOKEN}"
    )
    return {
        "R1": (error_line("SignatureDoesNotMatch", "PutObject", message), B2),
        "R1-xml": (xml_body, B2),
        "R2": (error_line("AuthorizationHeaderMalformed", "ListObjectsV2", message), B2),
        "R3": (f'Could not connect to the endpoint URL: "{presigned}"', DO),
        "R4": (error_line("NotImplemented", "PutBucketAcl", message), R2),
        "R5": (
            error_line("InvalidAccessKeyId", "ListObjectsV2", message),
            "https://s3.amazonaws.com",
        ),
        "none": (error_line("NoSuchKey", "GetObject", message), B2),
        "code": (f"<Error><Code>{FAKE_SECRET}</Code></Error>", B2),
    }


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("case", list(_leaky_texts()))
def test_explain_output_never_contains_secrets(capsys, case, as_json):
    text, endpoint = _leaky_texts()[case]
    argv = ["explain", text, "--endpoint", endpoint] + (["--json"] if as_json else [])
    _, out, err = run(capsys, *argv)
    for secret in FORBIDDEN_IN_OUTPUT:
        assert secret not in out + err


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
@pytest.mark.parametrize(
    "url",
    [
        f"https://{FAKE_KEY_ID}:{FAKE_SECRET}@s3.us-west-004.backblazeb2.com",
        f"https://{FAKE_KEY_ID}:{FAKE_SECRET}@storage.example.net:notaport",
        f"https://s3.us-west-004.backblazeb2.com/?X-Amz-Signature={FAKE_SIGNATURE}",
    ],
)
def test_detect_output_never_contains_secrets(capsys, url, as_json):
    _, out, err = run(capsys, "detect", url, *(["--json"] if as_json else []))
    for secret in FORBIDDEN_IN_OUTPUT:
        assert secret not in out + err


USERINFO_URLS = [
    f"https://{FAKE_KEY_ID}:{FAKE_SECRET}@s3.us-west-004.backblazeb2.com",
    f"https://{FAKE_KEY_ID}:{FAKE_SECRET}@bad_host.example.com",
    f"http://{FAKE_KEY_ID}@localhost:9000",
]


@pytest.mark.parametrize("url", USERINFO_URLS)
@pytest.mark.parametrize(
    "argv",
    [
        ["detect", "{url}"],
        ["explain", error_line("SignatureDoesNotMatch", "PutObject"), "--endpoint", "{url}"],
        ["probe", "--endpoint", "{url}", "--bucket", "b"],
        ["aws-profile", "{url}", "--name", "b"],
    ],
    ids=["detect", "explain", "probe", "aws-profile"],
)
def test_userinfo_endpoint_rejected_without_echo(capsys, monkeypatch, url, argv):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAS3QUIRKSFAKE0002")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fake-chain-secret")
    code, out, err = run(capsys, *(arg.replace("{url}", url) for arg in argv))
    assert code == 2
    assert out == ""
    assert "must not contain a username or password" in err
    assert url not in err
    for secret in FORBIDDEN_IN_OUTPUT:
        assert secret not in err


# A correct command line for every subcommand, and the same with one mistake added.
VALID_COMMANDS = {
    "detect": ["detect", B2],
    "profiles": ["profiles"],
    "explain": ["explain", error_line("NoSuchKey", "GetObject")],
    "aws-profile": ["aws-profile", B2, "--name", "b2"],
    "probe": ["probe", "--endpoint", B2, "--bucket", "b"],
}
LEAKY_URL = f"https://{FAKE_KEY_ID}:{FAKE_SECRET}@host"


def assert_usage_error(result, message):
    code, out, err = result
    assert (code, out) == (2, "")
    assert err.startswith("usage: s3quirks")
    assert message in err.splitlines()[-1]
    for secret in (*FORBIDDEN_IN_OUTPUT, "--secret-key", "@host"):
        assert secret not in err


def test_usage_error_tests_cover_every_command():
    (commands,) = [
        action
        for action in cli.build_parser()._actions
        if isinstance(action, argparse._SubParsersAction)
    ]
    assert set(VALID_COMMANDS) == set(commands.choices)


@pytest.mark.parametrize("command", VALID_COMMANDS)
@pytest.mark.parametrize(
    ("mistake", "message"),
    [
        (["--secret-key", FAKE_SECRET], "error: unrecognized arguments"),
        ([f"--secret-key={FAKE_SECRET}"], "error: unrecognized arguments"),
        ([LEAKY_URL, FAKE_TOKEN], "error: unrecognized arguments"),
        ([f"--={FAKE_SECRET}"], "error: ambiguous option"),
        ([f"--json={FAKE_SECRET}"], "error: argument --json: doesn't take a value"),
    ],
    ids=["option", "option=value", "extra arguments", "ambiguous", "flag=value"],
)
def test_subcommand_usage_errors_do_not_echo(capsys, command, mistake, message):
    assert_usage_error(run(capsys, *VALID_COMMANDS[command], *mistake), message)


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--secret-key", FAKE_SECRET], "error: argument command: invalid choice"),
        ([f"--secret-key={FAKE_SECRET}"], "error: unrecognized arguments"),
        ([f"--secret-key={FAKE_SECRET}", "profiles"], "error: unrecognized arguments"),
        ([f"--={FAKE_SECRET}"], "error: ambiguous option"),
        ([f"--version={FAKE_SECRET}"], "error: argument --version: doesn't take a value"),
    ],
)
def test_main_usage_errors_do_not_echo(capsys, argv, message):
    assert_usage_error(run(capsys, *argv), message)


@pytest.mark.parametrize("value", [LEAKY_URL, FAKE_SECRET, f"x (choose from {FAKE_SECRET}"])
def test_invalid_command_lists_the_commands_without_echo(capsys, value):
    message = f"argument command: invalid choice (choose from {', '.join(VALID_COMMANDS)})"
    assert_usage_error(run(capsys, value), message)


@pytest.mark.parametrize("value", [LEAKY_URL, FAKE_SECRET, f"x (choose from {FAKE_SECRET}"])
@pytest.mark.parametrize("command", ["detect", "explain", "aws-profile"])
def test_invalid_provider_lists_the_providers_without_echo(capsys, command, value):
    choices = ", ".join([*load_profiles(), "custom"])
    message = f"argument --provider: invalid choice (choose from {choices})"
    assert_usage_error(run(capsys, *VALID_COMMANDS[command], "--provider", value), message)


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["detect"], "the following arguments are required: endpoint_url"),
        (["explain"], "the following arguments are required: error_text"),
        (["aws-profile", LEAKY_URL], "the following arguments are required: --name"),
        (["probe", "--endpoint", LEAKY_URL], "the following arguments are required: --bucket"),
        (["detect", LEAKY_URL, "--provider"], "argument --provider: expected one argument"),
    ],
)
def test_usage_errors_still_name_the_option(capsys, argv, message):
    assert_usage_error(run(capsys, *argv), message)


def test_unknown_argparse_messages_are_not_printed(capsys):
    for message in (FAKE_SECRET, f"argument --json: new wording {FAKE_SECRET}"):
        with pytest.raises(SystemExit) as exc_info:
            cli.build_parser().error(message)
        captured = capsys.readouterr()
        assert_usage_error((exc_info.value.code, *captured), "error: invalid arguments")


def test_botocore_error_messages_are_not_printed(capsys, monkeypatch):
    # botocore raises ValueError("Invalid endpoint: <full URL>") for this hostname.
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAS3QUIRKSFAKE0002")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fake-chain-secret")
    url = f"https://bad_host.example.com/?X-Amz-Signature={FAKE_SIGNATURE}"
    code, out, err = run(capsys, "probe", "--endpoint", url, "--bucket", "b")
    assert code == 2
    assert out == ""
    assert "Invalid endpoint" not in err
    assert "bad_host" not in err
    assert FAKE_SIGNATURE not in err
    assert "details not shown" in err


def test_unexpected_errors_print_no_message(capsys, monkeypatch):
    def boom(args):
        raise RuntimeError(f"failed for https://{FAKE_KEY_ID}:{FAKE_SECRET}@host")

    monkeypatch.setattr(cli, "run_profiles", boom)
    code, out, err = run(capsys, "profiles")
    assert code == 1
    assert "RuntimeError" in err
    for secret in FORBIDDEN_IN_OUTPUT:
        assert secret not in out + err


# --- S5: no option accepts credentials ---


def _all_parsers(parser):
    yield parser
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for sub in action.choices.values():
                yield from _all_parsers(sub)


def test_no_option_accepts_credentials():
    names = []
    for parser in _all_parsers(cli.build_parser()):
        for action in parser._actions:
            names += [*action.option_strings, action.dest]
    assert "--endpoint" in names  # the walk really reaches the subcommands
    assert "--bucket" in names and "--multipart" in names  # including probe
    for name in names:
        for word in ("key", "secret", "token", "password", "credential"):
            assert word not in name.lower(), name
