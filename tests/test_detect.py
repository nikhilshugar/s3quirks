import pytest
from aws_partitions import PARTITIONS, partition_s3_hosts

from s3quirks import aws, detect
from s3quirks.aws import AWS_SAMPLE_HOSTS
from s3quirks.detect import parse_endpoint

# (endpoint_url, expected profile id, expected region, expected addressing_style)
# "region" is the hostname region if there is one, else the profile's default_region.
CASES = [
    # AWS: changes nothing, so no region or addressing from the profile
    ("https://s3.amazonaws.com", "aws", None, None),
    ("https://s3.us-west-2.amazonaws.com", "aws", None, None),
    # Cloudflare R2: no region in the host, the profile's "auto" applies
    ("https://abc123.r2.cloudflarestorage.com", "cloudflare-r2", "auto", None),
    ("https://abc123.eu.r2.cloudflarestorage.com", "cloudflare-r2", "auto", None),
    # Backblaze B2: region in the host
    ("https://s3.us-west-004.backblazeb2.com", "backblaze-b2", "us-west-004", None),
    ("https://s3.eu-central-003.backblazeb2.com", "backblaze-b2", "eu-central-003", None),
    # DigitalOcean Spaces: region in the host
    ("https://nyc3.digitaloceanspaces.com", "digitalocean-spaces", "nyc3", "virtual"),
    ("https://fra1.digitaloceanspaces.com", "digitalocean-spaces", "fra1", "virtual"),
    # Hugging Face: namespace in the host or in the path, no region in the host
    ("https://my-org.s3.hf.co", "huggingface", "us-east-1", "path"),
    ("https://s3.hf.co/my-org", "huggingface", "us-east-1", "path"),
    # IP addresses and localhost (MinIO, Ceph and friends): generic fallback, path style
    ("http://127.0.0.1:9000", "custom", "us-east-1", "path"),
    ("http://192.168.1.10", "custom", "us-east-1", "path"),
    ("https://[::1]:9000", "custom", "us-east-1", "path"),
    ("http://localhost:9000", "custom", "us-east-1", "path"),
    ("http://localhost", "custom", "us-east-1", "path"),
    # Unknown domains: path only with a non-standard port
    ("https://storage.example.net", "custom", "us-east-1", "auto"),
    ("https://storage.example.net:443", "custom", "us-east-1", "auto"),
    ("http://storage.example.net:80", "custom", "us-east-1", "auto"),
    ("https://storage.example.net:8443", "custom", "us-east-1", "path"),
]


@pytest.mark.parametrize(("url", "profile_id", "region", "addressing"), CASES)
def test_detect(url, profile_id, region, addressing):
    profile = detect(url)
    assert profile.id == profile_id
    assert (profile.host_region or profile.default_region) == region
    assert profile.addressing_style == addressing


def test_hostname_region_is_kept_apart_from_default_region():
    profile = detect("https://s3.us-west-004.backblazeb2.com")
    assert profile.host_region == "us-west-004"
    assert profile.default_region is None


def test_profiles_without_region_in_host_have_no_host_region():
    assert detect("https://abc123.r2.cloudflarestorage.com").host_region is None
    assert detect("https://storage.example.net").host_region is None


def test_no_endpoint_means_plain_aws():
    assert detect(None) is None


def test_custom_profile_uses_safe_checksums():
    profile = detect("https://storage.example.net")
    assert profile.request_checksum_calculation == "when_required"
    assert profile.response_checksum_validation == "when_required"


def test_region_from_host_does_not_change_cached_profiles():
    assert detect("https://s3.us-west-004.backblazeb2.com").host_region == "us-west-004"
    assert detect("https://s3.us-east-005.backblazeb2.com").host_region == "us-east-005"


# --- S2: never change AWS ---


@pytest.mark.parametrize("host", AWS_SAMPLE_HOSTS)
def test_every_aws_host_detects_as_aws(host):
    profile = detect(f"https://{host}")
    assert profile.id == "aws"
    assert profile.host_region is None
    assert profile.default_region is None
    assert profile.addressing_style is None
    assert profile.request_checksum_calculation is None
    assert profile.response_checksum_validation is None


@pytest.mark.parametrize("partition", PARTITIONS, ids=lambda p: p["id"])
def test_every_partition_s3_host_detects_as_aws(partition):
    hosts = partition_s3_hosts(partition)
    assert hosts or not partition["regions"]  # botocore 1.36.0 lists no regions for aws-iso-f
    for host in hosts:
        assert detect(f"https://{host}").id == "aws", host


@pytest.mark.parametrize(
    "host",
    [
        "s3.eusc-de-east-1.amazonaws.eu",  # AWS European Sovereign Cloud
        "s3.us-iso-east-1.c2s.ic.gov",
        "s3.us-isob-east-1.sc2s.sgov.gov",
        "s3.eu-isoe-west-1.cloud.adc-e.uk",
        "s3.us-isof-south-1.csp.hci.ic.gov",
    ],
)
def test_aws_partitions_outside_amazonaws_com_are_aws(host):
    assert detect(f"https://{host}").id == "aws"
    assert detect(f"https://{host.upper()}.").id == "aws"


@pytest.mark.parametrize(
    "url",
    ["https://amazonaws.eu.evil.com", "https://evilamazonaws.eu", "https://notc2s.ic.gov"],
)
def test_partition_look_alikes_are_not_aws(url):
    assert detect(url).id == "custom"


