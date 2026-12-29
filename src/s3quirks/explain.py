"""Plain-English hints for errors from S3-compatible providers, and install()."""

import functools
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import botocore.session
from botocore.exceptions import ClientError, ConnectionClosedError, EndpointConnectionError
from botocore.exceptions import ConnectionError as BotoConnectionError

from s3quirks.detect import find_profile, is_disabled, parse_endpoint
from s3quirks.profiles import Profile, load_profiles

NOTE_PREFIX = "s3quirks: "

# Errors worth a hint. Connection errors carry the URL botocore tried in .kwargs.
CONNECTION_ERRORS = (BotoConnectionError, ConnectionClosedError)
EXPLAINED_ERRORS = (ClientError, *CONNECTION_ERRORS)

# R1: errors that providers return when they reject boto3's default checksum headers.
# MissingContentLength is in Akamai's docs (see its profile in providers.toml).
CHECKSUM_ERROR_CODES = {
    "SignatureDoesNotMatch",
    "InvalidArgument",
    "BadDigest",
    "XAmzContentSHA256Mismatch",
    "NotImplemented",
    "InvalidRequest",
    "MissingContentLength",
}
UPLOAD_OPERATIONS = {"PutObject", "UploadPart", "CreateMultipartUpload", "CompleteMultipartUpload"}

# R2
REGION_ERROR_CODES = {
    "AuthorizationHeaderMalformed",
    "PermanentRedirect",
    "IllegalLocationConstraintException",
}
_REGION_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")  # anything else from the server is ignored

# R4: operations that only exist for one feature. Features that depend on request parameters
# (conditional writes, SSE-C, checksum headers) or make no API call (presigned POST) are not
# listed, so they never get this hint.
UNSUPPORTED_ERROR_CODES = {"NotImplemented", "MethodNotAllowed"}
OPERATION_FEATURES = {
    "PutObjectLockConfiguration": "object_lock",
    "GetObjectLockConfiguration": "object_lock",
    "PutObjectRetention": "object_lock",
    "GetObjectRetention": "object_lock",
    "PutObjectLegalHold": "object_lock",
    "GetObjectLegalHold": "object_lock",
    "PutBucketVersioning": "versioning",
    "GetBucketVersioning": "versioning",
    "ListObjectVersions": "versioning",
    "PutBucketAcl": "acl",
    "GetBucketAcl": "acl",
    "PutObjectAcl": "acl",
    "GetObjectAcl": "acl",
    "PutBucketLifecycle": "lifecycle",
    "GetBucketLifecycle": "lifecycle",
    "PutBucketLifecycleConfiguration": "lifecycle",
    "GetBucketLifecycleConfiguration": "lifecycle",
    "DeleteBucketLifecycle": "lifecycle",
    "PutBucketCors": "cors",
    "GetBucketCors": "cors",
    "DeleteBucketCors": "cors",
    "UploadPartCopy": "multipart_copy",
}
FEATURE_NAMES = {
    "object_lock": "object lock",
    "versioning": "versioning",
    "acl": "ACLs",
    "lifecycle": "lifecycle rules",
    "cors": "CORS",
    "multipart_copy": "multipart copy (UploadPartCopy)",
}


@dataclass(frozen=True)
class Context:
    """What is known about the client that raised an error. None means unknown."""

    profile: Profile | None = None
    endpoint_host: str | None = None
    region: str | None = None
    request_checksum_calculation: str | None = None

    @property
    def is_aws(self) -> bool:
        return self.profile is not None and self.profile.id == "aws"

    @property
    def is_other_provider(self) -> bool:
        return self.profile is not None and self.profile.id != "aws"


def client_context(client, provider: str | None = None) -> Context:
    """The Context for a boto3 S3 client. `provider` forces a profile, as in client()."""
    endpoint_url = client.meta.endpoint_url
    host, _ = parse_endpoint(endpoint_url)
    return Context(
        profile=find_profile(endpoint_url, provider),
        endpoint_host=host,
        region=client.meta.region_name,
        request_checksum_calculation=client.meta.config.request_checksum_calculation,
    )


