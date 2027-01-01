# Changelog

All notable changes to this project are listed here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[semantic versioning](https://semver.org/).

## 0.2.0 - 2027-01-01

### Added

- `s3quirks.django_options()`: `OPTIONS` for the S3 backends of django-storages and
  django-storages-s3.
- `s3quirks.s3fs_options()`: arguments for `s3fs.S3FileSystem`, also usable as pandas and Dask
  `storage_options`.
- `s3quirks aws-profile`: prints a profile for `~/.aws/config`, so the AWS CLI and other AWS SDKs
  can use the same settings. It uses only keys that AWS documents, never includes credentials and
  never writes files. Its output doesn't depend on your env vars or `~/.aws/config`.
- `s3quirks detect --sources`: the docs page and `last_verified` date behind every value that
  came from a profile. Profiles list these pages in a new `value_sources` table.
- Provider profiles matched by hostname: Hetzner Object Storage (`hetzner`), Scaleway Object
  Storage (`scaleway`), OVHcloud Object Storage (`ovhcloud`), Akamai (Linode) Object Storage
  (`akamai-linode`) and Storj (`storj`).
- Provider profiles for self-hosted servers, selected with `provider=`: Garage (`garage`) and
  SeaweedFS (`seaweedfs`).
- Profiles can have a `checksum_warning`, for providers whose docs say that `when_required` may not
  be enough: Storj and Akamai. `aws-profile` prints it as a comment.
- Python 3.15 is supported.
- End-to-end tests in CI, from the built wheel against real SeaweedFS and Garage servers: boto3,
  django-storages, django-storages-s3, pandas with s3fs, aiobotocore, the AWS CLI and
  `s3quirks probe`. The unit tests also run on macOS, and with the oldest supported and the newest
  boto3.

### Changed

- All existing profiles were checked again against the official docs on 2026-12-25:
  - DigitalOcean Spaces: `request_checksum_calculation` and `response_checksum_validation` are
    now `when_supported`, because its release notes say it accepts the default checksums of
    current AWS SDKs. boto3's integrity checksums therefore stay on for Spaces.
  - DigitalOcean Spaces: `<bucket>.<region>.digitaloceanspaces.com` is detected, and region names
    must look like `nyc3`, so CDN and static website hostnames don't match.
  - Backblaze B2: `<bucket>.s3.<region>.backblazeb2.com` is detected, and `presigned_post` is
    listed as unsupported.
  - Cloudflare R2, Backblaze B2, MinIO and Ceph RGW: updated notes and sources. The MinIO notes
    say that the community repository is archived and that the docs describe MinIO AIStor.
  - Amazon S3 and Hugging Face Storage Buckets: no changes.
- s3quirks now requires s3transfer 0.11.2 or later, which boto3 already installs (see Fixed).
- The checksum hint and the docs no longer say that "many" providers reject boto3's default
  checksums. Some providers and older self-hosted versions do, several have since fixed it, and
  `s3quirks probe` shows whether a provider still needs `when_required`.

### Fixed

- `upload_file()` and `upload_fileobj()` no longer send checksum headers with `when_required` when
  an old s3transfer is installed. boto3 1.36 allows s3transfer 0.11.0 and 0.11.1, which ignore the
  setting.
- AWS endpoints in the European Sovereign Cloud and in one isolated partition, and some dualstack
  hostnames, are left unchanged with every supported botocore version. Older versions, such as
  1.36.0, don't know these domains, so s3quirks treated them as another provider.
- `config_for()` accepts an aiobotocore `AioConfig` as `config=` and keeps its async options
  (such as `connector_args`). Before, it raised `TypeError`. `config_for()` is now tested with
  aiobotocore's `create_client`.
- The checksum hint also covers `MissingContentLength`, which Akamai's docs list as an error caused
  by the default checksums.
- `s3quirks probe` no longer says that virtual-host addressing works on servers that ignore the
  hostname, such as Garage without `root_domain`. It now writes an object path-style and passes the
  check only if the same bytes come back with the bucket in the hostname. The check is skipped for
  bucket names that botocore never puts in the hostname, such as `my.bucket` over https.
- `s3quirks probe --multipart` no longer fails on servers that need the checksum algorithm when an
  upload starts, such as Garage. boto3's own uploads always worked there.
- `s3quirks probe` finishes its cleanup when deleting a test object or aborting the multipart upload
  fails with an unexpected error, and reports what it left behind. Before, such an error stopped
  the probe.

### Security

- Usage errors of the `s3quirks` command name the problem without repeating what was typed. Before,
  a mistake such as `--secret-key VALUE` or `https://KEY:SECRET@host` in the wrong place printed
  the secret in the error, where it could end up in logs.
- No provider profile value that `aws-profile` prints can contain a line break, which could add a
  setting to `~/.aws/config`: `name` must be one line of printable ASCII text, `id` can't end with
  a line break, and `default_region` follows the same rule as `--region`.

## 0.1.0 - 2026-12-11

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
