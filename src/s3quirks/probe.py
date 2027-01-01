"""Live checks against an S3-compatible endpoint (`s3quirks probe`).

Safety rules (see SPEC.md, S3-S6):

- Credentials come only from the normal boto3 credential chain.
- Only keys under a fresh `s3quirks-probe-<random>/` prefix are written, read, deleted or
  aborted. Buckets are never created, deleted or listed.
- Everything written is deleted in a `finally` block, and an unfinished multipart upload is
  aborted in one, even when a check fails.
- Presigned URLs expire within 60 seconds and are never printed. The presigned GET fetches
  only http(s) URLs and never follows redirects.
- Results hold only error codes, HTTP status codes and exception class names: never error
  messages, headers or URLs, which can carry access key ids, signatures or tokens.
- TLS verification is never turned off.
"""

import datetime
import json
import re
import secrets
import ssl
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from http.client import HTTPException
from urllib.parse import urlsplit

from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    FlexibleChecksumError,
    NoCredentialsError,
)

from s3quirks import __version__
from s3quirks.detect import InputError, find_profile, is_ip_address, parse_endpoint
from s3quirks.factory import SIGNATURE_VERSION, _boto3_session, resolve, warn_if_insecure

PASS, WARN, FAIL, SKIP = "pass", "warn", "fail", "skip"
PREFIX_START = "s3quirks-probe-"
PRESIGN_EXPIRES = 60  # seconds; S4 says at most 60
PART_SIZE = 5 * 1024 * 1024  # the smallest part S3 allows, except for the last one
BODY = b"s3quirks probe object\n"
SECOND_BODY = b"s3quirks probe object, second write\n"

CHECK_NAMES = {
    1: "Auth and reachability",
    2: "Virtual-host vs path addressing",
    3: "PUT with default checksums",
    4: "GET with checksum validation",
    5: "Conditional write",
    6: "Presigned GET URL",
    7: "Multipart upload",
}
_PART_CHECKSUMS = (
    "ChecksumCRC32",
    "ChecksumCRC32C",
    "ChecksumCRC64NVME",
    "ChecksumSHA1",
    "ChecksumSHA256",
)
_SAFE_CODE_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
_BUCKET_RE = re.compile(r"[A-Za-z0-9._-]{1,255}")


@dataclass(frozen=True)
class CheckResult:
    number: int
    name: str
    status: str  # PASS, WARN, FAIL or SKIP
    detail: str


@dataclass
class ProbeReport:
    """What the probe found, plus the settings it suggests. None means "not decided"."""

    endpoint_host: str
    provider_id: str
    provider_name: str
    bucket: str
    region: str | None
    region_given: bool
    prefix: str
    checks: list[CheckResult] = field(default_factory=list)
    deleted: int = 0
    cleanup_errors: list[str] = field(default_factory=list)
    addressing_style: str | None = None
    request_checksum_calculation: str | None = None
    response_checksum_validation: str | None = None
    unsupported: list[str] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return any(check.status == FAIL for check in self.checks) or bool(self.cleanup_errors)

    @property
    def is_aws(self) -> bool:
        return self.provider_id == "aws"

    @property
    def has_suggestion(self) -> bool:
        return not self.is_aws and self.request_checksum_calculation is not None

    def check(self, number: int) -> CheckResult:
        return next(check for check in self.checks if check.number == number)

    def config_snippet(self) -> str | None:
        """Python code for a botocore Config with the suggested settings."""
        if not self.has_suggestion:
            return None
        lines = []
        if self.region:
            lines.append(f"region_name={json.dumps(self.region)},")
        if self.addressing_style:
            lines.append(f's3={{"addressing_style": "{self.addressing_style}"}},')
        lines.append(f'request_checksum_calculation="{self.request_checksum_calculation}",')
        if self.response_checksum_validation:
            lines.append(f'response_checksum_validation="{self.response_checksum_validation}",')
        lines.append(f'signature_version="{SIGNATURE_VERSION}",')
        body = "".join(f"    {line}\n" for line in lines)
        return f"from botocore.config import Config\n\nconfig = Config(\n{body})"

    def toml_block(self) -> str | None:
        """A [[provider]] block for providers.toml, to fill in and back with official docs."""
        if not self.has_suggestion:
            return None
        today = datetime.date.today().isoformat()
        lines = [
            "[[provider]]",
            'id = "TODO"',
            'name = "TODO"',
            f"endpoint_patterns = ['^{re.escape(self.endpoint_host)}$']",
        ]
        if self.region_given and self.region:
            lines.append(f"default_region = {json.dumps(self.region)}")
        if self.addressing_style:
            lines.append(f'addressing_style = "{self.addressing_style}"')
        lines.append(f'request_checksum_calculation = "{self.request_checksum_calculation}"')
        if self.response_checksum_validation:
            lines.append(f'response_checksum_validation = "{self.response_checksum_validation}"')
        if self.unsupported:
            lines.append(f"unsupported = {json.dumps(self.unsupported)}")
        lines += [
            f'notes = "TODO: unverified - from s3quirks probe {__version__} on {today}; '
            'confirm every value in the official docs."',
            "sources = []  # TODO: official docs URLs for every value (required)",
            f"last_verified = {today}",
        ]
        return "\n".join(lines)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["failed"] = self.failed
        data["suggested_config"] = self.config_snippet()
        data["toml_profile"] = self.toml_block()
        return data


