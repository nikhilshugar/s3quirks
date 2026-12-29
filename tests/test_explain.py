import importlib

import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import ClientError, EndpointConnectionError
from botocore.stub import Stubber

import s3quirks

# s3quirks.explain is shadowed by the explain() function, so fetch the module itself.
explain_module = importlib.import_module("s3quirks.explain")

B2 = "https://s3.us-west-004.backblazeb2.com"
R2 = "https://abc123.r2.cloudflarestorage.com"
DO = "https://nyc3.digitaloceanspaces.com"
AKAMAI = "https://us-ord-1.linodeobjects.com"
CUSTOM = "https://storage.example.net"
AWS = "https://s3.us-east-1.amazonaws.com"

# Fake credentials, made up for these tests. They must never appear in a note (S3).
FAKE_KEY_ID = "AKIAS3QUIRKSFAKE0001"
FAKE_SECRET = "s3quirks/FAKE+secret/0000000000000000000"
FAKE_TOKEN = "FAKEs3quirksSessionToken0000"
FAKE_SIGNATURE = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
FAKE_CREDENTIALS = {
    "aws_access_key_id": FAKE_KEY_ID,
    "aws_secret_access_key": FAKE_SECRET,
    "aws_session_token": FAKE_TOKEN,
}
FORBIDDEN_IN_NOTES = (
    FAKE_KEY_ID,
    FAKE_SECRET,
    FAKE_TOKEN,
    FAKE_SIGNATURE,
    "X-Amz-Signature",
    "X-Amz-Credential",
    "X-Amz-Security-Token",
)

PUT = {"Bucket": "my-bucket", "Key": "hello.txt", "Body": b"hi"}
GET = {"Bucket": "my-bucket", "Key": "hello.txt"}
BUCKET = {"Bucket": "my-bucket"}
CHECKSUMS_ON = Config(request_checksum_calculation="when_supported")
VIRTUAL = Config(s3={"addressing_style": "virtual"})


def quirks_client(endpoint_url=None, **kwargs):
    """A client from s3quirks.client(), with fake credentials."""
    kwargs.setdefault("region_name", "us-east-1" if endpoint_url is None else None)
    return s3quirks.client(endpoint_url, **FAKE_CREDENTIALS, **kwargs)


def boto3_client(endpoint_url=None, config=None, region_name="us-east-1"):
    """A plain boto3 client with s3quirks.install(), as in the "own client" example."""
    s3 = boto3.client(
        "s3", endpoint_url=endpoint_url, region_name=region_name, config=config, **FAKE_CREDENTIALS
    )
    s3quirks.install(s3)
    return s3


def client_error(s3, method, code, params, *, message="", meta=None, headers=None, status=400):
    """Call `method` with a stubbed error response and return the raised ClientError."""
    with Stubber(s3) as stub:
        stub.add_client_error(
            method,
            service_error_code=code,
            service_message=message,
            http_status_code=status,
            service_error_meta=meta,
            response_meta={"HTTPHeaders": headers} if headers else None,
        )
        with pytest.raises(ClientError) as info:
            getattr(s3, method)(**params)
    return info.value


def connection_error(s3, method, params):
    """Call `method` and fail the send as a DNS/connection failure on the URL botocore built."""

    def fail(request, **kwargs):
        raise EndpointConnectionError(endpoint_url=request.url)

    s3.meta.events.register("before-send.s3.*", fail)
    with pytest.raises(EndpointConnectionError) as info:
        getattr(s3, method)(**params)
    return info.value


def notes(exc) -> list[str]:
    return getattr(exc, "__notes__", [])


def note_text(exc) -> str:
    return "\n".join(notes(exc))


# --- R1 checksum ---


def test_r1_upload_rejected_with_default_checksums():
    exc = client_error(boto3_client(B2), "put_object", "SignatureDoesNotMatch", PUT)
    assert "may reject the checksum headers" in note_text(exc)
    assert 'request_checksum_calculation="when_required"' in note_text(exc)


@pytest.mark.parametrize("code", sorted(explain_module.CHECKSUM_ERROR_CODES))
def test_r1_every_code_on_upload(code):
    s3 = quirks_client(CUSTOM, config=CHECKSUMS_ON)
    exc = client_error(s3, "put_object", code, PUT)
    assert "checksum headers" in note_text(exc)


