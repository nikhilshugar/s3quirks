import base64
import http.server
import io
import json
import re
import ssl
import threading
import urllib.request
import warnings
import zlib
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote, urlsplit
from xml.sax.saxutils import escape

import boto3
import pytest
from botocore.awsrequest import AWSResponse
from botocore.config import Config
from botocore.exceptions import EndpointConnectionError

from s3quirks import cli, probe

LOCAL = "http://localhost:9000"
BUCKET = "my-bucket"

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
VIRTUAL = Config(s3={"addressing_style": "virtual"})
LEAKY_MESSAGE = (
    f"Key {FAKE_KEY_ID} secret {FAKE_SECRET} X-Amz-Signature={FAKE_SIGNATURE} "
    f"X-Amz-Credential={FAKE_KEY_ID} X-Amz-Security-Token={FAKE_TOKEN}"
)


# --- an in-memory S3 server behind botocore's before-send event ---


class FakeRaw(io.BytesIO):
    def stream(self, **kwargs):
        while chunk := self.read(65536):
            yield chunk


@dataclass
class Request:
    method: str
    bucket: str
    key: str
    query: dict
    headers: dict
    netloc: str = ""


class FakeS3:
    """Just enough S3 for the probe. The attributes choose how the server behaves."""

    def __init__(self, endpoint_url=LOCAL):
        self.netloc = urlsplit(endpoint_url).netloc
        self.objects = {}  # (key, version id) -> bytes
        self.uploads = {}  # upload id -> {part number: bytes}
        self.requests = []
        self.presigned_urls = []
        # Behaviour
        self.head_bucket_status = 200
        self.virtual_ok = True
        self.ignore_hostname = False  # like Garage without root_domain: only the path counts
        self.reject_checksums = False  # PUT/UploadPart with checksum headers -> 403
        self.reject_checksum_mode = False  # GET with x-amz-checksum-mode -> 400
        self.return_checksum = "good"  # "good" | "bad" | None
        self.if_none_match = "enforce"  # "enforce" | "ignore" | "reject"
        self.presign_status = 200
        self.fail_part = None  # part number that fails with 500
        self.crash_part = None  # part number that raises RuntimeError
        self.versioned = False
        self.message = "details"  # message in every error body

    def install(self, session):
        session.events.register("before-send.s3", self.handle)
        return session

    def handle(self, request, **kwargs):
        parts = urlsplit(request.url)
        path = unquote(parts.path).lstrip("/")
        if self.ignore_hostname and not path:
            return response(request.url, 200)  # taken for ListBuckets, whatever the bucket is
        if parts.netloc == self.netloc or self.ignore_hostname:
            bucket, _, key = path.partition("/")
        else:  # virtual-host style
            if not self.virtual_ok:
                raise EndpointConnectionError(endpoint_url=request.url)
            bucket, key = parts.netloc.split(".")[0], path
        headers = {
            k.lower(): v.decode() if isinstance(v, bytes) else v for k, v in request.headers.items()
        }
        body = request.body
        if hasattr(body, "read"):
            body = body.read()
        body = body or b""
        if "aws-chunked" in headers.get("content-encoding", ""):
            body = decode_aws_chunked(body)
        query = parse_qs(parts.query, keep_blank_values=True)
        req = Request(request.method, bucket, key, query, headers, parts.netloc)
        self.requests.append(req)
        return self.respond(request.url, req, body)

    def respond(self, url, req, body):
        if req.bucket != BUCKET:
            return self.error(url, 404, "NoSuchBucket")
        if not req.key:
            if req.method == "HEAD":
                return response(url, self.head_bucket_status)
            return self.error(url, 400, "UnexpectedBucketOperation")
        if req.method == "PUT" and "partNumber" in req.query:
            return self.upload_part(url, req, body)
        if req.method == "PUT":
            return self.put(url, req, body)
        if req.method == "GET":
            return self.get(url, req)
        if req.method == "DELETE" and "uploadId" in req.query:
            self.uploads.pop(req.query["uploadId"][0], None)
            return response(url, 204)
        if req.method == "DELETE":
            version = req.query.get("versionId", [None])[0]
            for stored in [k for k in self.objects if k[0] == req.key]:
                if version is None or stored[1] == version:
                    del self.objects[stored]
            return response(url, 204)
        if req.method == "POST" and "uploads" in req.query:
            upload_id = f"upload-{len(self.uploads) + 1}"
            self.uploads[upload_id] = {}
            xml = (
                f"<InitiateMultipartUploadResult><Bucket>{BUCKET}</Bucket><Key>{req.key}</Key>"
                f"<UploadId>{upload_id}</UploadId></InitiateMultipartUploadResult>"
            )
            return response(url, 200, body=xml.encode())
        if req.method == "POST" and "uploadId" in req.query:
            parts = self.uploads.pop(req.query["uploadId"][0])
            data = b"".join(parts[n] for n in sorted(parts))
            headers = self.store(req.key, data)
            xml = (
                f"<CompleteMultipartUploadResult><Bucket>{BUCKET}</Bucket><Key>{req.key}</Key>"
                '<ETag>"etag"</ETag></CompleteMultipartUploadResult>'
            )
            return response(url, 200, headers, xml.encode())
        return self.error(url, 501, "NotImplemented")

    def has_checksum_headers(self, req):
        return any(
            name.startswith("x-amz-checksum-")
            or name in ("x-amz-sdk-checksum-algorithm", "x-amz-trailer")
            for name in req.headers
        )

    def put(self, url, req, body):
        if self.reject_checksums and self.has_checksum_headers(req):
            return self.error(url, 403, "SignatureDoesNotMatch")
        if req.headers.get("if-none-match") == "*":
            if self.if_none_match == "reject":
                return self.error(url, 501, "NotImplemented")
            exists = any(k[0] == req.key for k in self.objects)
            if self.if_none_match == "enforce" and exists:
                return self.error(url, 412, "PreconditionFailed")
        return response(url, 200, self.store(req.key, body))

    def store(self, key, data):
        if not self.versioned:
            self.objects = {k: v for k, v in self.objects.items() if k[0] != key}
            self.objects[(key, None)] = data
            return {"etag": '"etag"'}
        version = f"v{len(self.objects) + 1}"
        self.objects[(key, version)] = data
        return {"etag": '"etag"', "x-amz-version-id": version}

    def latest(self, key):
        versions = [v for k, v in self.objects.items() if k[0] == key]
        return versions[-1] if versions else None

    def get(self, url, req):
        if self.reject_checksum_mode and "x-amz-checksum-mode" in req.headers:
            return self.error(url, 400, "InvalidArgument")
        data = self.latest(req.key)
        if data is None:
            return self.error(url, 404, "NoSuchKey")
        headers = {"content-length": str(len(data)), "etag": '"etag"'}
        if self.return_checksum == "good":
            headers["x-amz-checksum-crc32"] = crc32(data)
        elif self.return_checksum == "bad":
            headers["x-amz-checksum-crc32"] = crc32(b"something else")
        return response(url, 200, headers, data)

    def upload_part(self, url, req, body):
        number = int(req.query["partNumber"][0])
        if self.crash_part == number:
            raise RuntimeError("connection dropped")
        if self.fail_part == number:
            return self.error(url, 500, "InternalError")
        if self.reject_checksums and self.has_checksum_headers(req):
            return self.error(url, 403, "SignatureDoesNotMatch")
        self.uploads[req.query["uploadId"][0]][number] = body
        return response(url, 200, {"etag": f'"part-{number}"'})

    def error(self, url, status, code):
        xml = f"<Error><Code>{code}</Code><Message>{escape(self.message)}</Message></Error>"
        return response(url, status, body=xml.encode())

    def http_get(self, url, ca_bundle):
        """Stands in for probe._http_get: serves a presigned GET URL."""
        self.presigned_urls.append(url)
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        assert int(query["X-Amz-Expires"][0]) <= 60
        _, _, key = unquote(parts.path).lstrip("/").partition("/")
        self.requests.append(Request("GET", BUCKET, key, query, {}))
        if self.presign_status != 200:
            return self.presign_status, b""
        return 200, self.latest(key)

    def keys(self):
        return {key for key, _ in self.objects}


