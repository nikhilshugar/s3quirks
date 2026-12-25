# Changelog

All notable changes to this project are listed here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[semantic versioning](https://semver.org/).

## 0.2.0 - unreleased

### Added

- `s3quirks.django_options()`: `OPTIONS` for the S3 backends of django-storages and
  django-storages-s3.
- `s3quirks.s3fs_options()`: arguments for `s3fs.S3FileSystem`, also usable as pandas and Dask
  `storage_options`.
- `s3quirks.config_for()` is now tested with aiobotocore's `create_client`.

### Fixed

- `config_for()` accepts an aiobotocore `AioConfig` as `config=` and keeps its async options
  (such as `connector_args`). Before, it raised `TypeError`.

## 0.1.0 - unreleased

First release.

### Added

- `s3quirks.client()` and `s3quirks.config_for()`: boto3 S3 settings for S3-compatible
  endpoints (addressing style, region, checksum behaviour, SigV4), with clear precedence:
  explicit arguments, then env vars and `~/.aws/config`, then the provider profile, then a
  generic fallback. A region in the endpoint hostname beats env vars and shared config.
- Provider profiles for Amazon S3 (baseline, never changed), Cloudflare R2, Backblaze B2,
  DigitalOcean Spaces, MinIO, Ceph RGW and Hugging Face Storage Buckets, each value linked to
  the provider's official docs.
- `s3quirks.detect()`: endpoint URL to provider profile, with strict hostname parsing.
- `s3quirks.explain()` and `s3quirks.install()`: plain-English hints on errors, added as
  exception notes, for rejected checksum headers, region mismatches, failed virtual-host
  addressing, unsupported features and keys meant for another provider.
- `s3quirks` command: `detect`, `profiles`, `explain` and `probe`, all with `--json`.
- `s3quirks probe`: live checks against a provider (auth, addressing, default checksums,
  checksum validation, conditional writes, presigned URLs, optional multipart upload) that
  stay inside a random prefix and clean up after themselves.
- `S3QUIRKS_DISABLE=1` kill switch.
- A warning for plain `http://` endpoints on public hosts.

### Security

- AWS endpoints are recognised in every partition in botocore's data, including the AWS
  European Sovereign Cloud (`amazonaws.eu`) and the isolated partitions, so s3quirks changes
  nothing for them.
- Endpoint URLs with a username or password are rejected without echoing the URL, and the CLI
  never prints error messages from botocore, which can contain the URL.
- The probe's presigned GET only fetches `http` and `https` URLs and doesn't follow redirects.
