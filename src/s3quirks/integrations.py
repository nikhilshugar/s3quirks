"""Options for libraries that build their own S3 client: django-storages and s3fs.

The helpers return plain dicts and never import those libraries. For AWS endpoints, and with
S3QUIRKS_DISABLE=1, the dict holds only what the caller passed in. It never holds credentials:
each library finds those itself.
"""

from botocore.config import Config

from s3quirks.detect import is_disabled
from s3quirks.factory import CHECKSUM_SETTINGS, build_config, resolve, warn_if_insecure


def django_options(
    endpoint_url: str | None,
    *,
    provider: str | None = None,
    region_name: str | None = None,
    config: Config | None = None,
) -> dict:
    """`STORAGES[...]["OPTIONS"]` entries for django-storages or django-storages-s3.

    Both packages ignore their `addressing_style`, `signature_version` and `proxies` options
    when `client_config` is set, so pass those in `config` instead.
    """
    if not is_disabled():
        warn_if_insecure(endpoint_url)
    settings = resolve(endpoint_url, provider=provider, region_name=region_name, config=config)
    options = {
        "endpoint_url": endpoint_url,
        "region_name": settings.region or region_name,
        "client_config": build_config(settings, config),
    }
    return {name: value for name, value in options.items() if value is not None}


def s3fs_options(
    endpoint_url: str | None,
    *,
    provider: str | None = None,
    region_name: str | None = None,
) -> dict:
    """Arguments for `s3fs.S3FileSystem(**options)`, or `storage_options` for pandas and Dask."""
    if not is_disabled():
        warn_if_insecure(endpoint_url)
    settings = resolve(endpoint_url, provider=provider, region_name=region_name)
    options: dict = {}
    if endpoint_url is not None:
        options["endpoint_url"] = endpoint_url
    if region := settings.region or region_name:
        options["client_kwargs"] = {"region_name": region}
    if not settings.changes_nothing:
        # Checksum values from env vars or shared config are included too: Dask sends these
        # options to workers, which may not have the same environment.
        options["config_kwargs"] = {
            "signature_version": settings.signature_version,
            "s3": {"addressing_style": settings.addressing_style},
            **{name: getattr(settings, name) for name in CHECKSUM_SETTINGS},
        }
    return options
