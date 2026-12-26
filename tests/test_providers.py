"""The bundled provider data against every endpoint hostname listed in the providers' docs."""

import re

import pytest

from s3quirks import detect
from s3quirks.aws import aws_sample_hosts
from s3quirks.factory import resolve
from s3quirks.profiles import VALUE_FIELDS, load_profiles

SELF_HOSTED = {"minio", "ceph-rgw", "garage", "seaweedfs"}

DO_REGIONS = "nyc3 ams3 sfo2 sfo3 sgp1 lon1 fra1 tor1 blr1 syd1 atl1 ric1 mkc1".split()
HETZNER_LOCATIONS = "fsn1 nbg1 hel1".split()
SCALEWAY_REGIONS = "fr-par nl-ams pl-waw it-mil".split()
OVH_REGIONS = (
    "gra rbx sbg eu-west-par eu-south-mil de uk waw bhs ca-east-tor sgp ap-southeast-syd "
    "ap-south-mum"
).split()
OVH_PRIVATE_REGIONS = "gra rbx sbg eu-west-par eu-south-mil lim bhs".split()
AKAMAI_ENDPOINTS = (
    "us-southeast-1 us-ord-1 us-ord-10 us-lax-1 us-lax-4 us-mia-1 us-east-1 us-sea-1 us-sea-9 "
    "us-iad-1 us-iad-10 us-iad-18 id-cgk-1 in-maa-1 in-maa-5 in-bom-1 jp-osa-1 jp-osa-3 "
    "jp-tyo-1 ap-south-1 sg-sin-1 eu-central-1 de-fra-1 es-mad-1 fr-par-1 fr-par-13 gb-lon-1 "
    "it-mil-1 nl-ams-1 se-sto-1 au-mel-1 br-gru-1"
).split()

# Provider id -> {hostname from the docs: region read from it}. A bucket-in-hostname form is
# listed where the docs show one.
HOSTS = {
    "cloudflare-r2": {
        "abc123.r2.cloudflarestorage.com": None,
        "abc123.eu.r2.cloudflarestorage.com": None,
        "abc123.us.r2.cloudflarestorage.com": None,
        "abc123.fedramp.r2.cloudflarestorage.com": None,
        "my-bucket.abc123.r2.cloudflarestorage.com": None,
    },
    "backblaze-b2": {
        f"{bucket}s3.{region}.backblazeb2.com": region
        for bucket in ("", "my-bucket.")
        for region in ("us-west-000", "us-west-002", "us-west-004", "us-east-005")
    },
    "digitalocean-spaces": {
        f"{bucket}{region}.digitaloceanspaces.com": region
        for bucket in ("", "my-bucket.")
        for region in DO_REGIONS
    },
    "hetzner": {
        f"{bucket}{location}.your-objectstorage.com": location
        for bucket in ("", "my-bucket.")
        for location in HETZNER_LOCATIONS
    },
    "scaleway": {
        f"{bucket}{host}": region
        for bucket in ("", "my-bucket.")
        for region in SCALEWAY_REGIONS
        for host in (f"s3.{region}.scw.cloud", f"s3-vpc.{region}.scw.eu")
    },
    "ovhcloud": {
        **{
            f"{bucket}s3.{region}.io.cloud.ovh.net": region
            for bucket in ("", "my-bucket.")
            for region in OVH_REGIONS
        },
        **{f"s3.{region}.perf.cloud.ovh.net": region for region in OVH_REGIONS},
        **{
            f"{bucket}pe-a1b2c3d4.s3.{region}.endpoint.cloud.ovh.net": region
            for bucket in ("", "my-bucket.")
            for region in OVH_PRIVATE_REGIONS
        },
        # The docs don't say which region to sign with here.
        "s3.rbx-archive.io.cloud.ovh.net": None,
        "my-bucket.s3.rbx-archive.io.cloud.ovh.net": None,
    },
    "akamai-linode": {
        f"{bucket}{endpoint}.linodeobjects.com": None
        for bucket in ("", "my-bucket.")
        for endpoint in AKAMAI_ENDPOINTS
    },
    "storj": {"gateway.storjshare.io": None},
    "huggingface": {"s3.hf.co": None, "my-org.s3.hf.co": None},
}
ALL_HOSTS = [
    (provider, host, region) for provider, hosts in HOSTS.items() for host, region in hosts.items()
]

# One endpoint per provider for the look-alike tests, with its registrable domain.
LOOK_ALIKE_BASES = {
    "cloudflare-r2": ("abc123.r2.cloudflarestorage.com", "cloudflarestorage.com"),
    "backblaze-b2": ("s3.us-west-004.backblazeb2.com", "backblazeb2.com"),
    "digitalocean-spaces": ("nyc3.digitaloceanspaces.com", "digitaloceanspaces.com"),
    "hetzner": ("fsn1.your-objectstorage.com", "your-objectstorage.com"),
    "scaleway": ("s3.fr-par.scw.cloud", "scw.cloud"),
    "ovhcloud": ("s3.gra.io.cloud.ovh.net", "ovh.net"),
    "akamai-linode": ("us-ord-1.linodeobjects.com", "linodeobjects.com"),
    "storj": ("gateway.storjshare.io", "storjshare.io"),
    "huggingface": ("s3.hf.co", "hf.co"),
}