def response(url, status, headers=None, body=b""):
    return AWSResponse(url, status, headers or {}, FakeRaw(body))


def crc32(data):
    return base64.b64encode(zlib.crc32(data).to_bytes(4, "big")).decode()


def decode_aws_chunked(raw):
    out = b""
    while True:
        size_line, raw = raw.split(b"\r\n", 1)
        size = int(size_line.split(b";")[0], 16)
        if size == 0:
            return out
        out, raw = out + raw[:size], raw[size + 2 :]


@pytest.fixture
def session():
    return boto3.session.Session(
        aws_access_key_id=FAKE_KEY_ID,
        aws_secret_access_key=FAKE_SECRET,
        aws_session_token=FAKE_TOKEN,
    )


@pytest.fixture
def fake(session, monkeypatch):
    server = FakeS3()
    server.install(session)
    monkeypatch.setattr(probe, "_http_get", server.http_get)
    monkeypatch.setattr(boto3, "DEFAULT_SESSION", session)  # for the CLI tests
    return server


def run(session, endpoint_url=LOCAL, **kwargs):
    return probe.run_probe(endpoint_url, BUCKET, session=session, **kwargs)


def statuses(report):
    return {check.number: check.status for check in report.checks}


# --- result interpretation ---


def test_everything_works(fake, session):
    report = run(session, multipart=True)
    assert statuses(report) == {n: "pass" for n in range(1, 8)}
    assert "CRC32 checksum" in report.check(4).detail
    assert report.prefix.startswith("s3quirks-probe-")
    assert report.addressing_style is None
    assert report.request_checksum_calculation == "when_supported"
    assert report.response_checksum_validation == "when_supported"
    assert report.unsupported == []
    assert not report.failed
    assert fake.objects == {} and fake.uploads == {}
    assert report.deleted == 3  # addressing.txt, object.txt and multipart.bin