@pytest.mark.parametrize("method", ["put_object", "upload_part"])
def test_r1_missing_content_length_on_akamai(method):
    # Akamai's docs name these two operations and this code. A plain client: checksums are on.
    params = PUT if method == "put_object" else {**PUT, "PartNumber": 1, "UploadId": "u"}
    exc = client_error(boto3_client(AKAMAI), method, "MissingContentLength", params, status=411)
    assert "checksum headers" in note_text(exc)


@pytest.mark.parametrize(
    ("s3", "method", "params"),
    [
        (lambda: quirks_client(AKAMAI), "put_object", PUT),  # already when_required
        (lambda: boto3_client(AWS), "put_object", PUT),
        (lambda: boto3_client(AKAMAI), "get_object", GET),
    ],
    ids=["when_required", "aws", "not an upload"],
)
def test_r1_missing_content_length_negative(s3, method, params):
    exc = client_error(s3(), method, "MissingContentLength", params, status=411)
    assert notes(exc) == []


def test_r1_message_mentions_aws_chunked_on_any_operation():
    s3 = boto3_client(R2)
    exc = client_error(s3, "get_object", "InvalidRequest", GET, message="aws-chunked not supported")
    assert "checksum headers" in note_text(exc)


def test_r1_not_when_checksums_are_when_required():
    exc = client_error(quirks_client(B2), "put_object", "SignatureDoesNotMatch", PUT)
    assert notes(exc) == []


def test_r1_not_for_aws():
    exc = client_error(boto3_client(AWS), "put_object", "SignatureDoesNotMatch", PUT)
    assert notes(exc) == []


def test_r1_not_for_non_upload_without_checksum_message():
    exc = client_error(boto3_client(B2), "get_object", "SignatureDoesNotMatch", GET)
    assert notes(exc) == []


# --- R2 region ---


def test_r2_region_from_error_body():
    s3 = quirks_client(B2)
    meta = {"Region": "us-west-004"}
    exc = client_error(s3, "list_objects_v2", "AuthorizationHeaderMalformed", BUCKET, meta=meta)
    assert "Region mismatch" in note_text(exc)
    assert "region_name='us-west-004'" in note_text(exc)


def test_r2_region_from_bucket_region_header():
    headers = {"x-amz-bucket-region": "eu-west-1"}
    s3 = boto3_client(AWS)
    exc = client_error(
        s3, "list_objects_v2", "PermanentRedirect", BUCKET, headers=headers, status=301
    )
    assert "region_name='eu-west-1'" in note_text(exc)


def test_r2_region_from_message():
    message = "the region 'us-east-1' is wrong; expecting 'eu-central-003'"
    s3 = quirks_client(CUSTOM)
    exc = client_error(
        s3, "list_objects_v2", "AuthorizationHeaderMalformed", BUCKET, message=message
    )
    assert "region_name='eu-central-003'" in note_text(exc)
    assert "('us-east-1')" in note_text(exc)


def test_r2_without_region_in_error():
    s3 = quirks_client(CUSTOM)
    exc = client_error(s3, "create_bucket", "IllegalLocationConstraintException", BUCKET)
    assert "Region mismatch" in note_text(exc)
    assert "pass the provider's region as region_name" in note_text(exc)


def test_r2_ignores_region_values_that_dont_look_like_regions():
    meta = {"Region": "<b>Not A Region</b>"}
    s3 = quirks_client(CUSTOM)
    exc = client_error(s3, "list_objects_v2", "AuthorizationHeaderMalformed", BUCKET, meta=meta)
    assert "Not A Region" not in note_text(exc)
    assert "pass the provider's region as region_name" in note_text(exc)


def test_r2_not_for_other_codes():
    exc = client_error(quirks_client(B2), "list_objects_v2", "AccessDenied", BUCKET, status=403)
    assert notes(exc) == []


# --- R3 addressing ---


def test_r3_virtual_host_connection_failure():
    # The DigitalOcean profile uses virtual-host addressing.
    exc = connection_error(quirks_client(DO), "get_object", GET)
    assert "Could not connect to my-bucket.nyc3.digitaloceanspaces.com" in note_text(exc)
    assert '"addressing_style": "path"' in note_text(exc)