def matching(host):
    """Ids of every bundled profile with a pattern that matches `host`."""
    return [
        p.id
        for p in load_profiles().values()
        if any(re.fullmatch(pattern, host) for pattern in p.endpoint_patterns)
    ]


def test_every_provider_is_covered():
    providers = set(load_profiles()) - {"aws"}
    assert set(HOSTS) | SELF_HOSTED == providers
    assert set(LOOK_ALIKE_BASES) == set(HOSTS)


# --- hostnames ---


@pytest.mark.parametrize(("provider", "host", "region"), ALL_HOSTS)
def test_documented_host(provider, host, region):
    profile = detect(f"https://{host}")
    assert profile.id == provider
    assert profile.host_region == region
    assert matching(host) == [provider]  # and no other provider's pattern


@pytest.mark.parametrize("provider", HOSTS)
def test_never_matches_aws(provider):
    hosts = [*aws_sample_hosts(), "my-bucket.s3.amazonaws.com", "my-bucket.s3.us-east-1.api.aws"]
    for host in hosts:
        assert provider not in matching(host), host


@pytest.mark.parametrize("provider", LOOK_ALIKE_BASES)
def test_look_alikes_do_not_match(provider):
    host, domain = LOOK_ALIKE_BASES[provider]
    assert detect(f"https://{host}").id == provider
    look_alikes = [
        f"{host}.evil.com",
        f"my-bucket.{host}.evil.com",
        f"{host}-evil.com",
        f"{host}evil.com",
        host.replace(f".{domain}", f".evil{domain}"),
        host.replace(f".{domain}", f".evil-{domain}"),
        host.replace(f".{domain}", f"-{domain}"),
        host.replace(".", "x"),  # an unescaped dot in a pattern would match this
        host.replace(f".{domain}", "." + domain.replace(".", "x") + ".com"),
        domain,
        f"www.{domain}",
    ]
    for look_alike in look_alikes:
        assert look_alike != host
        assert matching(look_alike) == [], look_alike
        assert detect(f"https://{look_alike}").id == "custom", look_alike


@pytest.mark.parametrize(
    "host",
    [
        # static websites and CDNs
        "my-bucket.nyc3-static.digitaloceanspaces.com",
        "my-bucket.nyc3.cdn.digitaloceanspaces.com",
        "my-bucket.s3-website.fr-par.scw.cloud",
        "my-bucket.s3-website.gra.io.cloud.ovh.net",
        "my-bucket.website-us-southeast-1.linodeobjects.com",
        # other products
        "s3.gra.cloud.ovh.net",  # OVHcloud's legacy Swift endpoint
        "storage.gra.cloud.ovh.net",
        "link.us1.storjshare.io",  # Storj link sharing
        "my-bucket.gateway.storjshare.io",  # not a documented form
        # malformed private endpoints
        "pe-xyz.s3.gra.endpoint.cloud.ovh.net",
        "s3.gra.endpoint.cloud.ovh.net",
        "s3-vpc.fr-par.scw.cloud",
        "s3.fr-par.scw.eu",
    ],
)
def test_other_hosts_of_the_same_companies_do_not_match(host):
    assert matching(host) == []


@pytest.mark.parametrize("provider", sorted(SELF_HOSTED))
def test_self_hosted_providers_are_never_matched_by_hostname(provider):
    profile = load_profiles()[provider]
    assert profile.endpoint_patterns == ()
    assert profile.region_from_host is None
    assert detect(f"https://s3.{provider}.example.com").id == "custom"


# --- settings ---


@pytest.mark.parametrize(
    ("url", "provider", "region", "addressing", "checksums"),
    [
        ("https://nyc3.digitaloceanspaces.com", None, "nyc3", "virtual", "when_supported"),
        ("https://fsn1.your-objectstorage.com", None, "fsn1", "virtual", "when_required"),
        ("https://s3.fr-par.scw.cloud", None, "fr-par", "auto", "when_required"),
        ("https://s3.gra.io.cloud.ovh.net", None, "gra", "auto", "when_required"),
        ("https://in-bom-1.linodeobjects.com", None, "us-east-1", "auto", "when_required"),
        ("https://gateway.storjshare.io", None, "us-east-1", "path", "when_required"),
        ("https://s3.mycompany.com", "garage", "garage", "path", "when_required"),
        ("https://s3.mycompany.com", "seaweedfs", "us-east-1", "path", "when_required"),
    ],
)
def test_resolved_settings(url, provider, region, addressing, checksums):
    settings = resolve(url, provider=provider)
    assert settings.region == region
    assert settings.addressing_style == addressing
    assert settings.request_checksum_calculation == checksums
    assert settings.response_checksum_validation == checksums
    assert settings.signature_version == "s3v4"


# --- sources ---


@pytest.mark.parametrize("provider", list(load_profiles()))
def test_every_value_has_a_source(provider):
    profile = load_profiles()[provider]
    set_values = {name for name in VALUE_FIELDS if getattr(profile, name)}
    assert set(profile.value_sources) == set_values