def test_auth_failure_skips_the_rest_and_writes_nothing(fake, session):
    fake.head_bucket_status = 403
    report = run(session, multipart=True)
    assert report.check(1).status == "fail"
    assert "HTTP 403: access denied" in report.check(1).detail
    assert all(statuses(report)[n] == "skip" for n in range(2, 8))
    assert [r.method for r in fake.requests] == ["HEAD"]
    assert not report.has_suggestion
    assert report.failed


def test_missing_bucket(fake, session):
    report = probe.run_probe(LOCAL, "other-bucket", session=session)
    assert report.check(1).detail == "NoSuchBucket, HTTP 404: bucket not found"


def test_no_credentials(fake, monkeypatch):
    anonymous = fake.install(boto3.session.Session())
    report = run(anonymous)
    assert report.check(1).detail == "no credentials found in the boto3 credential chain"


def test_virtual_host_fails(fake, session):
    fake.virtual_ok = False
    report = run(session)
    assert report.check(2).status == "warn"
    assert report.check(2).detail == "path-style works; virtual-host fails (could not connect)"
    assert report.addressing_style == "path"
    assert 'addressing_style = "path"' in report.toml_block()
    assert 's3={"addressing_style": "path"}' in report.config_snippet()
    assert 'signature_version="s3v4"' in report.config_snippet()


