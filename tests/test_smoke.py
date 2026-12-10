import pytest

import s3quirks
from s3quirks import cli


def test_version_is_set():
    assert s3quirks.__version__


def test_cli_version(capsys):
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--version"])
    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"s3quirks {s3quirks.__version__}"


def test_cli_no_args_prints_help(capsys):
    assert cli.main([]) == 0
    assert "usage: s3quirks" in capsys.readouterr().out
