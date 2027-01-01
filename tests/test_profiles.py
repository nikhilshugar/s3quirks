import datetime
import re

import pytest

from s3quirks.aws import AWS_SAMPLE_HOSTS, aws_sample_hosts
from s3quirks.profiles import (
    FEATURE_IDS,
    Profile,
    ProfileError,
    load_profiles,
    parse_profiles,
    profile_from_dict,
)

PROVIDERS = {
    "aws",
    "cloudflare-r2",
    "backblaze-b2",
    "digitalocean-spaces",
    "hetzner",
    "scaleway",
    "ovhcloud",
    "akamai-linode",
    "storj",
    "minio",
    "ceph-rgw",
    "garage",
    "seaweedfs",
    "huggingface",
}

DOCS = "https://docs.example.com/s3-compatibility"
DROP = object()  # marker: remove this key from the entry


def valid_entry(**changes):
    entry = {
        "id": "example",
        "name": "Example Storage",
        "endpoint_patterns": [r"^s3(\.[a-z0-9-]+)?\.example\.com$"],
        "region_from_host": r"^s3\.([a-z0-9-]+)\.example\.com$",
        "default_region": "us-east-1",
        "addressing_style": "path",
        "request_checksum_calculation": "when_required",
        "response_checksum_validation": "when_required",
        "unsupported": ["object_lock"],
        "notes": "",
        "sources": [DOCS],
        "value_sources": {"default_region": [DOCS], "unsupported": [DOCS]},
        "last_verified": datetime.date(2026, 12, 10),
    }
    entry.update(changes)
    return {k: v for k, v in entry.items() if v is not DROP}


def aws_entry(**changes):
    entry = {
        "id": "aws",
        "name": "Amazon S3",
        "endpoint_patterns": [r"^(.+\.)?amazonaws\.com$"],
        "last_verified": datetime.date(2026, 12, 10),
    }
    entry.update(changes)
    return entry


# --- the bundled data file ---


def test_bundled_profiles_load():
    profiles = load_profiles()
    assert set(profiles) == PROVIDERS
    assert all(isinstance(p, Profile) for p in profiles.values())


def test_bundled_non_aws_profiles_have_sources():
    for profile in load_profiles().values():
        if profile.id != "aws":
            assert profile.sources, profile.id


def test_bundled_aws_profile_changes_nothing():
    aws = load_profiles()["aws"]
    assert aws.addressing_style is None
    assert aws.request_checksum_calculation is None
    assert aws.response_checksum_validation is None
    assert aws.default_region is None
    assert aws.unsupported == ()


@pytest.mark.parametrize("host", AWS_SAMPLE_HOSTS)
def test_bundled_aws_profile_matches_every_aws_host(host):
    # S2: standard, dualstack, FIPS and China hosts must all be recognised as AWS.
    aws = load_profiles()["aws"]
    assert any(re.fullmatch(p, host) for p in aws.endpoint_patterns)


def test_bundled_non_aws_profiles_never_match_aws_hosts():
    # S2: no other provider may claim an AWS hostname, in any partition.
    for host in aws_sample_hosts():
        for profile in load_profiles().values():
            if profile.id != "aws":
                assert not any(re.fullmatch(p, host) for p in profile.endpoint_patterns), host


@pytest.mark.parametrize(
    "host",
    [
        "s3.eusc-de-east-1.amazonaws.eu",
        "s3.dualstack.eusc-de-east-1.amazonaws.eu",
        "s3.us-iso-east-1.c2s.ic.gov",
        "s3.us-isob-east-1.sc2s.sgov.gov",
        "s3.eu-isoe-west-1.cloud.adc-e.uk",
        "s3.us-isof-east-1.csp.hci.ic.gov",
        "s3.us-east-1.api.aws",
    ],
)
def test_sample_hosts_cover_every_partition(host):
    assert host in aws_sample_hosts()


def test_bundled_last_verified_not_in_future():
    today = datetime.date.today()
    for profile in load_profiles().values():
        assert profile.last_verified <= today, profile.id


# --- valid input ---


def test_valid_entry_builds_profile():
    profile = profile_from_dict(valid_entry())
    assert profile.id == "example"
    assert profile.endpoint_patterns == (r"^s3(\.[a-z0-9-]+)?\.example\.com$",)
    assert profile.unsupported == ("object_lock",)
    assert profile.last_verified == datetime.date(2026, 12, 10)
    assert profile.value_sources == {"default_region": (DOCS,), "unsupported": (DOCS,)}