def test_virtual_host_works(fake, session):
    report = run(session)
    assert report.check(2).status == "pass"
    assert report.addressing_style is None
    # Written path-style, then read with the bucket in the hostname.
    sent = [(r.method, r.netloc) for r in fake.requests if r.key.endswith("/addressing.txt")]
    assert sent == [
        ("PUT", "localhost:9000"),
        ("GET", f"{BUCKET}.localhost:9000"),
        ("DELETE", "localhost:9000"),
    ]


def test_virtual_host_ignored_by_the_server(fake, session):
    fake.ignore_hostname = True
    virtual = session.client("s3", endpoint_url=LOCAL, config=VIRTUAL)
    virtual.head_bucket(Bucket="no-such-bucket")  # succeeds, so HeadBucket proves nothing
    fake.requests.clear()

    report = run(session)
    assert report.check(2).status == "warn"
    assert report.check(2).detail == (
        "path-style works; virtual-host fails (NoSuchBucket, HTTP 404)"
    )
    assert report.addressing_style == "path"
    assert fake.objects == {}
    # The server takes the prefix for a bucket name, so only a read may be sent that way.
    for req in fake.requests:
        assert req.bucket == BUCKET or (req.bucket, req.method) == (report.prefix[:-1], "GET")


def test_virtual_host_returns_other_content(fake, session):
    # A web server or proxy that answers 200 with a page of its own for every hostname.
    original = fake.respond

    def other_page(url, req, body):
        if urlsplit(url).netloc != fake.netloc:
            return response(url, 200, {"content-length": "5"}, b"hello")
        return original(url, req, body)

    fake.respond = other_page
    report = run(session)
    assert report.check(2).status == "warn"
    assert report.check(2).detail == "path-style works; virtual-host returned different content"
    assert report.addressing_style == "path"
    assert fake.objects == {}


@pytest.mark.parametrize("bucket", ["my.bucket", "My_Bucket"])
def test_virtual_host_skipped_when_the_bucket_cannot_be_in_the_hostname(session, bucket):
    # botocore falls back to path-style for these, so a working request would prove nothing.
    server = FakeS3("https://s3.example.net")
    server.install(session)
    server.respond = lambda url, req, body: response(url, 200 if req.method == "HEAD" else 403)
    report = probe.run_probe("https://s3.example.net", bucket, session=session)
    assert report.check(2).status == "skip"
    assert "can't go in the hostname" in report.check(2).detail
    assert report.addressing_style is None
    assert not any(r.key.endswith("/addressing.txt") for r in server.requests)


def test_virtual_host_skipped_for_ip(session, monkeypatch):
    server = FakeS3("http://127.0.0.1:9000")
    server.install(session)
    monkeypatch.setattr(probe, "_http_get", server.http_get)
    report = run(session, "http://127.0.0.1:9000")
    assert report.check(2).status == "skip"
    assert report.check(3).status == "pass"


def test_checksums_rejected(fake, session):
    fake.reject_checksums = True
    report = run(session, multipart=True)
    assert report.check(3).status == "fail"
    assert "SignatureDoesNotMatch, HTTP 403" in report.check(3).detail
    # The probe falls back to a plain PUT, so the later checks still run.
    assert statuses(report)[4] == statuses(report)[6] == "pass"
    assert report.check(7).status == "pass"
    assert "when_required" in report.check(7).detail
    assert report.request_checksum_calculation == "when_required"
    assert 'request_checksum_calculation = "when_required"' in report.toml_block()
    assert report.failed


def test_checksums_rejected_over_https_aws_chunked(session, monkeypatch):
    endpoint = "https://s3.example.net"
    server = FakeS3(endpoint)
    server.install(session)
    server.reject_checksums = True
    monkeypatch.setattr(probe, "_http_get", server.http_get)
    report = run(session, endpoint)
    assert report.check(3).status == "fail"
    assert report.check(6).status == "pass"


