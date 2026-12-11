# Security policy

## Reporting a vulnerability

Please **do not open a public issue** for a security problem.

Report it privately through GitHub's private vulnerability reporting: open the repository's
**Security** tab and choose **Report a vulnerability**. Only the maintainer can see the
report. Include what you found, how to reproduce it, and which version you used.

You can expect a first reply within a week. Once a fix is released, the advisory is published
with credit to you, unless you prefer otherwise.

## Supported versions

Only the latest release gets security fixes.

## What counts

Examples of things worth reporting:

- s3quirks weakening AWS integrity defaults or changing any setting for an AWS endpoint.
- An error note, CLI output or probe output that contains an access key, secret key, session
  token, signature or presigned URL.
- The probe touching objects outside its own `s3quirks-probe-<random>/` prefix, or creating
  or deleting buckets.
- TLS verification being turned off.
- A hostname that tricks endpoint detection into treating one provider as another.

s3quirks intentionally sets `request_checksum_calculation` and `response_checksum_validation`
to `when_required` for non-AWS endpoints; that is documented behaviour (see the README), not
a vulnerability.
