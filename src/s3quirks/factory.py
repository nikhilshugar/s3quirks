"""config_for() and client(): boto3 settings for S3-compatible endpoints."""

import ipaddress
import warnings
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import boto3
import botocore.session
from botocore.config import Config
from botocore.configprovider import ConfigChainFactory

from s3quirks.detect import fallback_addressing_style, find_profile, is_disabled, parse_endpoint
from s3quirks.explain import install
from s3quirks.profiles import Profile

FALLBACK_REGION = "us-east-1"
FALLBACK_CHECKSUM = "when_required"
CHECKSUM_SETTINGS = ("request_checksum_calculation", "response_checksum_validation")
# botocore still presigns with SigV2 for some custom endpoints (e.g. region us-east-1), and
# most S3-compatible providers only accept SigV4.
SIGNATURE_VERSION = "s3v4"

# Where a setting came from.
FROM_ARGUMENT = "region_name argument"
FROM_CONFIG = "config argument"
FROM_HOSTNAME = "endpoint hostname"
FROM_ENVIRONMENT = "environment or shared config"
FROM_PROFILE = "provider profile"
FROM_FALLBACK = "generic fallback"
FROM_S3QUIRKS = "s3quirks default for non-AWS endpoints"

# Setting -> (environment variables, shared config key). Read through the botocore session.
_USER_SETTINGS = {
    "region": (["AWS_REGION", "AWS_DEFAULT_REGION"], "region"),
    "request_checksum_calculation": (
        ["AWS_REQUEST_CHECKSUM_CALCULATION"],
        "request_checksum_calculation",
    ),
    "response_checksum_validation": (
        ["AWS_RESPONSE_CHECKSUM_VALIDATION"],
        "response_checksum_validation",
    ),
}


@dataclass(frozen=True)
class Settings:
    """The boto3 settings chosen for an endpoint, and where each one came from.

    `sources` maps each setting name to one of the FROM_* labels. It is empty when s3quirks
    changes nothing (no endpoint, an AWS endpoint, or S3QUIRKS_DISABLE=1).
    """

    profile: Profile | None = None
    region: str | None = None
    addressing_style: str | None = None
    request_checksum_calculation: str | None = None
    response_checksum_validation: str | None = None
    signature_version: object = None  # a string, or botocore.UNSIGNED from the user's config
    sources: dict[str, str] = field(default_factory=dict)

    @property
    def changes_nothing(self) -> bool:
        return not self.sources


def resolve(
    endpoint_url: str | None,
    *,
    provider: str | None = None,
    region_name: str | None = None,
    config: Config | None = None,
    session=None,
    use_environment: bool = True,
) -> Settings:
    """Decide every setting for `endpoint_url` by the precedence rules in SPEC.md.

    With `use_environment=False`, env vars and shared config are not read at all, so the result
    is the same on every machine.
    """
    if is_disabled():
        return Settings()
    profile = find_profile(endpoint_url, provider)
    if profile is None or profile.id == "aws":
        return Settings(profile=profile)

    host, port = parse_endpoint(endpoint_url)
    user_settings = {}
    if use_environment:
        botocore_session = _botocore_session(session)
        user_settings = {name: _user_setting(botocore_session, name) for name in _USER_SETTINGS}
    from_profile = FROM_FALLBACK if profile.id == "custom" else FROM_PROFILE
    user_s3 = (config.s3 or {}) if config is not None else {}
    sources: dict[str, str] = {}
    values = {
        # Region: a region in the hostname beats env vars and shared config, which are usually
        # set for AWS.
        "region": _first(
            sources,
            "region",
            (region_name, FROM_ARGUMENT),
            (getattr(config, "region_name", None), FROM_CONFIG),
            (profile.host_region, FROM_HOSTNAME),
            (user_settings.get("region"), FROM_ENVIRONMENT),
            (profile.default_region, from_profile),
            (FALLBACK_REGION, FROM_FALLBACK),
        ),
        "addressing_style": _first(
            sources,
            "addressing_style",
            (user_s3.get("addressing_style"), FROM_CONFIG),
            (profile.addressing_style, from_profile),
            (fallback_addressing_style(host, port), FROM_FALLBACK),
        ),
        "signature_version": _first(
            sources,
            "signature_version",
            (getattr(config, "signature_version", None), FROM_CONFIG),
            (SIGNATURE_VERSION, FROM_S3QUIRKS),
        ),
    }
    for name in CHECKSUM_SETTINGS:
        values[name] = _first(
            sources,
            name,
            (getattr(config, name, None), FROM_CONFIG),
            (user_settings.get(name), FROM_ENVIRONMENT),
            (getattr(profile, name), from_profile),
            (FALLBACK_CHECKSUM, FROM_FALLBACK),
        )
    return Settings(profile=profile, sources=sources, **values)