def test_put_fails_even_without_checksums(fake, session):
    fake.reject_checksums = True
    fake.put = lambda url, req, body: fake.error(url, 403, "AccessDenied")
    report = run(session)
    assert statuses(report)[2] == "skip"  # nothing to read back
    assert report.check(2).detail == (
        "no test object: the path-style PUT failed (AccessDenied, HTTP 403)"
    )
    assert report.addressing_style is None
    assert all(statuses(report)[n] == "skip" for n in range(4, 8))
    assert "PUT failed even with when_required (AccessDenied, HTTP 403)" in report.check(4).detail
    assert report.request_checksum_calculation == "when_required"
    assert report.response_checksum_validation is None


def test_get_without_returned_checksum(fake, session):
    fake.return_checksum = None
    report = run(session)
    assert report.check(4).status == "pass"
    assert "no checksum" in report.check(4).detail


def test_get_with_bad_checksum(fake, session):
    fake.return_checksum = "bad"
    report = run(session)
    assert report.check(4).status == "fail"
    assert "checksum did not match" in report.check(4).detail
    assert report.response_checksum_validation == "when_required"


def test_get_checksum_mode_rejected(fake, session):
    fake.reject_checksum_mode = True
    report = run(session)
    assert report.check(4).status == "fail"
    assert "InvalidArgument, HTTP 400" in report.check(4).detail


@pytest.mark.parametrize(
    ("behaviour", "status", "text", "unsupported"),
    [
        ("enforce", "pass", "enforced", []),
        ("reject", "warn", "rejected (NotImplemented, HTTP 501)", ["conditional_writes"]),
        ("ignore", "fail", "ignored", ["conditional_writes"]),
    ],
)
def test_conditional_write(fake, session, behaviour, status, text, unsupported):
    fake.if_none_match = behaviour
    report = run(session)
    assert report.check(5).status == status
    assert text in report.check(5).detail
    assert report.unsupported == unsupported
    assert report.check(6).status == "pass"  # the presigned GET sees the current content
    if unsupported:
        assert 'unsupported = ["conditional_writes"]' in report.toml_block()


def test_presigned_get_fails(fake, session):
    fake.presign_status = 403
    report = run(session)
    assert report.check(6).status == "fail"
    assert report.check(6).detail == "HTTP 403"


def test_multipart_off_by_default(fake, session):
    report = run(session)
    assert report.check(7).status == "skip"
    assert "--multipart" in report.check(7).detail
    assert not any("uploadId" in r.query or "uploads" in r.query for r in fake.requests)


@pytest.mark.parametrize(("rejects", "algorithm"), [(False, "CRC32"), (True, None)])
def test_multipart_names_its_checksum_algorithm_at_the_start(fake, session, rejects, algorithm):
    # Garage refuses the part checksums at the end if the start didn't name the algorithm.
    fake.reject_checksums = rejects
    report = run(session, multipart=True)
    assert report.check(7).status == "pass"
    (create,) = [r for r in fake.requests if "uploads" in r.query]
    assert create.headers.get("x-amz-checksum-algorithm") == algorithm


def test_versioned_bucket_deletes_every_version(fake, session):
    fake.versioned = True
    fake.if_none_match = "ignore"
    report = run(session, multipart=True)
    assert fake.objects == {}
    deletes = [r for r in fake.requests if r.method == "DELETE"]
    assert deletes and all("versionId" in r.query for r in deletes)
    assert report.deleted == 4


def test_aws_endpoint_gets_no_suggestion(session, monkeypatch):
    endpoint = "https://s3.us-east-1.amazonaws.com"
    server = FakeS3(endpoint)
    server.install(session)
    monkeypatch.setattr(probe, "_http_get", server.http_get)
    report = run(session, endpoint)
    assert report.is_aws
    assert report.config_snippet() is None and report.toml_block() is None


def test_toml_block_is_valid_toml(fake, session):
    import tomllib

    fake.virtual_ok = False
    report = run(session, region="eu-central-1")
    data = tomllib.loads(report.toml_block())["provider"][0]
    assert data["endpoint_patterns"] == [r"^localhost$"]
    assert re.fullmatch(data["endpoint_patterns"][0], "localhost")
    assert data["default_region"] == "eu-central-1"
    assert data["notes"].startswith("TODO: unverified")