def run_probe(
    endpoint_url: str,
    bucket: str,
    *,
    region: str | None = None,
    multipart: bool = False,
    session=None,
) -> ProbeReport:
    """Run the live checks against `bucket` at `endpoint_url` and return the report.

    Credentials come from `session` (a boto3 or botocore session) or the default boto3 chain.
    Raises InputError (a ValueError) for a bad endpoint URL or bucket name.
    """
    host, _ = parse_endpoint(endpoint_url)
    if not _BUCKET_RE.fullmatch(bucket):
        raise InputError("bucket names use only letters, digits, '.', '-' and '_'")
    warn_if_insecure(endpoint_url)
    boto3_session = _boto3_session(session)
    profile = find_profile(endpoint_url)
    settings = resolve(endpoint_url, region_name=region, session=boto3_session)
    report = ProbeReport(
        endpoint_host=host,
        provider_id=profile.id,
        provider_name=profile.name,
        bucket=bucket,
        region=region or settings.region,
        region_given=region is not None,
        prefix=f"{PREFIX_START}{secrets.token_hex(6)}/",
    )
    _Probe(report, endpoint_url, boto3_session, multipart).run()
    return report


class _Probe:
    def __init__(self, report: ProbeReport, endpoint_url: str, session, multipart: bool):
        self.report = report
        self.bucket = report.bucket
        self.prefix = report.prefix
        self.key = report.prefix + "object.txt"
        self.endpoint_url = endpoint_url
        self.session = session
        self.multipart = multipart
        self.ca_bundle = session._session.get_config_variable("ca_bundle")
        # Path-style works on nearly every server, so it is the base for the other checks.
        self.safe = self._client("path", "when_required")
        self.defaults = self._client("path", "when_supported")
        self.written: list[tuple[str, str | None]] = []  # (key, version id)
        self.body: bytes | None = None  # what the object at self.key holds now
        self.virtual_works: bool | None = None

    def _client(self, addressing_style: str, checksums: str):
        config = Config(
            region_name=self.report.region,
            s3={"addressing_style": addressing_style},
            request_checksum_calculation=checksums,
            response_checksum_validation=checksums,
            signature_version=SIGNATURE_VERSION,  # as s3quirks.client() sets it
            # One attempt: a probe wants each server answer as it is, and quickly.
            retries={"mode": "standard", "total_max_attempts": 1},
            connect_timeout=10,
        )
        return self.session.client("s3", endpoint_url=self.endpoint_url, config=config)

    # --- flow ---

    def run(self) -> None:
        try:
            self._run_checks()
        finally:
            self._cleanup()
        self._suggest()

    def _run_checks(self) -> None:
        if self._check(1, self._auth) == FAIL:
            return self._skip_from(2, "check 1 failed")
        self._check(2, self._addressing)
        self._check(3, self._put_default)
        if self.body is None:
            reason = self._put_safe()
            if reason:
                return self._skip_from(
                    4, f"no test object: PUT failed even with when_required ({reason})"
                )
        self._check(4, self._get_validated)
        self._check(5, self._conditional_write)
        self._check(6, self._presigned_get)
        self._check(7, self._multipart)

    def _check(self, number: int, run) -> str:
        status, detail = run()
        self.report.checks.append(CheckResult(number, CHECK_NAMES[number], status, detail))
        return status

    def _skip_from(self, first: int, reason: str) -> None:
        for number in range(first, len(CHECK_NAMES) + 1):
            detail = reason
            if number == 7 and not self.multipart:
                detail = "not run; pass --multipart to upload 5 MiB + 1 byte"
            self.report.checks.append(CheckResult(number, CHECK_NAMES[number], SKIP, detail))

    # --- checks ---

    def _auth(self) -> tuple[str, str]:
        try:
            self.safe.head_bucket(Bucket=self.bucket)
        except (ClientError, BotoCoreError) as exc:
            status = _http_status(exc)
            meaning = {
                301: "the bucket is in another region or behind another endpoint",
                400: "bad request; check the region",
                403: "access denied; check the credentials and their rights on the bucket",
                404: "bucket not found",
            }.get(status)
            return FAIL, describe_error(exc) + (f": {meaning}" if meaning else "")
        return PASS, "HeadBucket succeeded (path-style)"

    def _addressing(self) -> tuple[str, str]:
        if is_ip_address(self.report.endpoint_host):
            return SKIP, "the endpoint is an IP address, so the bucket can't go in the hostname"
        # An answer alone proves nothing: a server that ignores the hostname (Garage without
        # root_domain) answers 200 for any bucket. So write an object path-style and read it back
        # with the bucket in the hostname. Never the other way round: such a server would take
        # the first part of the key for the bucket, and the write could land outside the prefix.
        virtual = self._client("virtual", "when_required")
        key = self.prefix + "addressing.txt"
        body = f"s3quirks probe addressing {secrets.token_hex(16)}\n".encode()
        try:
            if not self._in_hostname(virtual, key):
                return SKIP, "this bucket name can't go in the hostname, so boto3 uses path-style"
            self._track(key, self.safe.put_object(Bucket=self.bucket, Key=key, Body=body))
        except (ClientError, BotoCoreError) as exc:
            return SKIP, f"no test object: the path-style PUT failed ({describe_error(exc)})"
        try:
            received = virtual.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except (ClientError, BotoCoreError) as exc:
            self.virtual_works = False
            return WARN, f"path-style works; virtual-host fails ({describe_error(exc)})"
        if received != body:
            self.virtual_works = False
            return WARN, "path-style works; virtual-host returned different content"
        self.virtual_works = True
        return PASS, "virtual-host and path-style both reach the same object"

    def _in_hostname(self, virtual, key: str) -> bool:
        """Whether botocore puts the bucket in the hostname. With names that can't be there (such
        as "my.bucket" over https) it uses path-style, even when told to use "virtual"."""
        url = virtual.generate_presigned_url(  # made locally, no request; never printed
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=PRESIGN_EXPIRES
        )
        return urlsplit(url).hostname == f"{self.bucket}.{urlsplit(self.endpoint_url).hostname}"

    def _put_default(self) -> tuple[str, str]:
        try:
            self._put(self.defaults, BODY)
        except (ClientError, BotoCoreError) as exc:
            return FAIL, (
                f"rejected ({describe_error(exc)}); use request_checksum_calculation="
                '"when_required"'
            )
        return PASS, 'accepted with request_checksum_calculation="when_supported"'

    def _put_safe(self) -> str | None:
        """Write the test object without checksums. Returns why it failed, or None."""
        try:
            self._put(self.safe, BODY)
        except (ClientError, BotoCoreError) as exc:
            return describe_error(exc)
        return None

    def _get_validated(self) -> tuple[str, str]:
        try:
            response = self.defaults.get_object(Bucket=self.bucket, Key=self.key)
            body = response["Body"].read()
        except (ClientError, BotoCoreError) as exc:
            return FAIL, (
                f'failed ({describe_error(exc)}); use response_checksum_validation="when_required"'
            )
        if body != self.body:
            return FAIL, "the object came back with different content"
        headers = response["ResponseMetadata"].get("HTTPHeaders", {})
        algorithms = sorted(
            name.removeprefix("x-amz-checksum-").upper()
            for name in headers
            if name.startswith("x-amz-checksum-") and name != "x-amz-checksum-type"
        )
        if algorithms:
            return PASS, f"works; the provider returned a {', '.join(algorithms)} checksum"
        return PASS, "works; the provider returned no checksum, so nothing was validated"

    def _conditional_write(self) -> tuple[str, str]:
        try:
            response = self.safe.put_object(
                Bucket=self.bucket, Key=self.key, Body=SECOND_BODY, IfNoneMatch="*"
            )
        except ClientError as exc:
            if _http_status(exc) == 412:
                return PASS, "enforced: the second PUT got 412 Precondition Failed"
            self.report.unsupported.append("conditional_writes")
            return WARN, f"rejected ({describe_error(exc)}): If-None-Match is not supported"
        except BotoCoreError as exc:
            return FAIL, describe_error(exc)
        self._track(self.key, response)
        self.body = SECOND_BODY
        self.report.unsupported.append("conditional_writes")
        return FAIL, "ignored: the second PUT overwrote the object despite If-None-Match: *"

    def _presigned_get(self) -> tuple[str, str]:
        try:
            url = self.safe.generate_presigned_url(
                "get_object",
                Params={"Bucket": self.bucket, "Key": self.key},
                ExpiresIn=PRESIGN_EXPIRES,
            )
            status, body = _http_get(url, self.ca_bundle)
        except (BotoCoreError, OSError, HTTPException, UnsupportedURLError) as exc:
            return FAIL, describe_error(exc)
        if 300 <= status < 400:
            return FAIL, f"HTTP {status}: a redirect, which the probe does not follow"
        if status != 200:
            return FAIL, f"HTTP {status}"
        if body != self.body:
            return FAIL, "the URL returned different content"
        return PASS, f"works (URL valid for {PRESIGN_EXPIRES} s, not shown)"

    def _multipart(self) -> tuple[str, str]:
        if not self.multipart:
            return SKIP, "not run; pass --multipart to upload 5 MiB + 1 byte"
        # Use the checksum mode the probe will suggest, so the suggestion is what was tested.
        default_ok = self.report.check(3).status == PASS
        client, mode = (
            (self.defaults, "when_supported") if default_ok else (self.safe, "when_required")
        )
        # boto3's upload_file() names the algorithm when it starts an upload with checksums. Some
        # servers (Garage) refuse the part checksums at the end without it.
        algorithm = {"ChecksumAlgorithm": "CRC32"} if default_ok else {}
        key = self.prefix + "multipart.bin"
        upload_id = None
        completed = False
        try:
            upload_id = client.create_multipart_upload(Bucket=self.bucket, Key=key, **algorithm)[
                "UploadId"
            ]
            parts = []
            for number, data in ((1, b"\0" * PART_SIZE), (2, b"\0")):
                response = client.upload_part(
                    Bucket=self.bucket, Key=key, UploadId=upload_id, PartNumber=number, Body=data
                )
                part = {"PartNumber": number, "ETag": response["ETag"]}
                part.update({k: response[k] for k in _PART_CHECKSUMS if k in response})
                parts.append(part)
            response = client.complete_multipart_upload(
                Bucket=self.bucket, Key=key, UploadId=upload_id, MultipartUpload={"Parts": parts}
            )
            completed = True
            self._track(key, response)
        except (ClientError, BotoCoreError) as exc:
            return FAIL, f"failed with {mode} checksums ({describe_error(exc)})"
        finally:
            if upload_id is not None and not completed:
                self._abort(key, upload_id)
        return PASS, f"5 MiB + 1 byte in 2 parts, {mode} checksums"

    # --- writes and cleanup ---

    def _put(self, client, body: bytes) -> None:
        response = client.put_object(Bucket=self.bucket, Key=self.key, Body=body)
        self._track(self.key, response)
        self.body = body

    def _track(self, key: str, response: dict) -> None:
        self.written.append((key, response.get("VersionId")))

    def _abort(self, key: str, upload_id: str) -> None:
        try:
            self.safe.abort_multipart_upload(Bucket=self.bucket, Key=key, UploadId=upload_id)
        except Exception as exc:  # whatever goes wrong here, the objects still get deleted
            self.report.cleanup_errors.append(
                f"could not abort the multipart upload of {key} ({describe_error(exc)})"
            )

    def _cleanup(self) -> None:
        """Delete every object version the probe wrote. Only ever keys under the prefix.

        Whatever goes wrong with one delete, the others still run.
        """
        for key, version_id in dict.fromkeys(self.written):
            if not key.startswith(self.prefix):  # can't happen; never touch anything else
                continue
            extra = {"VersionId": version_id} if version_id else {}
            try:
                self.safe.delete_object(Bucket=self.bucket, Key=key, **extra)
            except Exception as exc:
                self.report.cleanup_errors.append(f"could not delete {key} ({describe_error(exc)})")
            else:
                self.report.deleted += 1

    # --- suggestion ---

    def _suggest(self) -> None:
        report = self.report
        statuses = {check.number: check.status for check in report.checks}
        if self.virtual_works is False:
            report.addressing_style = "path"
        if statuses.get(3) == PASS and statuses.get(7) != FAIL:
            report.request_checksum_calculation = "when_supported"
        elif statuses.get(3) == FAIL or statuses.get(7) == FAIL:
            report.request_checksum_calculation = "when_required"
        if statuses.get(4) == PASS:
            report.response_checksum_validation = "when_supported"
        elif statuses.get(4) == FAIL:
            report.response_checksum_validation = "when_required"


