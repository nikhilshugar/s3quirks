"""Endpoint URL -> Profile."""

import dataclasses
import functools
import ipaddress
import os
import re
from urllib.parse import urlsplit

from s3quirks.aws import is_aws_host
from s3quirks.profiles import Profile, load_profiles

MAX_HOSTNAME_LENGTH = 253


class InputError(ValueError):
    """Bad input to s3quirks. The message never contains the endpoint URL, so it is safe to
    print."""


@functools.cache
def _bundled_profiles() -> tuple[Profile, ...]:
    return tuple(load_profiles().values())


def provider_ids() -> list[str]:
    """Ids of the bundled provider profiles."""
    return [profile.id for profile in _bundled_profiles()]


def parse_endpoint(endpoint_url: str) -> tuple[str, int | None]:
    """Return (hostname, explicit port) for an endpoint URL.

    The hostname is lowercased and has one trailing dot removed. Raises InputError (a
    ValueError) for a URL without a hostname, a URL with a username or password, a hostname
    over 253 characters, or a bad port. The URL is never echoed back in the message.
    """
    parts = urlsplit(endpoint_url)
    host = parts.hostname or ""  # .hostname drops userinfo and lowercases
    if host.endswith("."):
        host = host[:-1]
    if parts.scheme.lower() not in ("http", "https") or not host:
        raise InputError("endpoint_url must look like https://host")
    if "@" in endpoint_url:
        # Credentials in the URL would end up in botocore's error messages and logs. Any "@"
        # counts, not only one in .netloc: a raw secret with "/" or "?" in it moves the "@"
        # into the path or query.
        raise InputError(
            "endpoint_url must not contain a username or password (no '@'); s3quirks takes "
            "credentials only from the boto3 credential chain"
        )
    if len(host) > MAX_HOSTNAME_LENGTH:
        raise InputError(f"hostname is longer than {MAX_HOSTNAME_LENGTH} characters")
    try:
        port = parts.port
    except ValueError:
        # Not echoed: what looks like a port can be part of a secret ("https://KEY:SECRET").
        raise InputError("bad port in endpoint_url") from None
    return host, port


def detect(endpoint_url: str | None) -> Profile | None:
    """Find the provider profile for an endpoint URL.

    Returns None when `endpoint_url` is None (plain AWS). Unknown non-AWS endpoints get the
    generic fallback profile (id "custom"). When the matched profile has `region_from_host`,
    the region found in the hostname is returned as `host_region`.
    """
    if endpoint_url is None:
        return None
    host, port = parse_endpoint(endpoint_url)
    if is_aws_host(host):  # every domain in botocore's partition data (S2)
        return next(profile for profile in _bundled_profiles() if profile.id == "aws")
    for profile in _bundled_profiles():  # the aws patterns here are the fallback
        if any(re.fullmatch(pattern, host) for pattern in profile.endpoint_patterns):
            return with_host_region(profile, host)
    return custom_profile(host, port)


def is_disabled() -> bool:
    """True when the S3QUIRKS_DISABLE=1 kill switch is set."""
    return os.environ.get("S3QUIRKS_DISABLE") == "1"


def find_profile(endpoint_url: str | None, provider: str | None = None) -> Profile | None:
    """The profile for `endpoint_url`, or the one named by `provider` (for custom domains).

    Returns None when `endpoint_url` is None (plain AWS). Raises InputError (a ValueError) for
    an unknown provider, a provider without an endpoint, or a provider forced onto an AWS
    endpoint.
    """
    if endpoint_url is None:
        if provider not in (None, "aws"):
            raise InputError(f"provider={provider!r} needs an endpoint_url")
        return None
    detected = detect(endpoint_url)
    if provider is None or provider == detected.id:
        return detected
    if detected.id == "aws":
        raise InputError(
            "this is an AWS endpoint; s3quirks never changes AWS settings, so it can't be "
            f"treated as provider={provider!r}"
        )
    return profile_for(endpoint_url, provider)


def profile_for(endpoint_url: str, provider: str) -> Profile:
    """The profile with id `provider`, applied to `endpoint_url` (for custom domains)."""
    host, port = parse_endpoint(endpoint_url)
    if provider == "custom":
        return custom_profile(host, port)
    for profile in _bundled_profiles():
        if profile.id == provider:
            return with_host_region(profile, host)
    known = ", ".join([*provider_ids(), "custom"])
    raise InputError(f"unknown provider {provider!r}; known providers: {known}")


def custom_profile(host: str, port: int | None) -> Profile:
    """The generic fallback for an unknown, non-AWS endpoint."""
    return Profile(
        id="custom",
        name="Custom S3-compatible endpoint",
        last_verified=None,
        default_region="us-east-1",
        addressing_style=fallback_addressing_style(host, port),
        request_checksum_calculation="when_required",
        response_checksum_validation="when_required",
        notes="Unknown non-AWS endpoint: generic fallback settings.",
    )


def fallback_addressing_style(host: str, port: int | None) -> str:
    """Addressing style "path" for IPs, localhost and non-standard ports, else "auto"."""
    if host == "localhost" or port not in (None, 80, 443) or is_ip_address(host):
        return "path"
    return "auto"


def is_ip_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def with_host_region(profile: Profile, host: str) -> Profile:
    """Copy of `profile` with `host_region` set when region_from_host matches `host`."""
    if profile.region_from_host:
        match = re.fullmatch(profile.region_from_host, host)
        if match and match.group(1):
            return dataclasses.replace(profile, host_region=match.group(1))
    return profile