@pytest.mark.parametrize("bucket", ["", "a/b", "my bucket"])
def test_bad_bucket_name(session, bucket):
    with pytest.raises(ValueError):
        probe.run_probe(LOCAL, bucket, session=session)


# --- S4: the probe stays inside its prefix ---


def test_every_request_stays_inside_the_prefix(fake, session):
    fake.if_none_match = "ignore"
    report = run(session, multipart=True)
    assert fake.requests
    for req in fake.requests:
        assert req.bucket == BUCKET
        if req.key:
            assert req.key.startswith(report.prefix), req
        else:  # only HeadBucket touches the bucket itself: no Create/DeleteBucket, no listing
            assert req.method == "HEAD", req
    assert re.fullmatch(r"s3quirks-probe-[0-9a-f]{12}/", report.prefix)


def test_prefix_is_new_each_run(fake, session):
    assert run(session).prefix != run(session).prefix


def test_presigned_url_expires_within_60_seconds(fake, session):
    run(session)
    assert len(fake.presigned_urls) == 1
    assert int(parse_qs(urlsplit(fake.presigned_urls[0]).query)["X-Amz-Expires"][0]) <= 60


def test_failed_part_aborts_the_upload(fake, session):
    fake.fail_part = 2
    report = run(session, multipart=True)
    assert report.check(7).status == "fail"
    assert "InternalError, HTTP 500" in report.check(7).detail
    aborts = [r for r in fake.requests if r.method == "DELETE" and "uploadId" in r.query]
    assert len(aborts) == 1 and aborts[0].key.startswith(report.prefix)
    assert fake.uploads == {} and fake.objects == {}


def test_crash_mid_upload_still_aborts_and_deletes(fake, session):
    fake.crash_part = 2
    with pytest.raises(RuntimeError):
        run(session, multipart=True)
    assert any(r.method == "DELETE" and "uploadId" in r.query for r in fake.requests)
    assert fake.uploads == {} and fake.objects == {}


def test_cleanup_failure_is_reported(fake, session):
    original = fake.respond

    def no_deletes(url, req, body):
        if req.method == "DELETE" and "uploadId" not in req.query:
            return fake.error(url, 403, "AccessDenied")
        return original(url, req, body)

    fake.respond = no_deletes
    report = run(session)
    assert report.cleanup_errors == [
        f"could not delete {report.prefix}{name} (AccessDenied, HTTP 403)"
        for name in ("addressing.txt", "object.txt")
    ]
    assert report.failed


def test_cleanup_continues_after_an_unexpected_exception_in_the_abort(fake, session):
    original = fake.respond

    def crash_on_abort(url, req, body):
        if req.method == "DELETE" and "uploadId" in req.query:
            raise RuntimeError(LEAKY_MESSAGE)
        return original(url, req, body)

    fake.respond = crash_on_abort
    fake.fail_part = 2
    report = run(session, multipart=True)
    assert "InternalError, HTTP 500" in report.check(7).detail  # the first error is still shown
    assert report.cleanup_errors == [
        f"could not abort the multipart upload of {report.prefix}multipart.bin (RuntimeError)"
    ]
    assert report.deleted == 2
    assert fake.objects == {}
    assert report.failed


def test_cleanup_continues_after_an_unexpected_exception(fake, session):
    original = fake.respond

    def crash_on_first_object(url, req, body):
        if req.method == "DELETE" and req.key.endswith("/addressing.txt"):
            raise RuntimeError(LEAKY_MESSAGE)
        return original(url, req, body)

    fake.respond = crash_on_first_object
    report = run(session, multipart=True)
    assert report.cleanup_errors == [
        f"could not delete {report.prefix}addressing.txt (RuntimeError)"
    ]
    assert report.deleted == 2
    assert fake.keys() == {f"{report.prefix}addressing.txt"}
    assert report.failed