def test_fallback_patterns_without_any_domains(monkeypatch):
    # The aws profile's patterns in providers.toml still catch AWS hosts.
    monkeypatch.setattr(aws, "aws_domains", lambda: ())
    assert detect("https://s3.us-east-1.amazonaws.com").id == "aws"
    assert detect("https://s3.cn-north-1.amazonaws.com.cn").id == "aws"


def test_known_domains_cover_every_partition():
    # Users with an older botocore depend on this list: add the domains of a new partition to it.
    for partition in PARTITIONS:
        outputs = partition["outputs"]
        assert outputs["dnsSuffix"] in aws.KNOWN_DOMAINS
        assert outputs["dualStackDnsSuffix"] in aws.KNOWN_DOMAINS


def test_known_domains_when_partition_data_is_missing(monkeypatch):
    monkeypatch.setattr(aws.botocore.loaders.Loader, "load_data", _raise_missing)
    aws.partitions.cache_clear()
    aws.aws_domains.cache_clear()
    try:
        assert aws.aws_domains() == aws.KNOWN_DOMAINS
        for partition in PARTITIONS:
            assert all(aws.is_aws_host(host) for host in partition_s3_hosts(partition))
    finally:
        aws.partitions.cache_clear()
        aws.aws_domains.cache_clear()


def _raise_missing(*args, **kwargs):
    raise OSError("no data")


# --- S1: hostname parsing ---


@pytest.mark.parametrize(
    "url",
    [
        "https://s3.amazonaws.com@evil.com",
        "https://user:pass@s3.amazonaws.com",
        "https://abc.r2.cloudflarestorage.com@evil.com",
        "https://KEY:SECRET@bad_host.example.com",
        "https://@storage.example.net",
        "http://FAKEUSER@localhost:9000",
        # raw secrets with "/" or "?" move the "@" out of the netloc
        "https://KEY:abc/def@s3.us-west-004.backblazeb2.com",
        "https://KEY:abc?def@s3.us-west-004.backblazeb2.com",
    ],
)
def test_userinfo_rejected(url):
    with pytest.raises(ValueError, match="must not contain a username or password") as info:
        detect(url)
    message = str(info.value)
    before_at, _, after_at = url.partition("://")[2].partition("@")
    assert not before_at or before_at not in message
    assert after_at not in message  # not even the host is echoed


@pytest.mark.parametrize(
    ("url", "profile_id"),
    [
        # look-alikes
        ("https://s3.amazonaws.com.evil.com", "custom"),
        ("https://evilamazonaws.com", "custom"),
        ("https://amazonaws.com-evil.net", "custom"),
        ("https://abc.r2.cloudflarestorage.com.evil.com", "custom"),
        ("https://nyc3.digitaloceanspaces.com.evil.com", "custom"),
        ("https://s3.hf.co.evil.com", "custom"),
        ("https://evil-s3.hf.co.example", "custom"),
        # uppercase
        ("HTTPS://S3.US-EAST-1.AMAZONAWS.COM", "aws"),
        ("https://NYC3.DigitalOceanSpaces.com", "digitalocean-spaces"),
        # trailing dots
        ("https://s3.amazonaws.com.", "aws"),
        ("https://s3.cn-north-1.amazonaws.com.cn.", "aws"),
        ("https://s3.us-west-004.backblazeb2.com.", "backblaze-b2"),
    ],
)
def test_tricky_urls(url, profile_id):
    assert detect(url).id == profile_id


def test_uppercase_host_gives_lowercase_region():
    assert detect("https://S3.US-WEST-004.BACKBLAZEB2.COM").host_region == "us-west-004"


def test_trailing_dot_keeps_region():
    assert detect("https://nyc3.digitaloceanspaces.com.").host_region == "nyc3"


def _hostname_of_length(length):
    labels, remaining = [], length
    while remaining > 0:
        size = min(63, remaining)
        labels.append("a" * size)
        remaining -= size + 1
    host = ".".join(labels)
    return host[:length]


def test_253_character_hostname_accepted():
    host = _hostname_of_length(253)
    assert len(host) == 253
    assert detect(f"https://{host}").id == "custom"


def test_254_character_hostname_rejected():
    host = _hostname_of_length(254)
    assert len(host) == 254
    with pytest.raises(ValueError, match="longer than 253"):
        detect(f"https://{host}")


def test_trailing_dot_does_not_count_toward_length():
    host = _hostname_of_length(253)
    assert detect(f"https://{host}.").id == "custom"


@pytest.mark.parametrize(
    "url",
    [
        "",
        "s3.amazonaws.com",
        "s3.amazonaws.com:443",
        "ftp://s3.amazonaws.com",
        "https://",
        "https://.",
        "https://user@",
    ],
)
def test_bad_urls_rejected(url):
    with pytest.raises(ValueError, match="must look like https://host"):
        detect(url)


def test_bad_port_rejected():
    with pytest.raises(ValueError, match="bad port"):
        detect("https://storage.example.net:99999")


def test_bad_port_is_not_echoed():
    # "https://KEY:SECRET" parses as host KEY with port SECRET.
    with pytest.raises(ValueError, match="bad port") as info:
        detect("https://FAKEKEYID:fake-secret-value")
    assert "fake-secret-value" not in str(info.value)


def test_parse_endpoint_returns_host_and_port():
    assert parse_endpoint("https://Example.COM.:8443/path?q=1") == ("example.com", 8443)
    assert parse_endpoint("https://example.com") == ("example.com", None)
