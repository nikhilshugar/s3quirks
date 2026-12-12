"""AWS S3 hostnames for every partition, read straight from botocore's partitions.json.

Read here directly, not through s3quirks.aws, so the tests don't trust the code they test.
"""

import json
from pathlib import Path

import botocore

PARTITIONS = json.loads(
    (Path(botocore.__file__).parent / "data" / "partitions.json").read_text(encoding="utf-8")
)["partitions"]


def partition_s3_hosts(partition: dict) -> list[str]:
    """The regional and dualstack S3 hostnames of every region in a partition."""
    outputs = partition["outputs"]
    hosts = []
    for region in partition["regions"]:
        hosts += [
            f"s3.{region}.{outputs['dnsSuffix']}",
            f"s3.dualstack.{region}.{outputs['dnsSuffix']}",
            f"s3.{region}.{outputs['dualStackDnsSuffix']}",
        ]
    return hosts