def endpoint_context(endpoint_url: str | None, provider: str | None = None) -> Context:
    """The Context for an error from a plain boto3 client at `endpoint_url`.

    For when there is no client object, such as pasted error text. The request checksum mode
    is the one boto3 would use here: env vars or shared config, else boto3's default
    "when_supported". With neither `endpoint_url` nor `provider`, nothing is known.
    `provider="aws"` without an endpoint means plain AWS.
    """
    if endpoint_url is None and provider is None:
        return Context()
    if endpoint_url is None and provider == "aws":
        profile, host = load_profiles()["aws"], None
    else:
        profile = find_profile(endpoint_url, provider)
        host, _ = parse_endpoint(endpoint_url)
    session = botocore.session.Session()
    return Context(
        profile=profile,
        endpoint_host=host,
        request_checksum_calculation=session.get_config_variable("request_checksum_calculation"),
    )


def explain(
    exc: BaseException,
    client=None,
    *,
    endpoint_url: str | None = None,
    provider: str | None = None,
) -> str | None:
    """A plain-English cause and fix for a known failure, or None.

    Pass the `client` that raised `exc` so the rules that depend on its endpoint and settings
    can run. Without a client, pass `endpoint_url` (and `provider` for custom domains)
    instead; with neither, only the region rule applies. `provider` forces a profile, as in
    s3quirks.client().
    """
    if client is not None:
        context = client_context(client, provider)
    else:
        context = endpoint_context(endpoint_url, provider)
    return _explain(exc, context)


# Pasted error text. Only the error code, operation name, a region and the endpoint URL are
# taken from it; the rules see the message, but it is never printed.
_ERROR_CODE_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
_CLIENT_ERROR_RE = re.compile(
    r"An error occurred \(([A-Za-z0-9._-]{1,64})\) when calling the ([A-Za-z0-9]{1,64}) "
    r"operation(?: \(reached max retries: \d+\))?: ?([^\n]*)"
)
_XML_TAG_RE = r"<{0}>([^<]*)</{0}>"
_CONNECTION_RE = re.compile(r'(?:endpoint URL: "|SSL validation failed for )(https?://[^\s"]+)')


def parse_error(text: str) -> BaseException | None:
    """Turn a pasted error (a botocore traceback line or an S3 XML error body) into an exception.

    Returns a ClientError, an EndpointConnectionError, or None when the text holds neither.
    """
    error: dict[str, str] = {}
    operation = None
    match = _CLIENT_ERROR_RE.search(text)
    if match:
        error["Code"], operation, error["Message"] = match.groups()
    else:
        code = _xml_tag(text, "Code")
        if code is not None and _ERROR_CODE_RE.fullmatch(code):
            error = {"Code": code, "Message": _xml_tag(text, "Message") or ""}
    region = _xml_tag(text, "Region")
    if error and region is not None:
        error["Region"] = region
    if error:
        return ClientError({"Error": error}, operation)
    match = _CONNECTION_RE.search(text)
    if match:
        return EndpointConnectionError(endpoint_url=match.group(1))
    return None


def _xml_tag(text: str, tag: str) -> str | None:
    match = re.search(_XML_TAG_RE.format(tag), text)
    return match.group(1).strip() if match else None


def install(client, *, provider: str | None = None) -> None:
    """Make errors raised by `client` carry an s3quirks hint, when one applies.

    The hint is added with exc.add_note(), one note per line, each starting "s3quirks:".
    The exception is never replaced or swallowed. Does nothing when S3QUIRKS_DISABLE=1.

    botocore raises ClientError after its last event has fired, so no event handler can see
    the exception. Instead, the client's operation methods are wrapped; paginators, waiters
    and the transfer methods (upload_file, ...) call these same methods.
    """
    if is_disabled():
        return
    context = client_context(client, provider)
    for name in client.meta.method_to_api_mapping:
        method = getattr(client, name)
        if not getattr(method, "_s3quirks_hints", False):  # install() twice wraps once
            setattr(client, name, _with_hints(method, context))