def test_r3_virtual_host_on_custom_endpoint():
    s3 = boto3_client(CUSTOM, config=VIRTUAL)
    exc = connection_error(s3, "get_object", GET)
    assert "Could not connect to my-bucket.storage.example.net" in note_text(exc)


def test_r3_not_with_path_addressing():
    s3 = quirks_client(CUSTOM, config=Config(s3={"addressing_style": "path"}))
    assert notes(connection_error(s3, "get_object", GET)) == []


def test_r3_not_for_aws():
    s3 = boto3_client(AWS, config=VIRTUAL)
    assert notes(connection_error(s3, "get_object", GET)) == []


# --- R4 unsupported ---


def test_r4_unsupported_feature():
    s3 = quirks_client(R2)
    exc = client_error(s3, "get_object_lock_configuration", "NotImplemented", BUCKET, status=501)
    assert notes(exc) == [
        "s3quirks: Cloudflare R2 doesn't support object lock.",
        "s3quirks: Source: https://developers.cloudflare.com/r2/api/s3/api/",
    ]


def test_r4_forced_provider_on_custom_domain():
    s3 = quirks_client("https://storage.mycompany.com", provider="minio")
    params = {"Bucket": "my-bucket", "ACL": "private"}
    exc = client_error(s3, "put_bucket_acl", "MethodNotAllowed", params, status=405)
    assert "MinIO doesn't support ACLs" in note_text(exc)


def test_r4_not_when_profile_lists_feature_as_supported():
    exc = client_error(quirks_client(R2), "get_bucket_cors", "NotImplemented", BUCKET, status=501)
    assert notes(exc) == []


def test_r4_not_for_other_codes():
    s3 = quirks_client(R2)
    exc = client_error(s3, "get_object_lock_configuration", "AccessDenied", BUCKET, status=403)
    assert notes(exc) == []


# --- R5 wrong endpoint ---


def test_r5_unknown_key_on_aws():
    s3 = quirks_client()
    exc = client_error(s3, "list_objects_v2", "InvalidAccessKeyId", BUCKET, status=403)
    assert "AWS doesn't recognise this access key" in note_text(exc)
    assert "endpoint_url" in note_text(exc)


def test_r5_not_for_other_providers():
    s3 = quirks_client(B2)
    exc = client_error(s3, "list_objects_v2", "InvalidAccessKeyId", BUCKET, status=403)
    assert notes(exc) == []


# --- explain() and install() behaviour ---


def test_unrelated_error_gets_no_note():
    s3 = quirks_client(CUSTOM)
    exc = client_error(s3, "get_object", "NoSuchKey", GET, status=404)
    assert notes(exc) == []
    assert s3quirks.explain(exc, s3) is None


def test_explain_returns_the_hint_without_prefix():
    s3 = boto3_client(B2)
    exc = client_error(s3, "put_object", "BadDigest", PUT)
    hint = s3quirks.explain(exc, s3)
    assert hint.startswith("This provider may reject")
    assert notes(exc) == ["s3quirks: " + line for line in hint.splitlines()]


def test_explain_without_client_uses_only_context_free_rules():
    s3 = boto3_client(B2)
    checksum_exc = client_error(s3, "put_object", "BadDigest", PUT)
    assert s3quirks.explain(checksum_exc) is None
    meta = {"Region": "us-west-004"}
    region_exc = client_error(s3, "list_objects_v2", "PermanentRedirect", BUCKET, meta=meta)
    assert "region_name='us-west-004'" in s3quirks.explain(region_exc)


def test_explain_with_endpoint_url_instead_of_client():
    exc = client_error(boto3_client(B2), "put_object", "BadDigest", PUT)
    assert "checksum headers" in s3quirks.explain(exc, endpoint_url=B2)


def test_explain_rejects_userinfo_in_endpoint():
    exc = client_error(boto3_client(B2), "put_object", "BadDigest", PUT)
    url = f"https://{FAKE_KEY_ID}:{FAKE_SECRET}@s3.us-west-004.backblazeb2.com"
    with pytest.raises(ValueError, match="must not contain a username or password") as info:
        s3quirks.explain(exc, endpoint_url=url)
    assert FAKE_KEY_ID not in str(info.value) and FAKE_SECRET not in str(info.value)


