# Contributing

Thanks for helping. The most useful contribution is provider knowledge: a new provider, or a
correction to an existing one.

## Setup

You need [uv](https://docs.astral.sh/uv/). Works on Windows, macOS and Linux.

```
uv sync
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

All three must pass before a pull request is merged.

## Adding or updating a provider

Provider facts live in [`src/s3quirks/data/providers.toml`](src/s3quirks/data/providers.toml).
The rules:

- **Official public docs only.** Every value needs the provider's own documentation page in
  `sources`. Blog posts, forum answers, other projects' tables and your own experiments are
  not sources (experiments are still useful as supporting evidence in the PR, see below).
  List the pages behind each value in `[provider.value_sources]`; `s3quirks detect --sources`
  prints them.
- **If the docs don't say, leave the field out.** The generic fallback then applies. Write the
  open question in `notes` as `TODO: unverified - ...`.
- **Never guess**, and never use anything from an employer, internal tool or support ticket.
- Endpoint patterns are regular expressions matched against the whole lowercase hostname.
  They must not match any AWS hostname (validation rejects that).
- Set `last_verified` to the date you checked the docs.

Steps:

1. Edit `providers.toml`. The schema and the allowed feature ids for `unsupported` are in
   [SPEC.md](SPEC.md).
2. Regenerate the README table: `uv run python scripts/gen_provider_table.py`.
3. Add every endpoint hostname in the provider's docs to the tables in
   `tests/test_providers.py`, with the bucket-in-hostname form if there is one.
4. If you have an account, run the probe against a test bucket:

   ```
   uv run s3quirks probe --endpoint https://<endpoint> --bucket <existing-bucket> --multipart
   ```

   It uses your normal boto3 credentials (env vars or `~/.aws`), writes only under a new
   `s3quirks-probe-<random>/` prefix and deletes everything it wrote. Its output never
   contains credentials, signatures or presigned URLs, but read it before you paste it.
5. Open a pull request with the docs links and the probe output pasted in. The probe's
   suggested profile block is a starting point: keep only the values the docs confirm.

## Journey tests

`tests/test_journey_*.py` do what a user does (upload, download, presigned URLs, Django, pandas,
aiobotocore, the AWS CLI, `s3quirks probe`) against a real S3-compatible server. They are skipped unless one
is configured. To run them, start SeaweedFS in Docker with any key and secret you make up:

```
docker run --rm -p 8333:8333 -e AWS_ACCESS_KEY_ID=<any-key> -e AWS_SECRET_ACCESS_KEY=<any-secret> -e S3_BUCKET=test-bucket chrislusf/seaweedfs
```

Then, in PowerShell (use `export` instead of `$env:` in bash):

```
$env:S3QUIRKS_IT_PROVIDER = "seaweedfs"
$env:S3QUIRKS_IT_ENDPOINT = "http://localhost:8333"
$env:S3QUIRKS_IT_BUCKET = "test-bucket"
$env:S3QUIRKS_IT_ACCESS_KEY_ID = "<any-key>"
$env:S3QUIRKS_IT_SECRET_ACCESS_KEY = "<any-secret>"
uv run pytest tests/test_journey_boto3.py
uv run pytest tests/test_journey_aws_cli.py
uv run --isolated --group django-storages pytest tests/test_journey_django.py
uv run --isolated --no-dev --group aio pytest tests/test_journey_aio.py
```

The AWS CLI journey needs the `aws` command, and is skipped without it.

CI runs them on every push against SeaweedFS and Garage, from the built wheel in a clean
environment, with pinned images and random throwaway credentials. There, `S3QUIRKS_IT_REQUIRED=1`
turns a missing server, library or AWS CLI into a failure.

## Library tests

The Django, s3fs and aiobotocore helpers are also tested with the real libraries, without
network access. Each set of libraries has its own dependency group, and the normal test run
skips these tests:

```
uv run --isolated --group django-storages pytest tests/test_django_storages.py
uv run --isolated --python 3.14 --group django-storages-s3 pytest tests/test_django_storages.py
uv run --isolated --no-dev --group aio pytest tests/test_aio.py
```

- django-storages and django-storages-s3 both install a package called `storages`, so they
  can't be installed together. django-storages-s3 needs Python 3.12+.
- aiobotocore needs an older botocore than the newest boto3. `uv.lock` holds both versions, and
  only the `aio` group gets the older one, so it can't be combined with `dev`.
- `--isolated` uses a temporary environment, so your `.venv` keeps the normal versions.

## Code

- Small readable modules, no frameworks. The runtime dependencies are `boto3` and the
  `s3transfer` that boto3 already installs: ask in an issue before adding any dependency.
- Use `pathlib` and nothing shell-specific, so everything works on Windows.
- Never put credentials in code, tests or fixtures.
- Never change behaviour for real AWS endpoints.
- Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/)
  (`feat: ...`, `fix: ...`, `docs: ...`).

## Releasing (maintainer)

1. Set the version in `src/s3quirks/__init__.py` and date the entry in `CHANGELOG.md`.
2. Commit, then tag and push: `git tag v0.1.0` and `git push origin v0.1.0`.
3. The `release` workflow builds the wheel and sdist, checks that the wheel installs and
   reports the tag's version, and waits for approval in the `pypi` environment before
   publishing to PyPI with trusted publishing (no API tokens).

## Security

Please report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md).
