"""Load and validate provider profiles from providers.toml."""

import datetime
import re
import tomllib
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from s3quirks.aws import aws_sample_hosts

ADDRESSING_STYLES = ("virtual", "path", "auto")
CHECKSUM_MODES = ("when_required", "when_supported")
FEATURE_IDS = (
    "object_lock",
    "versioning",
    "conditional_writes",
    "checksum_headers",
    "presigned_post",
    "acl",
    "lifecycle",
    "cors",
    "sse_c",
    "multipart_copy",
)

# Fields that would change boto3's behaviour. The "aws" profile must not set any of them.
_OVERRIDE_FIELDS = (
    "region_from_host",
    "default_region",
    "addressing_style",
    "request_checksum_calculation",
    "response_checksum_validation",
)

# Always used with fullmatch(): "$" would allow a line break at the end.
_ID_RE = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
# For text that aws-profile prints as a comment in a config file, where a second line would be a
# setting.
_ONE_LINE_RE = re.compile(r"[ -~]+")
HOST_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"  # one part of a hostname
_STR_FIELDS = (
    "region_from_host",
    "default_region",
    "addressing_style",
    "request_checksum_calculation",
    "response_checksum_validation",
    "checksum_warning",
    "notes",
)
_LIST_FIELDS = ("endpoint_patterns", "unsupported", "sources")
_KNOWN_KEYS = {"id", "name", "last_verified", "value_sources", *_STR_FIELDS, *_LIST_FIELDS}

# Provider facts: every one of these that a profile sets can be traced in `value_sources`.
VALUE_FIELDS = ("endpoint_patterns", *_OVERRIDE_FIELDS, "checksum_warning", "unsupported")


class ProfileError(ValueError):
    """A provider profile is malformed."""


@dataclass(frozen=True)
class Profile:
    """boto3 settings for one S3-compatible provider. None means "not set by this profile"."""

    id: str
    name: str
    last_verified: datetime.date | None  # None only for the built-in "custom" fallback
    endpoint_patterns: tuple[str, ...] = ()
    region_from_host: str | None = None
    default_region: str | None = None
    addressing_style: str | None = None
    request_checksum_calculation: str | None = None
    response_checksum_validation: str | None = None
    # Set when the provider's docs say that when_required may not be enough. One line.
    checksum_warning: str | None = None
    unsupported: tuple[str, ...] = ()
    notes: str = ""
    sources: tuple[str, ...] = ()
    # Field name -> the URLs in `sources` that back its value.
    value_sources: dict[str, tuple[str, ...]] = field(default_factory=dict, hash=False)
    # Set by detect(), never by providers.toml: the region read from the endpoint hostname with
    # region_from_host. Kept apart from default_region because it has a higher precedence.
    host_region: str | None = None


def is_region(value: str) -> bool:
    """Whether `value` can be a region name. botocore wants them to be valid hostname parts."""
    return bool(re.fullmatch(HOST_LABEL, value)) and not value.isdigit()


def load_profiles(path: Path | str | None = None) -> dict[str, Profile]:
    """Load profiles from `path`, or from the bundled providers.toml. Keyed by id."""
    if path is None:
        text = resources.files("s3quirks").joinpath("data", "providers.toml").read_text("utf-8")
    else:
        text = Path(path).read_text(encoding="utf-8")
    return parse_profiles(text)