def test_explain_provider_without_endpoint_is_rejected():
    exc = client_error(boto3_client(B2), "put_object", "BadDigest", PUT)
    with pytest.raises(ValueError, match="needs an endpoint_url"):
        s3quirks.explain(exc, provider="minio")


@pytest.mark.parametrize(
    ("text", "code", "operation"),
    [
        (
            "botocore.exceptions.ClientError: An error occurred (SignatureDoesNotMatch) when "
            "calling the PutObject operation: The request signature we calculated does not match",
            "SignatureDoesNotMatch",
            "PutObject",
        ),
        (
            "An error occurred (SlowDown) when calling the UploadPart operation "
            "(reached max retries: 4): Please reduce your request rate.",
            "SlowDown",
            "UploadPart",
        ),
        ("<Error><Code>NoSuchBucket</Code><Message>x</Message></Error>", "NoSuchBucket", None),
    ],
)
def test_parse_error_client_errors(text, code, operation):
    exc = explain_module.parse_error(text)
    assert isinstance(exc, ClientError)
    assert exc.response["Error"]["Code"] == code
    assert exc.operation_name == operation


def test_parse_error_keeps_region_from_xml():
    exc = explain_module.parse_error("<Code>PermanentRedirect</Code><Region>eu-west-1</Region>")
    assert exc.response["Error"]["Region"] == "eu-west-1"


@pytest.mark.parametrize(
    "text",
    [
        'Could not connect to the endpoint URL: "https://b.example.net/k"',
        'Connect timeout on endpoint URL: "https://b.example.net/k"',
        "SSL validation failed for https://b.example.net/k [SSL: CERTIFICATE_VERIFY_FAILED]",
    ],
)
def test_parse_error_connection_errors(text):
    exc = explain_module.parse_error(text)
    assert isinstance(exc, EndpointConnectionError)
    assert exc.kwargs["endpoint_url"] == "https://b.example.net/k"


@pytest.mark.parametrize("text", ["", "boom", "<Code>has spaces and <b></Code>"])
def test_parse_error_returns_none_for_other_text(text):
    assert explain_module.parse_error(text) is None


def test_explain_ignores_other_exceptions():
    assert s3quirks.explain(ValueError("checksum")) is None


def test_exception_type_is_unchanged():
    s3 = quirks_client(CUSTOM)
    with Stubber(s3) as stub:
        stub.add_client_error("get_object", "NoSuchKey", http_status_code=404)
        with pytest.raises(s3.exceptions.NoSuchKey):
            s3.get_object(**GET)


def test_successful_calls_pass_through():
    s3 = quirks_client(CUSTOM)
    with Stubber(s3) as stub:
        stub.add_response("list_buckets", {"Buckets": [{"Name": "my-bucket"}]})
        assert s3.list_buckets()["Buckets"][0]["Name"] == "my-bucket"


def test_every_note_line_is_prefixed():
    exc = client_error(boto3_client(B2), "put_object", "SignatureDoesNotMatch", PUT)
    assert len(notes(exc)) == 4
    assert all(note.startswith("s3quirks: ") for note in notes(exc))


def test_paginators_get_notes():
    s3 = quirks_client()
    with Stubber(s3) as stub:
        stub.add_client_error("list_objects_v2", "InvalidAccessKeyId", http_status_code=403)
        with pytest.raises(ClientError) as info:
            list(s3.get_paginator("list_objects_v2").paginate(**BUCKET))
    assert "AWS doesn't recognise this access key" in note_text(info.value)


def test_install_twice_adds_one_set_of_notes():
    s3 = boto3_client(B2)
    s3quirks.install(s3)
    exc = client_error(s3, "put_object", "SignatureDoesNotMatch", PUT)
    assert len(notes(exc)) == 4


def test_explain_errors_false_adds_no_notes():
    s3 = quirks_client(R2, explain_errors=False)
    exc = client_error(s3, "get_object_lock_configuration", "NotImplemented", BUCKET, status=501)
    assert notes(exc) == []
    assert "get_object_lock_configuration" not in vars(s3)