def config_for(
    endpoint_url: str | None,
    *,
    provider: str | None = None,
    config: Config | None = None,
    session=None,
) -> Config:
    """A botocore Config for `endpoint_url`, with the user's `config` values on top."""
    if is_disabled():
        return config if config is not None else Config()
    warn_if_insecure(endpoint_url)
    settings = resolve(endpoint_url, provider=provider, config=config, session=session)
    built = build_config(settings, config)
    return built if built is not None else Config()


def client(
    endpoint_url: str | None = None,
    *,
    provider: str | None = None,
    region_name: str | None = None,
    config: Config | None = None,
    session=None,
    explain_errors: bool = True,
    **kwargs,
):
    """`boto3.client("s3", ...)` configured for `endpoint_url`. Extra kwargs pass through.

    With `explain_errors`, errors from the client get s3quirks hints as notes (see install()).
    """
    boto3_session = _boto3_session(session)
    if is_disabled():
        return boto3_session.client(
            "s3", endpoint_url=endpoint_url, region_name=region_name, config=config, **kwargs
        )
    warn_if_insecure(endpoint_url)
    settings = resolve(
        endpoint_url,
        provider=provider,
        region_name=region_name,
        config=config,
        session=boto3_session,
    )
    s3 = boto3_session.client(
        "s3",
        endpoint_url=endpoint_url,
        region_name=region_name,
        config=build_config(settings, config),
        **kwargs,
    )
    if explain_errors:
        install(s3, provider=provider)
    return s3


def build_config(settings: Settings, config: Config | None) -> Config | None:
    """Turn `settings` into a Config and merge the user's `config` on top (user values win).

    Returns `config` untouched when s3quirks changes nothing. Checksum values that came from
    env vars or shared config are left out, so botocore keeps reading them itself.
    """
    if settings.changes_nothing:
        return config
    s3 = {"addressing_style": settings.addressing_style}
    options = {"region_name": settings.region, "s3": s3}
    if settings.sources["signature_version"] != FROM_CONFIG:
        options["signature_version"] = settings.signature_version
    for name in CHECKSUM_SETTINGS:
        if settings.sources[name] != FROM_ENVIRONMENT:
            options[name] = getattr(settings, name)
    ours = Config(**options)
    if config is None:
        return ours
    # Config.merge replaces the whole s3 dict, so merge its keys by hand.
    merged_s3 = {**s3, **(config.s3 or {})}
    # Start from the user's config to keep its class: an aiobotocore AioConfig has options that
    # a plain Config doesn't accept.
    return config.merge(ours).merge(config).merge(Config(s3=merged_s3))


def warn_if_insecure(endpoint_url: str | None) -> None:
    """Warn when a plain http:// endpoint is not localhost, a loopback or a private address."""
    if endpoint_url is None or urlsplit(endpoint_url).scheme.lower() != "http":
        return
    host, _ = parse_endpoint(endpoint_url)
    if host == "localhost" or _is_private_ip(host):
        return
    # Only the hostname goes in the message: the URL could carry credentials as userinfo.
    warnings.warn(
        f"s3quirks: {host} is reached over plain http://, so requests and data are not "
        "encrypted. Use https:// unless the server is on your own network.",
        UserWarning,
        stacklevel=3,
    )


def _first(sources: dict[str, str], name: str, *candidates: tuple[object, str]):
    """The first candidate value that is set. Records where it came from in `sources`."""
    for value, source in candidates:
        if value is not None:
            sources[name] = source
            return value
    raise AssertionError(f"no value for {name}")  # the last candidate is always a fallback


def _user_setting(botocore_session, name: str) -> str | None:
    """A value the user set in the session, env vars or shared config. None if unset."""
    env_vars, config_key = _USER_SETTINGS[name]
    chain = ConfigChainFactory(session=botocore_session).create_config_chain(
        instance_name=name, env_var_names=env_vars, config_property_names=config_key
    )
    return chain.provide()


def _boto3_session(session) -> boto3.session.Session:
    if session is None:
        return boto3.DEFAULT_SESSION or boto3.session.Session()
    if isinstance(session, botocore.session.Session):
        return boto3.session.Session(botocore_session=session)
    return session


def _botocore_session(session) -> botocore.session.Session:
    if isinstance(session, botocore.session.Session):
        return session
    return _boto3_session(session)._session  # boto3 keeps its botocore session here


def _is_private_ip(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_private or address.is_loopback