def _with_hints(method, context: Context):
    @functools.wraps(method)
    def call(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except EXPLAINED_ERRORS as exc:
            _add_hint(exc, context)
            raise

    call._s3quirks_hints = True
    return call


def _add_hint(exc: BaseException, context: Context) -> None:
    if any(note.startswith(NOTE_PREFIX) for note in getattr(exc, "__notes__", ())):
        return
    try:
        hint = _explain(exc, context)
    except Exception:  # a broken rule must never hide the real error
        return
    for line in (hint or "").splitlines():
        exc.add_note(NOTE_PREFIX + line)


def _explain(exc: BaseException, context: Context) -> str | None:
    for rule in RULES:
        hint = rule(exc, context)
        if hint:
            return hint
    return None


# --- rules ---
#
# Hints are built only from fixed text, our own profile data, and values checked against a
# strict pattern. Error messages, URLs and response bodies are never copied in, because they
# can contain access key ids, signatures or presigned query strings.


def _checksum_rule(exc: BaseException, context: Context) -> str | None:
    """R1: the provider may reject the checksum headers boto3 >= 1.36 sends by default."""
    if not isinstance(exc, ClientError) or not context.is_other_provider:
        return None
    if context.request_checksum_calculation != "when_supported":
        return None
    code = _error_code(exc)
    text = f"{code} {_error_message(exc)}".lower()
    failed_upload = code in CHECKSUM_ERROR_CODES and exc.operation_name in UPLOAD_OPERATIONS
    if not failed_upload and "checksum" not in text and "aws-chunked" not in text:
        return None
    return (
        "This provider may reject the checksum headers boto3 >= 1.36 sends by default. Some "
        "providers and older self-hosted versions do; several have since fixed it.\n"
        "Fix: create the client with s3quirks.client(...), or pass\n"
        'Config(request_checksum_calculation="when_required", '
        'response_checksum_validation="when_required").\n'
        "Check: s3quirks probe shows whether this provider still needs when_required."
    )


def _region_rule(exc: BaseException, context: Context) -> str | None:
    """R2: the request was signed for the wrong region."""
    if _error_code(exc) not in REGION_ERROR_CODES:
        return None
    expected = _expected_region(exc)
    signed_for = f" ({context.region!r})" if context.region else ""
    if expected is None:
        return (
            f"Region mismatch: the server doesn't accept the region this client signs for"
            f"{signed_for}.\n"
            "Fix: pass the provider's region as region_name (see its docs, or the region in "
            "the endpoint hostname)."
        )
    return (
        f"Region mismatch: the server expects region {expected!r}, not the one this client "
        f"signs for{signed_for}.\n"
        f"Fix: pass region_name={expected!r}."
    )


def _addressing_rule(exc: BaseException, context: Context) -> str | None:
    """R3: connecting to <bucket>.<endpoint host> failed (virtual-host addressing)."""
    if not isinstance(exc, CONNECTION_ERRORS) or not context.is_other_provider:
        return None
    url = exc.kwargs.get("endpoint_url")
    host = urlsplit(url).hostname if isinstance(url, str) else None
    if not host or not context.endpoint_host or not host.endswith("." + context.endpoint_host):
        return None
    return (
        f"Could not connect to {host}: the bucket name was put in the hostname "
        "(virtual-host addressing), and the provider may not serve that host.\n"
        'Fix: use path-style addressing: Config(s3={"addressing_style": "path"}).'
    )


def _unsupported_rule(exc: BaseException, context: Context) -> str | None:
    """R4: the profile says the provider doesn't support this operation's feature."""
    if _error_code(exc) not in UNSUPPORTED_ERROR_CODES or not context.is_other_provider:
        return None
    feature = OPERATION_FEATURES.get(exc.operation_name)
    if feature is None or feature not in context.profile.unsupported:
        return None
    return (
        f"{context.profile.name} doesn't support {FEATURE_NAMES[feature]}.\n"
        f"Source: {context.profile.sources[0]}"
    )


def _wrong_endpoint_rule(exc: BaseException, context: Context) -> str | None:
    """R5: AWS doesn't know the access key, which may belong to another provider."""
    if _error_code(exc) != "InvalidAccessKeyId" or not context.is_aws:
        return None
    return (
        "AWS doesn't recognise this access key.\n"
        "If these keys belong to another provider, pass its endpoint_url, e.g. "
        's3quirks.client(endpoint_url="https://<provider-endpoint>").'
    )


RULES = (_checksum_rule, _region_rule, _addressing_rule, _unsupported_rule, _wrong_endpoint_rule)


def _error_code(exc: BaseException) -> str | None:
    if isinstance(exc, ClientError):
        return exc.response.get("Error", {}).get("Code")
    return None


def _error_message(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Message", ""))


def _expected_region(exc: BaseException) -> str | None:
    """The region the server asks for, from the error body or headers, if it looks valid."""
    error = exc.response.get("Error", {})
    headers = exc.response.get("ResponseMetadata", {}).get("HTTPHeaders", {})
    match = re.search(r"expecting '([^']*)'", str(error.get("Message", "")))
    candidates = (
        error.get("Region"),
        headers.get("x-amz-bucket-region"),
        match.group(1) if match else None,
    )
    for candidate in candidates:
        if isinstance(candidate, str) and _REGION_RE.fullmatch(candidate):
            return candidate
    return None
