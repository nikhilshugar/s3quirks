"""Endpoint URL -> Profile."""

import dataclasses
import functools
import ipaddress
import re
from urllib.parse import urlsplit

from s3quirks.profiles import Profile, load_profiles

MAX_HOSTNAME_LENGTH = 253


@functools.cache
def _bundled_profiles() -> tuple[Profile, ...]:
    return tuple(load_profiles().values())


def parse_endpoint(endpoint_url: str) -> tuple[str, int | None]:
    """Return (hostname, explicit port) for an endpoint URL.

    The hostname is lowercased and has one trailing dot removed. Raises ValueError for a URL
    without a hostname, a hostname over 253 characters, or a bad port.
    """
    parts = urlsplit(endpoint_url)
    host = parts.hostname or ""  # .hostname drops userinfo and lowercases
    if host.endswith("."):
        host = host[:-1]
    if parts.scheme.lower() not in ("http", "https") or not host:
        raise ValueError(f"endpoint_url must look like https://host, got {endpoint_url!r}")
    if len(host) > MAX_HOSTNAME_LENGTH:
        raise ValueError(f"hostname is longer than {MAX_HOSTNAME_LENGTH} characters")
    try:
        port = parts.port
    except ValueError as e:
        raise ValueError(f"bad port in endpoint_url: {e}") from e
    return host, port


def detect(endpoint_url: str | None) -> Profile | None:
    """Find the provider profile for an endpoint URL.

    Returns None when `endpoint_url` is None (plain AWS). Unknown non-AWS endpoints get the
    generic fallback profile (id "custom"). When the matched profile has `region_from_host`,
    the region found in the hostname is returned as `default_region`.
    """
    if endpoint_url is None:
        return None
    host, port = parse_endpoint(endpoint_url)
    for profile in _bundled_profiles():
        if any(re.fullmatch(pattern, host) for pattern in profile.endpoint_patterns):
            return _with_region_from_host(profile, host)
    return custom_profile(host, port)


def custom_profile(host: str, port: int | None) -> Profile:
    """The generic fallback for an unknown, non-AWS endpoint."""
    return Profile(
        id="custom",
        name="Custom S3-compatible endpoint",
        last_verified=None,
        default_region="us-east-1",
        addressing_style="path" if _prefers_path_style(host, port) else "auto",
        request_checksum_calculation="when_required",
        response_checksum_validation="when_required",
        notes="Unknown non-AWS endpoint: generic fallback settings.",
    )


def _with_region_from_host(profile: Profile, host: str) -> Profile:
    if profile.region_from_host:
        match = re.fullmatch(profile.region_from_host, host)
        if match and match.group(1):
            return dataclasses.replace(profile, default_region=match.group(1))
    return profile


def _prefers_path_style(host: str, port: int | None) -> bool:
    if host == "localhost" or port not in (None, 80, 443):
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True
