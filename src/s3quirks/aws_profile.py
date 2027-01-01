"""A profile block for ~/.aws/config, for the AWS CLI and other AWS SDKs (`s3quirks aws-profile`).

The block holds only keys that AWS documents, and never credentials. Nothing here writes files.

- region, services, endpoint_url and the checksum keys: AWS SDKs and Tools Reference Guide
  https://docs.aws.amazon.com/sdkref/latest/guide/settings-reference.html
- addressing_style, nested under the profile's own `s3 =`: AWS CLI S3 configuration
  https://docs.aws.amazon.com/cli/latest/topic/s3-config.html
"""

import re

from s3quirks.detect import InputError, parse_endpoint
from s3quirks.factory import Settings

# Settings that s3quirks.client() applies but that neither of the pages above has a key for.
LEFT_OUT = ("signature_version",)

# The name, region and endpoint end up in a config file, where a line break or a bracket could
# start a new setting or section. So each has a short list of allowed characters instead of a list
# of bad ones. Always used with fullmatch(): "$" would allow a line break at the end.
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"  # one part of a hostname
# Section names: letters, numbers, hyphens and underscores
# (https://docs.aws.amazon.com/sdkref/latest/guide/file-format.html).
_NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")
_REGION_RE = re.compile(_LABEL)  # botocore also wants regions to be valid hostname parts
# No query or fragment: AWS documents only a scheme, a host and a path, and a query can hold a
# signature.
_ENDPOINT_RE = re.compile(
    rf"(?i:https?)://{_LABEL}(?:\.{_LABEL})*\.?(?::[0-9]{{1,5}})?(?:/[A-Za-z0-9._~%+/-]*)?"
)
_UNSAFE_RE = re.compile(r"[\x00-\x20\x7f-\xa0\u2028\u2029\[\]]")


def check_input(endpoint_url: str, name: str, region: str | None = None) -> None:
    """Raise InputError unless all three can go in a config file. Never echoes the value."""
    if not _NAME_RE.fullmatch(name):
        raise InputError(
            "--name must be 1 to 64 letters, digits, '-' or '_', and must not start with '-'"
        )
    if region is not None and (not _REGION_RE.fullmatch(region) or region.isdigit()):
        raise InputError(
            "--region must be 1 to 63 letters, digits or '-', not start or end with '-', and "
            "not be only digits"
        )
    # Before urlsplit(), which silently drops line breaks and tabs.
    if _UNSAFE_RE.search(endpoint_url):
        raise InputError(
            "endpoint_url must not contain spaces, line breaks, control characters or brackets "
            "(for an IPv6 address, use a hostname)"
        )
    parse_endpoint(endpoint_url)  # its own messages for a username or password, a bad port, ...
    if not _ENDPOINT_RE.fullmatch(endpoint_url):
        raise InputError(
            "endpoint_url must look like https://host[:port][/path], without a query or fragment"
        )


def profile_block(endpoint_url: str, name: str, settings: Settings) -> str:
    """The text to paste into ~/.aws/config. Call check_input() first."""
    profile = settings.profile
    comments = [
        f"Settings for {profile.name} ({profile.id}). Paste them into ~/.aws/config.",
        f"Credentials are not included. To add yours: aws configure --profile {name}",
        f"Left out: signature_version = {settings.signature_version}, which s3quirks.client() "
        "also sets. The AWS SDK and AWS CLI docs have no key for it.",
    ]
    if profile.checksum_warning:
        comments.append(f"Warning: {profile.checksum_warning}")
    lines = [
        *(f"# {comment}" for comment in comments),
        "[default]" if name == "default" else f"[profile {name}]",
        f"region = {settings.region}",
        f"request_checksum_calculation = {settings.request_checksum_calculation}",
        f"response_checksum_validation = {settings.response_checksum_validation}",
        f"services = s3quirks-{name}",
        "s3 =",
        f"  addressing_style = {settings.addressing_style}",
        "",
        f"[services s3quirks-{name}]",
        "s3 =",
        f"  endpoint_url = {endpoint_url}",
    ]
    return "\n".join(lines)