def parse_profiles(text: str) -> dict[str, Profile]:
    """Parse and validate providers.toml content."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ProfileError(f"invalid TOML: {e}") from e

    extra = set(data) - {"provider"}
    if extra:
        raise ProfileError(f"unknown top-level keys: {sorted(extra)}")
    entries = data.get("provider", [])
    if not isinstance(entries, list):
        raise ProfileError("'provider' must be an array of tables ([[provider]])")

    profiles: dict[str, Profile] = {}
    for entry in entries:
        profile = profile_from_dict(entry)
        if profile.id in profiles:
            raise ProfileError(f"duplicate provider id {profile.id!r}")
        profiles[profile.id] = profile
    return profiles


def profile_from_dict(entry: dict) -> Profile:
    """Validate one [[provider]] table and build a Profile."""
    if not isinstance(entry, dict):
        raise ProfileError("each provider must be a table")

    pid = entry.get("id")
    if not isinstance(pid, str) or not _ID_RE.fullmatch(pid):
        raise ProfileError(f"provider id must be lowercase letters, digits and dashes: {pid!r}")

    def fail(message: str) -> ProfileError:
        return ProfileError(f"provider {pid!r}: {message}")

    unknown = set(entry) - _KNOWN_KEYS
    if unknown:
        raise fail(f"unknown keys {sorted(unknown)}")

    name = entry.get("name")
    if not isinstance(name, str) or not name.strip():
        raise fail("'name' must be a non-empty string")
    if not _ONE_LINE_RE.fullmatch(name):
        raise fail("'name' must be one line of printable ASCII text")

    last_verified = entry.get("last_verified")
    if isinstance(last_verified, datetime.datetime) or not isinstance(last_verified, datetime.date):
        raise fail("'last_verified' must be a TOML date like 2026-12-10")

    for key in _STR_FIELDS:
        if key in entry and not isinstance(entry[key], str):
            raise fail(f"{key!r} must be a string")
    for key in _LIST_FIELDS:
        value = entry.get(key, [])
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise fail(f"{key!r} must be a list of strings")

    _check_choice(entry, "addressing_style", ADDRESSING_STYLES, fail)
    _check_choice(entry, "request_checksum_calculation", CHECKSUM_MODES, fail)
    _check_choice(entry, "response_checksum_validation", CHECKSUM_MODES, fail)

    if not _ONE_LINE_RE.fullmatch(entry.get("checksum_warning", "-")):
        raise fail("'checksum_warning' must be one line of printable ASCII text")

    if "default_region" in entry and not is_region(entry["default_region"]):
        raise fail(
            "'default_region' must be 1 to 63 letters, digits or '-', not start or end with '-', "
            "and not be only digits"
        )

    for feature in entry.get("unsupported", []):
        if feature not in FEATURE_IDS:
            raise fail(f"unknown feature id {feature!r} in 'unsupported'")

    for pattern in entry.get("endpoint_patterns", []):
        regex = _compile(pattern, "endpoint_patterns", fail)
        if pid != "aws":
            # No profile other than "aws" may match an AWS hostname (S2).
            for host in aws_sample_hosts():
                if regex.fullmatch(host):
                    raise fail(f"pattern {pattern!r} matches the AWS hostname {host!r}")
    if pid == "aws":
        overrides = [key for key in _OVERRIDE_FIELDS if key in entry]
        if overrides:
            raise fail(f"the aws profile must not change boto3 settings, but sets {overrides}")
    if "region_from_host" in entry:
        regex = _compile(entry["region_from_host"], "region_from_host", fail)
        if regex.groups < 1:
            raise fail("'region_from_host' needs a capture group for the region")

    sources = entry.get("sources", [])
    if pid != "aws" and not sources:
        raise fail("'sources' must list at least one official docs URL")
    for url in sources:
        if not url.startswith("https://"):
            raise fail(f"source is not an https URL: {url!r}")
    _check_value_sources(entry, fail)

    return Profile(
        id=pid,
        name=name,
        last_verified=last_verified,
        endpoint_patterns=tuple(entry.get("endpoint_patterns", [])),
        region_from_host=entry.get("region_from_host"),
        default_region=entry.get("default_region"),
        addressing_style=entry.get("addressing_style"),
        request_checksum_calculation=entry.get("request_checksum_calculation"),
        response_checksum_validation=entry.get("response_checksum_validation"),
        checksum_warning=entry.get("checksum_warning"),
        unsupported=tuple(entry.get("unsupported", [])),
        notes=entry.get("notes", ""),
        sources=tuple(sources),
        value_sources={k: tuple(urls) for k, urls in entry.get("value_sources", {}).items()},
    )


def _check_choice(entry: dict, key: str, allowed: tuple[str, ...], fail) -> None:
    if key in entry and entry[key] not in allowed:
        raise fail(f"{key!r} must be one of {list(allowed)}, got {entry[key]!r}")


def _check_value_sources(entry: dict, fail) -> None:
    value_sources = entry.get("value_sources", {})
    if not isinstance(value_sources, dict):
        raise fail("'value_sources' must be a table")
    for key, urls in value_sources.items():
        if key not in VALUE_FIELDS or key not in entry:
            raise fail(f"'value_sources' names {key!r}, which is not a value in this profile")
        if not isinstance(urls, list) or not urls:
            raise fail(f"'value_sources' for {key!r} must be a non-empty list of URLs")
        for url in urls:
            if url not in entry.get("sources", []):
                raise fail(f"'value_sources' for {key!r} is not in 'sources': {url!r}")


def _compile(pattern: str, key: str, fail) -> re.Pattern:
    try:
        return re.compile(pattern)
    except re.error as e:
        raise fail(f"bad regex in {key!r}: {pattern!r} ({e})") from e