# --- S6: TLS ---


def test_warns_for_public_http_endpoint(session, monkeypatch):
    endpoint = "http://s3.example.net"
    server = FakeS3(endpoint)
    server.install(session)
    monkeypatch.setattr(probe, "_http_get", server.http_get)
    with pytest.warns(UserWarning, match="plain http://"):
        run(session, endpoint)


@pytest.mark.parametrize("endpoint", ["https://s3.example.net", LOCAL, "http://10.0.0.5"])
def test_no_warning_for_https_or_private_hosts(session, monkeypatch, endpoint):
    server = FakeS3(endpoint)
    server.install(session)
    monkeypatch.setattr(probe, "_http_get", server.http_get)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        run(session, endpoint)
    assert not [w for w in caught if "s3quirks" in str(w.message)]


def test_clients_keep_tls_verification(fake, session, monkeypatch):
    created = []
    original = session.client

    def spy(*args, **kwargs):
        created.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(session, "client", spy)
    run(session, "https://s3.example.net")
    assert created
    for kwargs in created:
        assert kwargs.get("verify", True) is not False


def test_presigned_fetch_verifies_tls():
    opener = probe._opener(None)
    https = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPSHandler)]
    assert len(https) == 1
    context = https[0]._context
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname


def test_presigned_fetch_has_no_redirect_or_other_scheme_handlers():
    handlers = {type(h) for h in probe._opener(None).handlers}
    assert urllib.request.HTTPRedirectHandler not in handlers
    for other in ("FileHandler", "FTPHandler", "DataHandler", "UnknownHandler"):
        assert getattr(urllib.request, other) not in handlers


@pytest.fixture
def local_server():
    """A local HTTP server: /redirect answers 302 to /target, /target answers 200."""
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{port}/target")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", hits
    finally:
        server.shutdown()
        server.server_close()


def test_presigned_fetch_does_not_follow_redirects(local_server, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "*")
    base, hits = local_server
    assert probe._http_get(f"{base}/target", None) == (200, b"ok")
    hits.clear()
    assert probe._http_get(f"{base}/redirect", None) == (302, b"")
    assert hits == ["/redirect"]  # /target was never requested


@pytest.mark.parametrize(
    "url", ["file:///etc/passwd", "ftp://example.net/k", "data:,hi", "FILE:///C:/x", "nope"]
)
def test_presigned_fetch_only_http_and_https(url, monkeypatch):
    opened = []
    monkeypatch.setattr(probe, "_opener", lambda ca_bundle: opened.append(url))
    with pytest.raises(probe.UnsupportedURLError):
        probe._http_get(url, None)
    assert opened == []


def test_presigned_redirect_fails_the_check(fake, session, monkeypatch):
    monkeypatch.setattr(probe, "_http_get", lambda url, ca_bundle: (307, b""))
    check = run(session).check(6)
    assert check.status == probe.FAIL
    assert "redirect" in check.detail


def test_presigned_non_http_url_fails_the_check(fake, session, monkeypatch):
    def not_http(url, ca_bundle):
        raise probe.UnsupportedURLError("only http and https URLs are fetched")

    monkeypatch.setattr(probe, "_http_get", not_http)
    check = run(session).check(6)
    assert check.status == probe.FAIL
    assert "not an http or https URL" in check.detail


# --- CLI ---


def cli_run(capsys, *argv):
    try:
        code = cli.main(list(argv))
    except SystemExit as e:
        code = e.code
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_cli_text_output(fake, capsys):
    fake.virtual_ok = False
    code, out, _ = cli_run(capsys, "probe", "--endpoint", LOCAL, "--bucket", BUCKET)
    assert code == 0
    assert "Endpoint host:  localhost" in out
    assert "Provider:       Custom S3-compatible endpoint (custom)" in out
    assert re.search(r"^1  Auth and reachability\s+pass\s+HeadBucket succeeded", out, re.M)
    assert re.search(r"^2  Virtual-host vs path addressing\s+warn", out, re.M)
    assert "Cleanup: deleted 2 test object(s)." in out
    assert "config = Config(" in out
    assert "[[provider]]" in out


