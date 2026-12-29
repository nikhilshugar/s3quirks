"""User journey with Django and django-storages or django-storages-s3 (see live.py)."""

import importlib.util
import urllib.request

import live
import pytest

import s3quirks

if not live.REQUIRED:
    pytest.importorskip("storages", reason="needs a django-storages dependency group")

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage.handler import StorageHandler

pytestmark = live.journey

DJANGO_STORAGES = "storages.backends.s3.S3Storage"
DJANGO_STORAGES_S3 = "storages.s3.S3Storage"
BACKEND = DJANGO_STORAGES if importlib.util.find_spec("storages.backends") else DJANGO_STORAGES_S3

if not settings.configured:
    settings.configure()


def test_upload_and_read(server):
    options = s3quirks.django_options(server.endpoint, provider=server.provider)
    entry = {"BACKEND": BACKEND, "OPTIONS": {"bucket_name": server.bucket, **options}}
    storage = StorageHandler({"default": entry})["default"]

    name = storage.save(server.prefix + "hello.txt", ContentFile(b"hi"))
    assert storage.exists(name)
    assert storage.size(name) == 2
    with storage.open(name) as file:
        assert file.read() == b"hi"
    with urllib.request.urlopen(storage.url(name), timeout=30) as response:
        assert response.read() == b"hi"
    storage.delete(name)
    assert not storage.exists(name)
