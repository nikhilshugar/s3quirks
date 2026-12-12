"""Which hostnames belong to AWS. s3quirks never changes anything for them (SPEC.md, S2).

The AWS domains come from botocore's own partition data (botocore/data/partitions.json), so
new partitions such as the AWS European Sovereign Cloud (amazonaws.eu) and the isolated
partitions are covered as soon as botocore knows them.
"""

import functools

import botocore.loaders

# Always AWS, even if botocore's partition data can't be read. The same domains as the
# patterns of the "aws" profile in providers.toml.
FALLBACK_DOMAINS = ("amazonaws.com", "amazonaws.com.cn")

# Real S3 hostnames from the AWS endpoint docs (https://docs.aws.amazon.com/general/latest/gr/s3.html
# and https://docs.amazonaws.cn/en_us/general/latest/gr/endpoints-Beijing.html). Profile
# validation checks these together with hostnames built from the partition data.
AWS_SAMPLE_HOSTS = (
    "s3.amazonaws.com",
    "my-bucket.s3.amazonaws.com",
    "s3.us-east-1.amazonaws.com",
    "my-bucket.s3.us-east-1.amazonaws.com",
    "s3.us-west-2.amazonaws.com",
    "s3.dualstack.us-east-2.amazonaws.com",
    "s3-fips.us-east-1.amazonaws.com",
    "s3-fips.dualstack.us-west-2.amazonaws.com",
    "s3.cn-north-1.amazonaws.com.cn",
    "s3.dualstack.cn-north-1.amazonaws.com.cn",
    "my-bucket.s3.cn-north-1.amazonaws.com.cn",
)


@functools.cache
def partitions() -> tuple[dict, ...]:
    """The partitions in botocore's partitions.json, or () if it can't be read."""
    try:
        data = botocore.loaders.Loader(
            extra_search_paths=[botocore.loaders.Loader.BUILTIN_DATA_PATH],
            include_default_search_paths=False,
        ).load_data("partitions")
        return tuple(p for p in data["partitions"] if isinstance(p, dict))
    except Exception:  # missing or malformed data: the fallback domains still apply
        return ()


@functools.cache
def aws_domains() -> tuple[str, ...]:
    """Every AWS DNS suffix: the fallback domains plus each partition's suffixes."""
    domains = list(FALLBACK_DOMAINS)
    for partition in partitions():
        domains += _suffixes(partition)
    return tuple(dict.fromkeys(domains))


def _suffixes(partition: dict) -> list[str]:
    """A partition's dnsSuffix and dualStackDnsSuffix, lowercase, without dots at the ends."""
    outputs = partition.get("outputs")
    if not isinstance(outputs, dict):
        return []
    values = [outputs.get("dnsSuffix"), outputs.get("dualStackDnsSuffix")]
    return [v.strip(".").lower() for v in values if isinstance(v, str) and v.strip(".")]


def is_aws_host(host: str) -> bool:
    """True when `host` (lowercase, no trailing dot) is an AWS domain or a subdomain of one."""
    return any(host == domain or host.endswith("." + domain) for domain in aws_domains())


@functools.cache
def aws_sample_hosts() -> tuple[str, ...]:
    """AWS S3 hostnames for profile validation: the documented samples plus, for every region
    of every partition, the regional, dualstack, FIPS and virtual-host S3 hostnames."""
    hosts = list(AWS_SAMPLE_HOSTS)
    for domain in aws_domains():
        hosts += [domain, f"s3.{domain}", f"my-bucket.s3.{domain}"]
    for partition in partitions():
        regions = partition.get("regions")
        if not isinstance(regions, dict):
            continue
        for suffix in _suffixes(partition):
            for region in regions:
                hosts += [
                    f"s3.{region}.{suffix}",
                    f"s3.dualstack.{region}.{suffix}",
                    f"s3-fips.{region}.{suffix}",
                    f"my-bucket.s3.{region}.{suffix}",
                ]
    return tuple(dict.fromkeys(hosts))