def test_cli_exit_1_when_a_check_fails(fake, capsys):
    fake.reject_checksums = True
    code, out, _ = cli_run(capsys, "probe", "--endpoint", LOCAL, "--bucket", BUCKET)
    assert code == 1
    assert re.search(r"^3  PUT with default checksums\s+fail", out, re.M)


def test_cli_json(fake, capsys):
    code, out, _ = cli_run(
        capsys, "probe", "--endpoint", LOCAL, "--bucket", BUCKET, "--region", "eu-1", "--json"
    )
    assert code == 0
    data = json.loads(out)
    assert data["region"] == "eu-1"
    assert [c["status"] for c in data["checks"]] == ["pass"] * 6 + ["skip"]
    assert data["failed"] is False
    assert data["suggested_config"].startswith("from botocore.config import Config")
    assert data["toml_profile"].startswith("[[provider]]")


def test_cli_auth_failure_has_no_suggestion(fake, capsys):
    fake.head_bucket_status = 404
    code, out, _ = cli_run(capsys, "probe", "--endpoint", LOCAL, "--bucket", BUCKET)
    assert code == 1
    assert "No suggested settings" in out


@pytest.mark.parametrize(
    "argv",
    [
        ["--endpoint", "not a url", "--bucket", BUCKET],
        ["--endpoint", LOCAL, "--bucket", "a/b"],
        ["--endpoint", LOCAL],
        ["--bucket", BUCKET],
    ],
)
def test_cli_bad_input_exits_2(fake, capsys, argv):
    code, out, err = cli_run(capsys, "probe", *argv)
    assert code == 2
    assert out == ""
    assert "error" in err
    assert fake.requests == []


# --- S3: no secrets in output ---


def _leaky_setups():
    def auth(fake):
        fake.head_bucket_status = 403

    def checksums(fake):
        fake.reject_checksums = True
        fake.reject_checksum_mode = True

    def conditional(fake):
        fake.if_none_match = "reject"

    def multipart(fake):
        fake.fail_part = 1

    def virtual(fake):
        fake.virtual_ok = False

    def presign(fake):
        fake.presign_status = 403

    def cleanup(fake):
        original = fake.respond

        def no_deletes(url, req, body):
            if req.method == "DELETE":
                return fake.error(url, 403, "AccessDenied")
            return original(url, req, body)

        fake.respond = no_deletes

    def error_code(fake):
        fake.put = lambda url, req, body: fake.error(url, 400, FAKE_SECRET)

    return {
        f.__name__: f
        for f in (auth, checksums, conditional, multipart, virtual, presign, cleanup, error_code)
    }


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("setup", list(_leaky_setups()))
def test_probe_output_never_contains_secrets(fake, capsys, setup, as_json):
    fake.message = LEAKY_MESSAGE
    _leaky_setups()[setup](fake)
    argv = ["probe", "--endpoint", LOCAL, "--bucket", BUCKET, "--multipart"]
    _, out, err = cli_run(capsys, *argv, *(["--json"] if as_json else []))
    assert fake.presigned_urls or setup in ("auth", "error_code")  # the URL had secrets in it
    for secret in FORBIDDEN_IN_OUTPUT:
        assert secret not in out + err


def test_presigned_url_never_printed(fake, capsys):
    _, out, err = cli_run(capsys, "probe", "--endpoint", LOCAL, "--bucket", BUCKET)
    url = fake.presigned_urls[0]
    assert FAKE_KEY_ID in url and FAKE_TOKEN in url  # the URL really is sensitive
    assert url not in out + err
