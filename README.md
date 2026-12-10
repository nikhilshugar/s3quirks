# s3quirks

Configure boto3 correctly for S3-compatible providers (Cloudflare R2, Backblaze B2, MinIO,
Ceph RGW, ...) and get a plain-English cause and fix for their cryptic errors.

Work in progress. Not released yet.

## Development

```
uv sync
uv run ruff check .
uv run ruff format --check .
uv run pytest
uv run s3quirks --version
```

## License

MIT