def test_optional_fields_default_to_unset():
    entry = {
        "id": "minimal",
        "name": "Minimal",
        "sources": ["https://docs.example.com"],
        "last_verified": datetime.date(2026, 12, 10),
    }
    profile = profile_from_dict(entry)
    assert profile.addressing_style is None
    assert profile.request_checksum_calculation is None
    assert profile.endpoint_patterns == ()
    assert profile.notes == ""


def test_all_feature_ids_accepted():
    profile = profile_from_dict(valid_entry(unsupported=list(FEATURE_IDS)))
    assert profile.unsupported == FEATURE_IDS


def test_aws_may_have_no_sources():
    profile = profile_from_dict(aws_entry())
    assert profile.sources == ()


def test_aws_profile_may_match_aws_hosts():
    patterns = [r"^(.+\.)?amazonaws\.com$", r"^(.+\.)?amazonaws\.com\.cn$"]
    profile = profile_from_dict(aws_entry(endpoint_patterns=patterns))
    assert profile.endpoint_patterns == tuple(patterns)


def test_profile_is_frozen():
    profile = profile_from_dict(valid_entry())
    with pytest.raises(AttributeError):
        profile.name = "changed"


def test_load_profiles_from_path(tmp_path):
    path = tmp_path / "providers.toml"
    path.write_text(
        '[[provider]]\nid = "x"\nname = "X"\nsources = ["https://x.example"]\n'
        "last_verified = 2026-12-10\n",
        encoding="utf-8",
    )
    assert set(load_profiles(path)) == {"x"}


# --- one bad profile per validation rule ---


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"id": DROP}, "provider id"),
        ({"id": "Bad_ID"}, "provider id"),
        ({"id": ""}, "provider id"),
        ({"surprise": 1}, "unknown keys"),
        ({"name": DROP}, "'name'"),
        ({"id": "example\n"}, "provider id"),
        ({"name": "  "}, "'name'"),
        ({"name": "One\nregion = two"}, "'name' must be one line"),
        ({"name": "One\r"}, "'name' must be one line"),
        ({"name": "One\n"}, "'name' must be one line"),
        ({"name": "One\u2028two"}, "'name' must be one line"),
        ({"name": "Caf\u00e9"}, "'name' must be one line"),
        ({"last_verified": DROP}, "'last_verified'"),
        ({"last_verified": "2026-12-10"}, "'last_verified'"),
        ({"last_verified": datetime.datetime(2026, 12, 10, 12, 0)}, "'last_verified'"),
        ({"default_region": 5}, "'default_region' must be a string"),
        ({"default_region": ""}, "'default_region' must be 1 to 63"),
        ({"default_region": "eu-1\n"}, "'default_region' must be 1 to 63"),
        ({"default_region": "eu-1\ncredential_process = x"}, "'default_region' must be 1 to 63"),
        ({"default_region": "eu 1"}, "'default_region' must be 1 to 63"),
        ({"default_region": "-eu"}, "'default_region' must be 1 to 63"),
        ({"default_region": "123"}, "'default_region' must be 1 to 63"),
        ({"default_region": "a" * 64}, "'default_region' must be 1 to 63"),
        ({"notes": ["a"]}, "'notes' must be a string"),
        ({"checksum_warning": "one\nregion = two"}, "'checksum_warning' must be one line"),
        ({"checksum_warning": ""}, "'checksum_warning' must be one line"),
        ({"sources": "https://docs.example.com"}, "'sources' must be a list"),
        ({"endpoint_patterns": [1]}, "'endpoint_patterns' must be a list"),
        ({"addressing_style": "dns"}, "'addressing_style' must be one of"),
        ({"request_checksum_calculation": "always"}, "'request_checksum_calculation'"),
        ({"response_checksum_validation": "never"}, "'response_checksum_validation'"),
        ({"unsupported": ["teleport"]}, "unknown feature id"),
        ({"endpoint_patterns": ["^s3(.example.com$"]}, "bad regex in 'endpoint_patterns'"),
        ({"region_from_host": "^s3[.example.com$"}, "bad regex in 'region_from_host'"),
        ({"region_from_host": r"^s3\.example\.com$"}, "capture group"),
        ({"sources": []}, "at least one"),
        ({"sources": DROP}, "at least one"),
        ({"sources": ["http://docs.example.com"]}, "not an https URL"),
        ({"value_sources": [DOCS]}, "'value_sources' must be a table"),
        ({"value_sources": {"surprise": [DOCS]}}, "not a value in this profile"),
        ({"value_sources": {"notes": [DOCS]}}, "not a value in this profile"),
        ({"default_region": DROP}, "'default_region', which is not a value in this profile"),
        ({"value_sources": {"default_region": DOCS}}, "non-empty list"),
        ({"value_sources": {"default_region": []}}, "non-empty list"),
        ({"value_sources": {"default_region": ["https://other.example.com"]}}, "not in 'sources'"),
    ],
)
def test_bad_entry_rejected(changes, message):
    with pytest.raises(ProfileError, match=message):
        profile_from_dict(valid_entry(**changes))


