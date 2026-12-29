"""User journeys with pandas (through s3fs) and aiobotocore (see live.py)."""

import asyncio

import live
import pytest

import s3quirks

if not live.REQUIRED:
    pytest.importorskip("aiobotocore", reason="needs the aio dependency group")

import pandas as pd
from aiobotocore.session import get_session

pytestmark = live.journey


def test_pandas_csv_round_trip(server):
    options = s3quirks.s3fs_options(server.endpoint, provider=server.provider)
    url = f"s3://{server.bucket}/{server.prefix}data.csv"
    df = pd.DataFrame({"name": ["a", "b"], "value": [1, 2]})
    df.to_csv(url, index=False, storage_options=options)
    pd.testing.assert_frame_equal(pd.read_csv(url, storage_options=options), df)


def test_aiobotocore_upload_and_download(server):
    config = s3quirks.config_for(server.endpoint, provider=server.provider)
    target = {"Bucket": server.bucket, "Key": server.prefix + "hello.txt"}

    async def journey() -> bytes:
        async with get_session().create_client(
            "s3", endpoint_url=server.endpoint, config=config
        ) as s3:
            await s3.put_object(**target, Body=b"hi")
            response = await s3.get_object(**target)
            async with response["Body"] as body:
                return await body.read()

    assert asyncio.run(journey()) == b"hi"