def test_broken_rule_never_hides_the_error(monkeypatch):
    def broken_rule(exc, context):
        raise RuntimeError("bug in a rule")

    monkeypatch.setattr(explain_module, "RULES", (broken_rule,))
    s3 = quirks_client(CUSTOM)
    with Stubber(s3) as stub:
        stub.add_client_error("get_object", "NoSuchKey", http_status_code=404)
        with pytest.raises(s3.exceptions.NoSuchKey) as info:
            s3.get_object(**GET)
    assert notes(info.value) == []


def test_install_rejects_unknown_provider():
    s3 = boto3.client("s3", endpoint_url=CUSTOM, region_name="us-east-1")
    with pytest.raises(ValueError, match="unknown provider"):
        s3quirks.install(s3, provider="nope")


# --- S3: no secrets in notes ---


def _secret_scenarios():
    """Errors that trigger each rule, with response bodies full of secrets."""
    leaky_meta = {
        "AWSAccessKeyId": FAKE_KEY_ID,
        "SignatureProvided": FAKE_SIGNATURE,
        "StringToSign": f"AWS4-HMAC-SHA256\n{FAKE_KEY_ID}/{FAKE_TOKEN}",
        "CanonicalRequest": f"X-Amz-Security-Token={FAKE_TOKEN}",
    }
    leaky_message = (
        f"Key {FAKE_KEY_ID} secret {FAKE_SECRET} X-Amz-Signature={FAKE_SIGNATURE} "
        f"X-Amz-Credential={FAKE_KEY_ID} checksum aws-chunked expecting '{FAKE_SECRET}'"
    )
    yield lambda: client_error(
        boto3_client(B2), "put_object", "SignatureDoesNotMatch", PUT,
        message=leaky_message, meta=leaky_meta,
    )  # fmt: skip
    yield lambda: client_error(
        quirks_client(CUSTOM), "list_objects_v2", "AuthorizationHeaderMalformed", BUCKET,
        message=leaky_message, meta={**leaky_meta, "Region": FAKE_TOKEN},
    )  # fmt: skip
    yield lambda: client_error(
        quirks_client(R2), "get_object_lock_configuration", "NotImplemented", BUCKET,
        message=leaky_message, meta=leaky_meta, status=501,
    )  # fmt: skip
    yield lambda: client_error(
        quirks_client(), "list_objects_v2", "InvalidAccessKeyId", BUCKET,
        message=leaky_message, meta=leaky_meta, status=403,
    )  # fmt: skip


@pytest.mark.parametrize("trigger", list(_secret_scenarios()), ids=["R1", "R2", "R4", "R5"])
def test_notes_never_contain_secrets(trigger):
    exc = trigger()
    assert notes(exc), "the scenario should trigger a rule"
    for secret in FORBIDDEN_IN_NOTES:
        assert secret not in note_text(exc)


def test_connection_error_note_never_contains_presigned_query():
    s3 = quirks_client(DO)

    def fail(request, **kwargs):
        url = (
            f"{request.url}?X-Amz-Credential={FAKE_KEY_ID}&X-Amz-Signature={FAKE_SIGNATURE}"
            f"&X-Amz-Security-Token={FAKE_TOKEN}"
        )
        raise EndpointConnectionError(endpoint_url=url)

    s3.meta.events.register("before-send.s3.*", fail)
    with pytest.raises(EndpointConnectionError) as info:
        s3.get_object(**GET)
    assert "Could not connect" in note_text(info.value)
    for secret in FORBIDDEN_IN_NOTES:
        assert secret not in note_text(info.value)


# --- S7: kill switch ---


def test_kill_switch_install_adds_no_hooks(monkeypatch):
    monkeypatch.setenv("S3QUIRKS_DISABLE", "1")
    s3 = boto3_client(B2)
    assert "put_object" not in vars(s3)
    exc = client_error(s3, "put_object", "SignatureDoesNotMatch", PUT)
    assert notes(exc) == []


def test_kill_switch_client_adds_no_hooks(monkeypatch):
    monkeypatch.setenv("S3QUIRKS_DISABLE", "1")
    s3 = quirks_client(R2)
    assert "get_object_lock_configuration" not in vars(s3)
