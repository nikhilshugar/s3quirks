"""Configure boto3 correctly for S3-compatible providers and explain their errors."""

from s3quirks.detect import detect
from s3quirks.explain import explain, install
from s3quirks.factory import client, config_for
from s3quirks.integrations import django_options, s3fs_options
from s3quirks.profiles import Profile

__version__ = "0.1.0"

__all__ = [
    "Profile",
    "__version__",
    "client",
    "config_for",
    "detect",
    "django_options",
    "explain",
    "install",
    "s3fs_options",
]
