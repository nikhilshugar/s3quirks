# s3quirks

[![PyPI version](https://img.shields.io/pypi/v/s3quirks)](https://pypi.org/project/s3quirks/)
[![CI](https://github.com/nikhilshugar/s3quirks/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/nikhilshugar/s3quirks/actions/workflows/ci.yml)
[![Python versions](https://img.shields.io/pypi/pyversions/s3quirks)](https://pypi.org/project/s3quirks/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

Configure boto3 correctly for S3-compatible providers (Cloudflare R2, Backblaze B2, MinIO,
Ceph RGW, ...) and get a plain-English cause and fix for their cryptic errors.

**Requirements:** Python 3.11+ and boto3 1.36+.

Each S3-compatible provider needs slightly different boto3 settings: addressing style, region,
checksum behaviour. Since boto3/botocore 1.36, the SDK sends new integrity checksum headers by
default, and many non-AWS providers reject them, often with a misleading
`SignatureDoesNotMatch`. Every project works this out alone and keeps its own provider table.
s3quirks packages that knowledge once, as data, with a link to the provider's official docs
for every setting, and adds a hint to the errors you get when something is still wrong.

## Quickstart

```
pip install s3quirks
```

```python
import s3quirks

s3 = s3quirks.client(endpoint_url="https://<ACCOUNT_ID>.r2.cloudflarestorage.com")
s3.put_object(Bucket="my-bucket", Key="hello.txt", Body=b"hi")
```

Credentials come from the usual boto3 sources (env vars, `~/.aws/credentials`, ...) or can be
passed as keyword arguments like `aws_access_key_id=...`, exactly as with boto3.

`s3quirks.client()` returns a normal `boto3.client("s3", ...)`; any other keyword argument is
passed through. If you build your own clients, ask for the `Config` instead:

```python
import boto3
import s3quirks

endpoint = "https://s3.us-west-004.backblazeb2.com"
cfg = s3quirks.config_for(endpoint)
s3 = boto3.client("s3", endpoint_url=endpoint, config=cfg)
s3quirks.install(s3)  # optional: adds hints to errors
```

For a provider behind your own domain (such as MinIO at `https://storage.mycompany.com`), name
it: `s3quirks.client(endpoint_url=..., provider="minio")`.

## Use with Django

`django_options()` returns the `OPTIONS` that
[django-storages](https://pypi.org/project/django-storages/) needs:

```python
import s3quirks

STORAGES = {
    "default": {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "bucket_name": "my-bucket",
            **s3quirks.django_options("https://s3.us-west-004.backblazeb2.com"),
        },
    },
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
```

For [django-storages-s3](https://pypi.org/project/django-storages-s3/), use
`"BACKEND": "storages.s3.S3Storage"`. Both packages ignore their own `addressing_style`,
`signature_version` and `proxies` options when they get a `client_config`, which is what
s3quirks returns. To set those, pass `config=Config(...)` to `django_options()`.

## Use with pandas, Dask and s3fs

`s3fs_options()` returns plain settings for [s3fs](https://s3fs.readthedocs.io/), which pandas
and Dask use for `s3://` paths:

```python
import pandas as pd
import s3fs
import s3quirks

options = s3quirks.s3fs_options("https://s3.us-west-004.backblazeb2.com")
df = pd.read_csv("s3://my-bucket/data.csv", storage_options=options)
fs = s3fs.S3FileSystem(**options)  # or use s3fs directly
```

Dask takes the same `storage_options=options`.

## Use with aiobotocore

`config_for()` works with [aiobotocore](https://aiobotocore.aio-libs.org) as it is:

```python
import asyncio

import s3quirks
from aiobotocore.session import get_session

endpoint = "https://s3.us-west-004.backblazeb2.com"


async def main():
    config = s3quirks.config_for(endpoint)
    async with get_session().create_client("s3", endpoint_url=endpoint, config=config) as s3:
        await s3.put_object(Bucket="my-bucket", Key="hello.txt", Body=b"hi")


asyncio.run(main())
```

You can pass your own `AioConfig` as `config=`. `s3quirks.install()` is only for boto3 clients.

None of these return credentials: each library finds them in its usual places. For AWS
endpoints, and with `S3QUIRKS_DISABLE=1`, they return only what you passed in.

## Status

This is an early 0.1 release. For providers whose docs don't say how they handle checksums,
s3quirks uses the safe fallback (`when_required`, see [Checksums](#checksums-what-s3quirks-turns-off-and-how-to-turn-it-back-on)),
and `s3quirks probe` can check what a provider actually does. Contributions are welcome: see
[CONTRIBUTING.md](CONTRIBUTING.md).

## Before and after

A plain boto3 client against a provider that rejects the default checksum headers:

```
Traceback (most recent call last):
  File "app.py", line 6, in <module>
    s3.put_object(Bucket="my-bucket", Key="hello.txt", Body=b"hi")
  ...
botocore.exceptions.ClientError: An error occurred (SignatureDoesNotMatch) when calling the PutObject operation: The request signature we calculated does not match the signature you provided. Check your key and signing method.
```

The same client after `s3quirks.install(s3)`:

```
botocore.exceptions.ClientError: An error occurred (SignatureDoesNotMatch) when calling the PutObject operation: The request signature we calculated does not match the signature you provided. Check your key and signing method.
s3quirks: This provider likely rejects the checksum headers boto3 >= 1.36 sends by default.
s3quirks: Fix: create the client with s3quirks.client(...), or pass
s3quirks: Config(request_checksum_calculation="when_required", response_checksum_validation="when_required").
```

With `s3quirks.client(...)` the error doesn't happen in the first place. The exception type
never changes and no exception is swallowed: s3quirks only adds notes (`exc.add_note()`).
Hints also cover region mismatches, failed virtual-host addressing, features the provider
doesn't support, and AWS rejecting keys that belong to another provider.

## Providers

Generated from [`providers.toml`](src/s3quirks/data/providers.toml) by
`scripts/gen_provider_table.py`. "(fallback)" means the provider's docs don't say, so the
generic fallback applies (see below).

<!-- providers:start -->
| Provider | `provider=` | Detected from hostname | Addressing | Checksums | Region | Not supported | Sources | Last verified |
|---|---|---|---|---|---|---|---|---|
| Amazon S3 | `aws` | yes | boto3 default | boto3 default | boto3 default | - | [1](https://docs.aws.amazon.com/sdkref/latest/guide/feature-dataintegrity.html) [2](https://docs.aws.amazon.com/general/latest/gr/s3.html) [3](https://docs.amazonaws.cn/en_us/general/latest/gr/endpoints-Beijing.html) | 2026-12-10 |
| Cloudflare R2 | `cloudflare-r2` | yes | auto or path (fallback) | `when_required` (fallback) | `auto` | `object_lock`, `versioning`, `acl`, `presigned_post` | [1](https://developers.cloudflare.com/r2/api/s3/api/) [2](https://developers.cloudflare.com/r2/examples/aws/boto3/) [3](https://developers.cloudflare.com/r2/reference/data-location/) [4](https://developers.cloudflare.com/r2/api/s3/presigned-urls/) | 2026-12-10 |
| Backblaze B2 | `backblaze-b2` | yes | auto or path (fallback) | `when_required` (fallback) | from hostname | - | [1](https://www.backblaze.com/apidocs/introduction-to-the-s3-compatible-api) [2](https://www.backblaze.com/docs/cloud-storage-call-the-s3-compatible-api) | 2026-12-10 |
| DigitalOcean Spaces | `digitalocean-spaces` | yes | `virtual` | `when_required` (fallback) | from hostname | - | [1](https://docs.digitalocean.com/products/spaces/reference/aws-sdks/) [2](https://docs.digitalocean.com/reference/api/spaces/) | 2026-12-10 |
| MinIO | `minio` | no | `path` | `when_required` (fallback) | `us-east-1` (fallback) | `acl` | [1](https://docs.min.io/aistor/developers/s3-api-compatibility/) [2](https://docs.min.io/aistor/reference/aistor-server/settings/core/) | 2026-12-10 |
| Ceph RADOS Gateway | `ceph-rgw` | no | `path` | `when_required` (fallback) | `us-east-1` (fallback) | - | [1](https://docs.ceph.com/en/latest/radosgw/s3/) [2](https://docs.ceph.com/en/latest/radosgw/config-ref/) | 2026-12-10 |
| Hugging Face Storage Buckets | `huggingface` | yes | `path` | `when_required` | `us-east-1` | `acl`, `versioning`, `lifecycle`, `sse_c`, `multipart_copy` | [1](https://huggingface.co/docs/hub/storage-buckets-s3) | 2026-12-10 |
<!-- providers:end -->

Any other non-AWS endpoint gets the generic fallback. Missing a provider, or found a wrong
value? See [CONTRIBUTING.md](CONTRIBUTING.md).

## Checksums: what s3quirks turns off, and how to turn it back on

For **non-AWS endpoints**, s3quirks sets `request_checksum_calculation="when_required"` and
`response_checksum_validation="when_required"` instead of boto3's default `when_supported`,
unless a provider's profile says otherwise. This turns off the default integrity checksums
that boto3 >= 1.36 adds to uploads and checks on downloads. s3quirks does this because many
S3-compatible providers reject those checksum headers, usually with an error that doesn't
mention checksums at all. Checksums an operation strictly requires are still sent.

To turn them back on for a provider that supports them, either:

- pass your own config, which always wins:
  `s3quirks.client(endpoint_url=..., config=Config(request_checksum_calculation="when_supported", response_checksum_validation="when_supported"))`, or
- set the environment variables `AWS_REQUEST_CHECKSUM_CALCULATION=when_supported` and
  `AWS_RESPONSE_CHECKSUM_VALIDATION=when_supported` (or `request_checksum_calculation` and
  `response_checksum_validation` in `~/.aws/config`). s3quirks never overrides them.

**AWS endpoints are never changed**: no endpoint, and every AWS domain botocore knows
(`*.amazonaws.com`, `*.amazonaws.com.cn`, the European Sovereign Cloud's `*.amazonaws.eu`, the
isolated partitions, dualstack and FIPS hosts) keep boto3's defaults. The list comes from
botocore's own partition data.

Endpoint URLs with a username or password (`https://user:pass@host`) are rejected: s3quirks
never takes credentials from the URL, only from boto3's usual sources or keyword arguments.

## How it decides

1. **Detect the provider** from the endpoint hostname (matched against the whole hostname),
   or take the one you name with `provider=`. Unknown non-AWS endpoints get the generic
   fallback; AWS endpoints get nothing.
2. **Pick each setting**, highest priority first:
   1. what you pass explicitly (`config=`, `region_name=`);
   2. what you already set in env vars or `~/.aws/config` (`AWS_REQUEST_CHECKSUM_CALCULATION`,
      `AWS_RESPONSE_CHECKSUM_VALIDATION`, `AWS_REGION` / `AWS_DEFAULT_REGION`, ...);
   3. the provider's profile;
   4. the generic fallback: checksums `when_required`; addressing `path` for IP addresses,
      `localhost` and non-standard ports, otherwise `auto`; region `us-east-1`.
3. **Region is the exception**: a region in the endpoint hostname (such as `us-west-004` in
   `s3.us-west-004.backblazeb2.com`) beats `AWS_REGION` and the shared config, because those
   are usually set for AWS. The order is: `region_name`, the hostname, `AWS_REGION`,
   `AWS_DEFAULT_REGION`, the shared config, the profile's default, `us-east-1`.
4. **Signatures**: every non-AWS endpoint gets `signature_version="s3v4"` unless your config
   sets one, because botocore can still make SigV2 presigned URLs for custom endpoints and
   most providers only accept SigV4.

`s3quirks detect <endpoint_url>` shows every setting and where it came from. Setting
`S3QUIRKS_DISABLE=1` turns s3quirks off completely: `client()` then behaves like plain
`boto3.client("s3", ...)`.

## Command line

```
s3quirks detect https://s3.us-west-004.backblazeb2.com   # profile and settings for an endpoint
s3quirks profiles                                        # bundled providers
s3quirks explain "An error occurred (SignatureDoesNotMatch) ..." --endpoint URL
s3quirks probe --endpoint URL --bucket NAME [--region R] [--multipart]
```

Every command takes `--json`. `probe` checks a live provider with your normal boto3
credentials (it never takes credentials as options): authentication, addressing styles, the
default checksums, conditional writes, presigned URLs and, with `--multipart`, a multipart
upload. It uses an existing bucket, writes only under a new `s3quirks-probe-<random>/` prefix,
deletes everything it wrote, and prints a suggested `Config(...)` and a profile block for
`providers.toml`.

## Development

```
uv sync
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for adding providers and the integration test.

## License

MIT