def describe_error(exc: BaseException) -> str:
    """A short description that never includes the error message, headers or URL."""
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code")
        status = _http_status(exc)
        if not isinstance(code, str) or not _SAFE_CODE_RE.fullmatch(code) or code == str(status):
            return f"HTTP {status}"
        return f"{code}, HTTP {status}"
    if isinstance(exc, NoCredentialsError):
        return "no credentials found in the boto3 credential chain"
    if isinstance(exc, EndpointConnectionError | ConnectTimeoutError):
        return "could not connect"
    if isinstance(exc, FlexibleChecksumError):
        return "the response checksum did not match"
    if isinstance(exc, urllib.error.URLError):
        return "could not connect"
    if isinstance(exc, UnsupportedURLError):
        return "the presigned URL is not an http or https URL"
    return type(exc).__name__


def _http_status(exc: BaseException) -> int | None:
    if isinstance(exc, ClientError):
        return exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return None


class UnsupportedURLError(ValueError):
    """The probe only fetches http:// and https:// URLs."""


def _http_get(url: str, ca_bundle: str | None) -> tuple[int, bytes]:
    """GET an http(s) `url` with TLS verification on, without following redirects.

    Returns (status, body); the body is empty on errors and for redirects (3xx).
    """
    if urlsplit(url).scheme.lower() not in ("http", "https"):
        raise UnsupportedURLError("only http and https URLs are fetched")
    try:
        with _opener(ca_bundle).open(url, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as e:
        e.close()
        return e.code, b""


def _opener(ca_bundle: str | None) -> urllib.request.OpenerDirector:
    """An opener for http and https only, with TLS verification and no redirect handler.

    Built by hand instead of with build_opener(), which adds handlers for redirects and for
    file:, ftp: and data: URLs. Without a redirect handler a 3xx answer raises HTTPError.
    """
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(),  # honour HTTP(S)_PROXY like urlopen() and boto3 do
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=ca_bundle)),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener
