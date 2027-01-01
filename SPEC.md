# s3quirks - build spec

## What it is

A small Python library (plus a CLI) that:

1. Returns a correctly configured boto3 S3 client for any S3-compatible provider (Cloudflare R2, Backblaze B2, MinIO, Ceph RGW, ...).
2. Adds a plain-English cause and fix to the cryptic errors those providers return.

### The problem it solves

Each S3-compatible provider needs slightly different boto3 settings (addressing style, region, checksum behaviour). Since boto3/botocore 1.36, the SDK sends new checksum headers by default. Some non-AWS providers and older self-hosted versions reject them, often with a misleading `SignatureDoesNotMatch`; several have since fixed it, and `s3quirks probe` shows whether a provider still needs `when_required`. Every project currently works this out alone: Litestream, Strapi and Hugging Face's docs each keep their own provider table. s3quirks packages that knowledge once, as data, with a source link for every setting.

### Non-goals (v0.1)

- Not a conformance test suite (ceph/s3-tests and msst-s3 already exist).
- Not a new S3 client. It only configures boto3.
- S3 only. No other AWS services.
- No async (aiobotocore) support (planned for v0.2, see F9) and no Go port yet (see "Later" at the bottom).

### Goals (v0.2)

- Work where people actually configure S3 in Python: Django, pandas/Dask/fsspec, async code.
- Reach beyond Python: export settings for the AWS CLI and other SDKs through `~/.aws/config`.
- Keep provider data verified and current, and show the source for every value.
- Make output dependable for scripts and other tools: stable ids, versioned JSON, typed API (F13, planned for v0.3).
- Test end to end against real S3-compatible servers, not only mocks.

### Non-goals (v0.2)

- No new runtime dependencies (`boto3`, plus a minimum version for the `s3transfer` it already installs). Integrations return plain dicts or import optional packages lazily.
- No breaking changes to the 0.1 API.
- Never write to `~/.aws` or any user file. Commands print; the user decides what to save.
- No secrets in CI.

## Target user experience

```python
import s3quirks

s3 = s3quirks.client(endpoint_url="https://<provider-endpoint>")
s3.put_object(Bucket="my-bucket", Key="hello.txt", Body=b"hi")
```

For people who build their own clients:

```python
import boto3
import s3quirks

cfg = s3quirks.config_for("https://<provider-endpoint>")
s3 = boto3.client("s3", endpoint_url="https://<provider-endpoint>", config=cfg)
s3quirks.install(s3)  # optional: turns on error explanations
```

When something fails, the normal traceback gets an extra note:

```
botocore.exceptions.ClientError: An error occurred (SignatureDoesNotMatch) when calling the PutObject operation: ...
s3quirks: This provider may reject the checksum headers boto3 >= 1.36 sends by default. Some providers and older self-hosted versions do; several have since fixed it.
s3quirks: Fix: create the client with s3quirks.client(...), or pass
s3quirks: Config(request_checksum_calculation="when_required", response_checksum_validation="when_required").
s3quirks: Check: s3quirks probe shows whether this provider still needs when_required.
```

## Tech choices

- Python 3.11+ (needs `tomllib` and `BaseException.add_note`). CI matrix: 3.11, 3.12, 3.13, 3.14, 3.15.
- Runtime dependencies: `boto3`, and `s3transfer>=0.11.2`, which boto3 already installs. Nothing else. The minimum is there because boto3 1.36 allows older `s3transfer` versions, whose `upload_file()` and `upload_fileobj()` ignore `request_checksum_calculation="when_required"`.
- Dev tools: uv, pytest, ruff, botocore `Stubber` for unit tests.
- Build backend: hatchling, `src/` layout.
- CLI: `argparse` (no click or typer).
- License: MIT.
- Must work on Windows, macOS and Linux (use `pathlib`, no bash-only dev scripts).

## Repo layout

```
s3quirks/
  pyproject.toml
  README.md
  LICENSE
  CHANGELOG.md
  CONTRIBUTING.md
  SECURITY.md
  SPEC.md
  src/s3quirks/
    __init__.py        # public API: client, config_for, detect, install, explain, Profile
    aws.py             # AWS domains from botocore's partition data (S2)
    profiles.py        # load + validate providers.toml
    detect.py          # endpoint URL -> Profile
    factory.py         # config_for(), client()
    aws_profile.py     # the ~/.aws/config block (F10)
    integrations.py    # django_options(), s3fs_options() (F9)
    explain.py         # error rules + install()
    probe.py           # live checks (F7)
    cli.py             # `s3quirks` command
    data/providers.toml
  scripts/
    gen_provider_table.py
  tests/
  .github/
    dependabot.yml
    workflows/
      ci.yml
      release.yml
```

## Provider profiles (`src/s3quirks/data/providers.toml`)

Schema (values below are placeholders, not facts):

```toml
[[provider]]
id = "example"
name = "Example Storage"
endpoint_patterns = ['^s3(\.[a-z0-9-]+)?\.example\.com$']  # regex, matched against the hostname
region_from_host = '^s3\.([a-z0-9-]+)\.example\.com$'      # optional, capture group 1 = region
default_region = "us-east-1"                                 # optional
addressing_style = "path"                                    # "virtual" | "path" | "auto"
request_checksum_calculation = "when_required"               # "when_required" | "when_supported"
response_checksum_validation = "when_required"               # "when_required" | "when_supported"
checksum_warning = "..."                                     # optional, one line: the docs say when_required may not be enough
unsupported = ["object_lock"]                                # feature ids, see list below
notes = ""
sources = ["https://docs.example.com/s3-compatibility"]      # official docs only
last_verified = 2026-12-10

[provider.value_sources]                                     # which of `sources` back each value
endpoint_patterns = ["https://docs.example.com/s3-compatibility"]
```

Feature ids allowed in `unsupported`: `object_lock`, `versioning`, `conditional_writes`, `checksum_headers`, `presigned_post`, `acl`, `lifecycle`, `cors`, `sse_c`, `multipart_copy`.

### v0.1 providers

`aws`, `cloudflare-r2`, `backblaze-b2`, `digitalocean-spaces`, `minio`, `ceph-rgw`, `huggingface`.

### v0.2 providers

Matched by hostname: `hetzner`, `scaleway`, `ovhcloud`, `akamai-linode`, `storj`. Self-hosted, selected with `provider=` only: `garage`, `seaweedfs`.

### Rules for filling in profiles

- Every value must come from the provider's official public docs. Put each URL in `sources`, and list the ones that back each value in `value_sources`.
- If the docs don't say, leave the field out. The generic fallback (below) then applies.
- Never guess. Unclear points go in `notes` as `TODO: unverified - ...`.
- `aws` is the baseline: it changes nothing from boto3's defaults.

### Starting sources

- AWS SDK data integrity settings: https://docs.aws.amazon.com/sdkref/latest/guide/feature-dataintegrity.html
- boto3 checksum breaking change: https://github.com/boto/boto3/issues/4392
- Hugging Face S3 compatibility (documents path style, `when_required`, `us-east-1`): https://huggingface.co/docs/hub/storage-buckets-s3
- Cloudflare R2 S3 API compatibility: https://developers.cloudflare.com/r2/api/s3/api/
- Litestream's provider auto-detection (endpoint patterns for MinIO and R2): https://litestream.io/guides/s3-compatible/
- Strapi's provider table (path style per provider): https://docs.strapi.io/cms/configurations/media-library-providers/amazon-s3

Find the official S3 compatibility page for every other provider.

## Behaviour

### AWS endpoints

If `endpoint_url` is `None`, or the host is an AWS domain or a subdomain of one (including dualstack and FIPS hosts), change nothing. The AWS domains are every partition's `dnsSuffix` and `dualStackDnsSuffix` in botocore's own partition data (`botocore/data/partitions.json`): `amazonaws.com`, `amazonaws.com.cn`, `amazonaws.eu` (AWS European Sovereign Cloud), the isolated partitions (`c2s.ic.gov`, `sc2s.sgov.gov`, `cloud.adc-e.uk`, `csp.hci.ic.gov`), `api.aws` and so on. The domains known today are also listed in `aws.py`, because older botocore versions don't know all of them (1.36.0 has no European Sovereign Cloud); that list and the `aws` profile's patterns also apply if the data can't be read. Never weaken AWS's integrity defaults. See Security rule S2.

### Generic fallback (unknown, non-AWS endpoint)

- Checksums: `when_required` for both settings.
- Addressing: `path` if the host is an IP address or `localhost`, or the URL has an explicit port other than 80/443. Otherwise `auto`.
- Region: the user's value if given, else `us-east-1`.

### Signature version (every non-AWS endpoint)

For every non-AWS endpoint, known provider or not, set `signature_version="s3v4"` unless the user's `config` sets a `signature_version` (including `botocore.UNSIGNED`). botocore otherwise still makes SigV2 presigned URLs for some custom endpoints (for example with region `us-east-1`), and most S3-compatible providers accept only SigV4. AWS endpoints are left alone (S2). The probe's suggested `Config(...)` snippet includes it too.

### Precedence (highest first)

1. Values the user passes explicitly (`config=`, `region_name=`). Use `Config.merge()` so user values win.
2. Settings the user already made in env vars or `~/.aws/config`: `AWS_REQUEST_CHECKSUM_CALCULATION`, `AWS_RESPONSE_CHECKSUM_VALIDATION`, `AWS_REGION` / `AWS_DEFAULT_REGION` and their shared-config equivalents. Read them through the botocore session and don't override them.
3. The matched provider profile.
4. The generic fallback.

**Region is the exception.** A region read from the endpoint hostname (`region_from_host`) beats env vars and shared config, because those are usually set for AWS. Order for region only:

1. The `region_name` argument (or `region_name` in the user's `config`).
2. The region from the hostname.
3. `AWS_REGION`, then `AWS_DEFAULT_REGION`, then the shared config `region`.
4. The profile's `default_region`.
5. `us-east-1`.

`detect()` returns the hostname region in `Profile.host_region`, separate from `default_region`, so the two can have different precedence. The factory records where every setting came from (argument, config, hostname, environment or shared config, profile, fallback).

`provider="minio"` forces a profile, for providers behind custom domains (e.g. MinIO at `https://storage.mycompany.com`).

## Security

Each rule names the feature(s) that enforce it. A feature is not done until the tests for its rules exist and pass.

**S1 - Hostname parsing (F3).** Parse `endpoint_url` with `urllib.parse` and use `.hostname`, never string slicing. Lowercase it and strip one trailing dot. Reject hostnames over 253 characters. Match every pattern against the whole hostname (`re.fullmatch`), never a substring. Reject URLs with userinfo (see S3). Tests: userinfo tricks (`https://s3.amazonaws.com@evil.com` is rejected, never treated as AWS), look-alikes (`s3.amazonaws.com.evil.com`, `evilamazonaws.com`), uppercase hosts, trailing dots, and a 254-character hostname.

**S2 - Never change AWS (F2, F3, F4).** Never change anything for AWS endpoints in any partition, including `amazonaws.com.cn`, the European Sovereign Cloud, the isolated partitions, dualstack and FIPS hosts. One list of AWS domains, built from botocore's partition data plus the known domains (see "AWS endpoints"), is used both for detection and for validation. F2: profile validation rejects any non-`aws` profile whose pattern matches a known AWS hostname (the documented samples plus the regional, dualstack, FIPS and virtual-host S3 hostnames of every region of every partition), and an `aws` profile that sets any override. F3/F4: tests that standard, dualstack, FIPS and China S3 hosts, and the regional and dualstack S3 hostname of every region of every partition in botocore's data, detect as `aws` and get no changes.

**S3 - No secrets in output (F5, F6, F7).** Error notes, CLI output and probe output never contain access keys, secret keys, session tokens, signatures or full presigned URLs. Never log request headers. Endpoint URLs that contain a username or password (any `@`) are rejected everywhere an endpoint is accepted (`client`, `config_for`, `detect`, `explain`, `probe` and the CLI), with an error that doesn't echo the URL or any part of it; the kill switch (S7) is the only exception, because then s3quirks does nothing at all. The CLI prints only its own error messages; for any other exception (botocore's `Invalid endpoint: <URL>`, for example) it prints a short description without the message. Usage errors, including argparse's own, name the problem and never repeat what the user typed. Tests: use fake credentials defined in the test and assert that none of them, and no `X-Amz-Signature` / `X-Amz-Credential` / `X-Amz-Security-Token` value, appears in any note or output; userinfo URLs are rejected by every entry point without echo; a botocore error message never reaches CLI output.

**S4 - Probe stays inside its prefix (F7).** The probe only touches keys under its own random `s3quirks-probe-<random>/` prefix: it never lists or deletes outside it, and never creates or deletes buckets. Any unfinished multipart upload is aborted in a `finally` block. Presigned URLs expire within 60 seconds and are never printed. The presigned GET fetches only `http` and `https` URLs and never follows redirects (a 3xx fails the check). Tests: every list, delete and abort call targets the prefix; no `CreateBucket` / `DeleteBucket` calls are made; presigned `ExpiresIn` is at most 60; the abort runs when a check fails mid-upload; a redirect is not followed; other URL schemes are refused.

**S5 - Credentials only from the boto3 chain (F6, F7).** Never accept credentials as CLI flags. Use only the normal boto3 credential chain. Test: no CLI option name contains `key`, `secret`, `token`, `password` or `credential`.

**S6 - TLS (F4, F7).** s3quirks never turns off TLS verification (never sets `verify=False`). Warn (`warnings.warn`) when the endpoint is `http://` and the host isn't `localhost`, a loopback address or a private IP. Tests: warning for a public `http://` host; no warning for `https://`, `http://localhost:9000`, `http://127.0.0.1` or `http://10.0.0.5`; the built client never has verification disabled by s3quirks.

**S7 - Kill switch (F4, F5).** If the env var `S3QUIRKS_DISABLE=1` is set, s3quirks changes nothing: `config_for()` returns the user's `config` unchanged (or an empty `Config()`), `client()` behaves like plain `boto3.client("s3", ...)`, and `install()` adds no hooks. Tests for each.

**S8 - GitHub Actions (F8; also harden the existing `ci.yml` then).** Pin every action to a full commit SHA (with the version in a comment), and every container image by digest. Set `permissions: contents: read` at workflow level by default. Give `id-token: write` only to the release job. Publish with PyPI trusted publishing from a protected `pypi` environment that needs the maintainer's manual approval. Use `pull_request`, never `pull_request_target`. No secrets in CI. Add `.github/dependabot.yml` for `github-actions` and `uv` (which keeps `uv.lock` up to date). Test: a check that parses the workflow files and fails on an unpinned `uses:` or container image, a missing top-level `permissions`, `pull_request_target`, `secrets.` references, or `id-token: write` outside the release job.

**S9 - Say what changes (F8).** The README states plainly that s3quirks turns off the default integrity checksums (`when_required` instead of `when_supported`) for non-AWS endpoints unless the provider's docs confirm they work, why (some providers and older self-hosted versions reject them, though several have since fixed it), that `s3quirks probe` shows whether a provider still needs `when_required`, and how to turn them back on (pass a `Config` with `when_supported`, or set `AWS_REQUEST_CHECKSUM_CALCULATION` / `AWS_RESPONSE_CHECKSUM_VALIDATION`). Test: the README contains this section.

**S10 - Reporting vulnerabilities (F8).** `SECURITY.md` explains how to report a vulnerability privately (GitHub private vulnerability reporting), not through public issues.

**S11 - Generated config never contains credentials (F9, F10).** `django_options()`, `s3fs_options()` and `aws-profile` output never include access keys, secret keys or session tokens, even when `AWS_*` variables or `~/.aws/credentials` are set. Test this with fake credentials in the environment.

## Features - build in order, one at a time

### F1 - Scaffold

`pyproject.toml` (hatchling, `src/` layout, `s3quirks` console script), MIT `LICENSE`, ruff config, empty package, one smoke test, `ci.yml` (ruff + pytest on Python 3.11-3.14, ubuntu + windows), README stub.

**Done when:** `uv run pytest` and `uv run ruff check .` pass, `uv run s3quirks --version` prints the version.

### F2 - Profiles

`profiles.py`: a frozen `Profile` dataclass, a TOML loader, validation (allowed enum values, allowed feature ids, regexes compile, `sources` not empty for non-AWS entries, `last_verified` present, and the S2 checks: no non-`aws` pattern matches a known AWS hostname, and the `aws` profile sets no overrides). Fill `providers.toml` with the v0.1 providers, following the rules above.

**Done when:** all profiles load and validate, tests cover a bad profile for every validation rule (including S2), and every non-AWS value is traceable to a URL in `sources`.

### F3 - Detection

`detect(endpoint_url) -> Profile | None` matches the hostname against `endpoint_patterns`. Extract the region with `region_from_host` when present and return it as `host_region`. Unknown non-AWS endpoints return the generic fallback profile (`id = "custom"`).

**Done when:** a table-driven test covers each provider (with and without a region in the host), AWS, IP addresses, localhost with a port, and an unknown domain, plus the S1 tricky-URL tests and the S2 AWS host tests.

### F4 - Client factory

`config_for(endpoint_url, *, provider=None, config=None, session=None) -> botocore.config.Config` and `client(endpoint_url=None, *, provider=None, region_name=None, config=None, session=None, explain_errors=True, **kwargs)`, which returns `boto3.client("s3", ...)`. Apply the precedence rules exactly.

**Done when:** tests prove each precedence level (user Config beats env var beats profile beats fallback), every step of the region order (including `AWS_REGION=us-east-1` with a Backblaze hostname still getting the hostname's region), SigV4 for non-AWS endpoints (a presigned URL from `client()` for a custom endpoint uses SigV4; a user `signature_version` wins), that AWS endpoints get no changes (S2), the TLS rules (S6) and the kill switch (S7).

### F5 - Error explainer

`explain(exc) -> str | None` returns a hint for a known failure. `install(client)` makes every matching `ClientError` (and endpoint errors) raised by that client carry the hint through `exc.add_note()`, each line prefixed `s3quirks:`. Use botocore's event system if it can do this cleanly; otherwise wrap the client's methods. Never change the exception type or swallow an exception. `client(..., explain_errors=True)` calls `install` automatically.

Rules for v0.1:

| Id | Trigger | Hint |
|---|---|---|
| R1 checksum | Non-AWS endpoint, effective request checksum mode is `when_supported`, error code in {`SignatureDoesNotMatch`, `InvalidArgument`, `BadDigest`, `XAmzContentSHA256Mismatch`, `NotImplemented`, `InvalidRequest`, `MissingContentLength`} on an upload, or a message mentioning checksum / `aws-chunked` | Provider may reject the default checksum headers. Show the `when_required` fix and mention `s3quirks probe`. |
| R2 region | `AuthorizationHeaderMalformed`, `PermanentRedirect` or `IllegalLocationConstraintException` | Region mismatch. Show the region from the error body if present. |
| R3 addressing | Connection/DNS error where the host starts with the bucket name | Virtual-host addressing failed. Try `addressing_style="path"`. |
| R4 unsupported | `NotImplemented` or `MethodNotAllowed` on an operation that maps to a feature in the profile's `unsupported` list | "<Provider> doesn't support <feature>", plus the source link. |
| R5 wrong endpoint | `InvalidAccessKeyId` with no `endpoint_url` (talking to AWS) | If these keys belong to another provider, pass `endpoint_url`. |

**Done when:** each rule has a positive and a negative test (botocore `Stubber`), an unrelated error gets no note, notes never contain secrets (S3), and `install()` does nothing under the kill switch (S7).

### F6 - CLI

- `s3quirks detect <endpoint_url>`: matched profile and the settings it would apply.
- `s3quirks profiles`: list providers with `last_verified` dates.
- `s3quirks explain "<error text>"`: run the rules against a pasted error message.
- `--json` on every command. Exit code 0 on success, 2 on bad input.

**Done when:** each command has a test using captured output, output never contains secrets (S3), and no option accepts credentials (S5).

### F7 - Probe

`s3quirks probe --endpoint URL --bucket NAME [--region R] [--multipart] [--json]` checks a live provider with credentials from the normal boto3 chain. It uses an existing bucket only (never creates buckets), writes only under `s3quirks-probe-<random>/` and deletes everything it wrote, even when a check fails.

Checks:

1. Auth and reachability (HeadBucket)
2. Virtual-host vs path addressing: write an object path-style, read it back with the bucket in the hostname, and pass only if the bytes match. An answer alone proves nothing, because some servers ignore the hostname. Skipped when the bucket can't go in the hostname (an IP address, or a bucket name that botocore only sends path-style)
3. PUT with boto3's default checksums (`when_supported`)
4. GET with response checksum validation on
5. Conditional write: second PUT with `If-None-Match: *` on the same key is enforced (412), ignored, or rejected
6. Presigned GET URL works
7. Optional `--multipart`: 2-part upload (5 MiB + 1 byte). Off by default because it uploads data.

Output: a results table, a suggested `botocore.config.Config(...)` snippet, and a ready-to-paste TOML profile block for contributing.

**Done when:** unit tests cover result interpretation (mocked responses) and the S3, S4, S5 and S6 rules, and an integration test (marked `@pytest.mark.integration`, skipped by default) runs against a local S3-compatible server in Docker. Check that the chosen server still publishes images (e.g. SeaweedFS or Garage) before using it.

### F8 - Docs and release

- README: a one-paragraph problem statement, the 3-line quickstart, a before/after traceback, a provider table generated from the TOML by `scripts/gen_provider_table.py` between `<!-- providers:start -->` / `<!-- providers:end -->` markers, and a "How it decides" section explaining the precedence rules.
- CONTRIBUTING: how to add or update a provider (official sources required, run `s3quirks probe`, paste the output in the PR).
- CHANGELOG with 0.1.0.
- `release.yml`: on a pushed `v*` tag, build and publish to PyPI with trusted publishing (no API tokens in the repo), following S8.
- Harden `ci.yml` and add `.github/dependabot.yml` (S8). Add a `build` job (build, install the wheel in a clean venv, run `s3quirks --version`) and an `integration` job on ubuntu that starts SeaweedFS in Docker, pinned by image digest, with random throwaway credentials, and runs the integration test (a missing setup fails instead of skipping).
- The sdist lists what it includes explicitly, so local tool settings never reach PyPI.
- README checksum section (S9) and `SECURITY.md` (S10).

**Done when:** the README table matches the TOML (test this), `uv build` produces a wheel and sdist, a test install from the wheel imports and runs `s3quirks --version`, and the S8 and S9 tests pass.

### v0.2 build order

F9, F11, F14, then F10: these ship as 0.2.0. F12 and F13 are planned for 0.3. Build one feature per request and stop after each. Security rules S1-S11 apply to every new entry point.

### F9 - Framework integrations

- `s3quirks.django_options(endpoint_url, *, provider=None, region_name=None, config=None) -> dict`
  - Returns `{"endpoint_url": ..., "region_name": ..., "client_config": Config(...)}` for `STORAGES[...]["OPTIONS"]`.
  - django-storages' `client_config` overrides its `addressing_style` and `signature_version` options, so both must live inside the returned Config.
  - Check against the current docs of both `django-storages` (`storages.backends.s3.S3Storage`) and `django-storages-s3` (`storages.s3.S3Storage`) and test with each.
- `s3quirks.s3fs_options(endpoint_url, *, provider=None, region_name=None) -> dict`
  - Returns `{"endpoint_url": ..., "client_kwargs": {"region_name": ...}, "config_kwargs": {...}}`, usable as pandas/Dask `storage_options` or as `s3fs.S3FileSystem(**options)`.
  - `s3fs` is not a dependency.
- Async: `config_for()` works with `aiobotocore`'s `create_client` as it is (checked with aiobotocore 3.10.0: a plain `Config` is accepted), so there is no separate async helper. A user's `AioConfig` passed as `config=` keeps its class and async options.
- AWS endpoints and `S3QUIRKS_DISABLE=1`: every helper changes nothing (returns only what the user passed).
- README sections: "Use with Django", "Use with pandas, Dask and s3fs", "Use with aiobotocore".

**Done when:** unit tests cover each helper (precedence, AWS, kill switch, S3/S11 leak tests), and the F14 end-to-end jobs upload and download through each integration.

### F10 - Export for the AWS CLI and other SDKs

`s3quirks aws-profile <endpoint_url> --name NAME [--provider P] [--region R] [--json]` prints a profile block to paste into `~/.aws/config`. Shape (values depend on the provider):

```ini
[profile NAME]
region = <region>
request_checksum_calculation = <mode>
response_checksum_validation = <mode>
services = s3quirks-NAME
s3 =
  addressing_style = <style>

[services s3quirks-NAME]
s3 =
  endpoint_url = <endpoint>
```

- Print only keys in the AWS SDKs and Tools Reference Guide or the AWS CLI docs. `addressing_style` is documented only for the AWS CLI (and boto3), nested under the profile's own `s3 =`. The signature version has no documented key there: leave it out and say so in a comment line. Say in the README which tools read which keys (check the "Support by AWS SDKs and tools" tables in the AWS SDKs and Tools Reference Guide).
- AWS endpoints: print that there is nothing to change, exit 0.
- The settings come from the same `resolve()` as `detect`, but without env vars and shared config: the output depends only on the endpoint, the provider and the command's own options.
- `--name`, `--region` and the endpoint are untrusted. Each has a short list of allowed characters, so a line break, bracket or control character can't add settings to a config file. The endpoint can't have a query or fragment, and an IPv6 address needs a hostname. Errors never echo the value.
- Add a comment line with the profile's `checksum_warning`, if it has one.
- Everything printed that isn't a setting is a `#` comment, so redirected output is harmless.
- Print only. Never write files. Never print credentials (S11).

**Done when:** output tests for every bundled provider, the AWS case and the no-credentials rule; the F14 end-to-end job copies a file with the AWS CLI using only the generated profile (via `AWS_CONFIG_FILE` pointing to a temp file).

### F11 - Provider data refresh and new providers

- Re-verify every existing profile against current official docs. Change a value only when the docs support it, update `last_verified`, and list every change in the CHANGELOG. Check in particular:
  - Cloudflare R2: reported fixed in early 2025. Its docs list CRC32, CRC32C, SHA1, SHA256 and CRC64NVME checksums.
  - Backblaze B2: support for the new checksum headers was reported in July 2025, but some of its SDK pages still say otherwise.
  - DigitalOcean Spaces: PutObject lists `x-amz-checksum-*` as supported.
  - For these three, leave the checksum fields unset unless an official page or release note confirms that boto3's default (trailing CRC32 over `aws-chunked`) works. Record what is still unverified in `notes`. A passing `s3quirks probe` against a real account is supporting evidence, not a source.
  - MinIO: the community repository was archived in 2026 and is source-only; current docs describe MinIO AIStor. Update notes and sources.
- New hosted providers (matched by hostname): Hetzner Object Storage, Scaleway Object Storage, OVHcloud Object Storage, Akamai (Linode) Object Storage, Storj.
- New self-hosted providers (selected with `provider=`, never matched by hostname): Garage, SeaweedFS.
  - Garage signs with the region set in its `s3_region` (default `"garage"`) and defaults to path-style; confirm against its docs and compatibility table.
- Add only the providers listed here.
- Fix wording that is now too strong. Where README, SPEC.md or a hint says "many" providers reject the default checksums, say that some providers and older self-hosted versions do, and that several have since fixed it. Mention that `s3quirks probe` shows whether a provider still needs `when_required`.
- `s3quirks detect --sources` shows the source URL and `last_verified` for every value that came from a profile.
- Same rules as F2, including the AWS-hostname validation.

**Done when:** validation passes, the README table is regenerated, every new value has an official source, and the detection table tests cover each new provider.

### F12 - Keep the data fresh (planned for v0.3)

- `.github/workflows/freshness.yml`: runs monthly and on manual dispatch. One job, `permissions: contents: read, issues: write`, no secrets, actions pinned to SHAs.
- It runs `scripts/stale_profiles.py`, which lists profiles whose `last_verified` is older than 180 days, and opens or updates a single issue titled "Provider data to re-verify" (no duplicates).
- Regular CI prints a warning (not a failure) for profiles older than 180 days.
- Update the workflow checker tests so S8 still holds.
- Note: GitHub pauses scheduled workflows in public repositories after 60 days without activity; re-enable it from the Actions tab if that happens.

**Done when:** the script is unit-tested with fake dates and the workflow checker passes.

### F13 - Dependable output for scripts and tools (planned for v0.3)

- Every `--json` output includes `"schema_version": 1`. Document the schema in `docs/json-output.md`; changes follow semantic versioning.
- Stable hint ids next to R1-R5: `checksum-headers`, `region-mismatch`, `addressing-style`, `unsupported-feature`, `wrong-endpoint`. Add `s3quirks.Hint` (id, cause, fix, source) and `s3quirks.find_hint(exc, ...) -> Hint | None`. `explain()` keeps returning `str | None`.
- `docs/errors.md`: one section per error users see - the exact error text, cause, fix and hint id. Link it from the README. A test checks it matches the rules so it can't drift.
- Ship `py.typed`. Full type hints and a short docstring example on every public function, enforced by a test.

**Done when:** every CLI command's JSON has `schema_version`, `find_hint` is tested for each rule, and the docs tests pass.

### F14 - End-to-end testing and release checks

1. **Unit tests:** existing suite plus everything above.
2. **Compatibility matrix:** Python 3.11-3.15 on Ubuntu, Windows and macOS. Extra jobs with the oldest supported versions (`boto3` and `botocore` 1.36.0, `s3transfer` 0.11.2) and with the latest ones on PyPI, not the locked ones.
3. **Real servers in CI** (Docker, pinned by digest, random credentials created at runtime): SeaweedFS (`chrislusf/seaweedfs`) and Garage (`dxflrs/garage`, the image named in Garage's own docs). The jobs wait until the server answers requests for the test bucket, and print its logs on failure. MinIO is left out: there is no maintained official image, and third-party ones are never used.
4. **User journeys**, against each real server, from the built wheel installed in a clean venv:
   - quickstart: upload, download, presigned GET
   - Django upload and read through django-storages
   - pandas `to_csv` / `read_csv` round trip through s3fs
   - aiobotocore upload and download
   - `s3quirks probe --multipart` passes and leaves nothing behind (a server whose profile lists `conditional_writes` as unsupported may fail only that check)
   - AWS CLI upload and download (`aws s3 cp` and `aws s3api put-object`), using only the `aws-profile` output through `AWS_CONFIG_FILE`
   - A missing server, library or AWS CLI fails the journey in CI instead of skipping it.
   - Integration packages are test-only dependencies.
5. **Security regression:** for every new entry point, userinfo URLs are rejected without echoing; S3 hosts in every AWS partition are left unchanged; no credentials in any output (S11).
6. **Packaging:** build, check that the metadata and README render on PyPI (`twine check` or equivalent), install the wheel in a clean venv, run `s3quirks --version`.
7. **Manual live check before release** (local only, never in CI): run `s3quirks probe` against any real provider accounts available. Record only the provider name and pass/fail in the release notes. Never commit credentials or account ids.

## Release checklist (v0.2)

- All CI jobs green on `main`.
- Version 0.2.0, CHANGELOG section with the date, README provider table regenerated.
- Push tag `v0.2.0`, approve the `pypi` environment, then create the GitHub Release from the CHANGELOG section.

## Later (not v0.2)

- AWS's next-generation Python SDK is experimental and plans S3 support. Once it supports S3 and stabilises, add a config helper for it.
- A community results matrix built from submitted `probe` outputs.
- A Go module for `aws-sdk-go-v2`.