@pytest.mark.parametrize("line_break", ["\n", "\r", "\n[default]\nregion = x"])
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", "example"),
        ("name", "Example"),
        ("checksum_warning", "A warning."),
        ("default_region", "us-east-1"),
        ("addressing_style", "path"),
        ("request_checksum_calculation", "when_required"),
        ("response_checksum_validation", "when_required"),
    ],
)
def test_values_that_aws_profile_prints_have_no_line_breaks(field, value, line_break):
    assert getattr(profile_from_dict(valid_entry(**{field: value})), field) == value
    with pytest.raises(ProfileError):
        profile_from_dict(valid_entry(**{field: value + line_break}))


# --- S2: never change AWS ---


@pytest.mark.parametrize(
    "pattern",
    [
        r".*",  # matches everything
        r"^(.+\.)?amazonaws\.com$",  # a copy of the aws pattern
        r"^s3\.[a-z0-9-]+\.amazonaws\.com$",  # regional hosts
        r"^s3\.dualstack\.[a-z0-9-]+\.amazonaws\.com$",  # dualstack hosts
        r"^s3-fips\.[a-z0-9.-]+\.amazonaws\.com$",  # FIPS hosts
        r"^.+\.amazonaws\.com\.cn$",  # China hosts
        r"^s3\.amazonaws\.com$",  # the legacy global host
        r"^s3\.[a-z0-9-]+\.amazonaws\.eu$",  # AWS European Sovereign Cloud
        r"^s3\.dualstack\.[a-z0-9-]+\.amazonaws\.eu$",
        r"^s3\.[a-z0-9-]+\.c2s\.ic\.gov$",  # isolated partitions
        r"^s3\.[a-z0-9-]+\.sc2s\.sgov\.gov$",
        r"^s3\.[a-z0-9-]+\.cloud\.adc-e\.uk$",
        r"^s3\.[a-z0-9-]+\.csp\.hci\.ic\.gov$",
        r"^s3\.[a-z0-9-]+\.api\.aws$",  # dualstack suffix
    ],
)
def test_non_aws_pattern_matching_aws_host_rejected(pattern):
    with pytest.raises(ProfileError, match="matches the AWS hostname"):
        profile_from_dict(valid_entry(endpoint_patterns=[pattern]))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("region_from_host", r"^s3\.([a-z0-9-]+)\.amazonaws\.com$"),
        ("default_region", "us-east-1"),
        ("addressing_style", "path"),
        ("request_checksum_calculation", "when_required"),
        ("response_checksum_validation", "when_required"),
    ],
)
def test_aws_profile_with_override_rejected(field, value):
    with pytest.raises(ProfileError, match="aws profile must not change boto3 settings"):
        profile_from_dict(aws_entry(**{field: value}))


def test_entry_must_be_table():
    with pytest.raises(ProfileError, match="must be a table"):
        profile_from_dict(["not", "a", "table"])


def test_invalid_toml_rejected():
    with pytest.raises(ProfileError, match="invalid TOML"):
        parse_profiles("[[provider]\nid = ")


def test_unknown_top_level_key_rejected():
    with pytest.raises(ProfileError, match="unknown top-level keys"):
        parse_profiles("version = 1\n")


def test_provider_must_be_array_of_tables():
    with pytest.raises(ProfileError, match="array of tables"):
        parse_profiles('[provider]\nid = "x"\n')


def test_duplicate_ids_rejected():
    block = '[[provider]]\nid = "x"\nname = "X"\nsources = ["https://x.example"]\n'
    block += "last_verified = 2026-12-10\n"
    with pytest.raises(ProfileError, match="duplicate provider id 'x'"):
        parse_profiles(block + block)
