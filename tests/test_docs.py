import importlib.util
from pathlib import Path

import pytest

from s3quirks.profiles import load_profiles

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")


def load_script():
    path = ROOT / "scripts" / "gen_provider_table.py"
    spec = importlib.util.spec_from_file_location("gen_provider_table", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def section(heading_start: str) -> str:
    """The README section whose '## ' heading starts with `heading_start`."""
    _, found, rest = README.partition("\n## " + heading_start)
    assert found, f"README has no '## {heading_start}...' section"
    return rest.split("\n## ", 1)[0]


# --- the provider table matches providers.toml ---


def test_readme_provider_table_is_up_to_date():
    script = load_script()
    table = script.provider_table(list(load_profiles().values()))
    assert script.update_readme(README, table) == README, (
        "run: uv run python scripts/gen_provider_table.py"
    )


def test_readme_table_lists_every_provider():
    table = README.split("<!-- providers:start -->")[1].split("<!-- providers:end -->")[0]
    for profile in load_profiles().values():
        assert f"| {profile.name} | `{profile.id}` |" in table
        assert profile.last_verified.isoformat() in table
        for url in profile.sources:
            assert url in table


def test_table_shows_fallbacks_and_profile_values():
    script = load_script()
    rows = script.provider_table(list(load_profiles().values())).splitlines()
    hf = next(row for row in rows if "`huggingface`" in row)
    b2 = next(row for row in rows if "`backblaze-b2`" in row)
    assert "`path`" in hf and "`when_required` |" in hf and "(fallback)" not in hf
    assert "from hostname" in b2 and "`when_required` (fallback)" in b2


def test_update_readme_needs_markers():
    with pytest.raises(ValueError, match="markers"):
        load_script().update_readme("no markers here", "| table |")


def test_check_mode_reports_a_stale_readme(monkeypatch, tmp_path, capsys):
    script = load_script()
    stale = tmp_path / "README.md"
    stale.write_text("x\n<!-- providers:start -->\nold\n<!-- providers:end -->\n", encoding="utf-8")
    monkeypatch.setattr(script, "README", stale)
    assert script.main(["--check"]) == 1
    assert "out of date" in capsys.readouterr().out
    assert script.main([]) == 0
    assert script.main(["--check"]) == 0


# --- README content required by the spec ---


def test_readme_has_quickstart_and_precedence():
    assert 's3quirks.client(endpoint_url="https://' in README
    assert "## Before and after" in README
    assert "s3quirks: This provider likely rejects the checksum headers" in README
    how = section("How it decides")
    for word in ("region_name", "AWS_REGION", "profile", "fallback", "hostname"):
        assert word in how


def test_s9_readme_says_what_changes_about_checksums():
    checksums = section("Checksums")
    assert "when_required" in checksums and "when_supported" in checksums
    assert "non-AWS" in checksums
    assert "reject" in checksums  # why
    # how to turn them back on
    assert "Config(request_checksum_calculation=" in checksums
    assert "AWS_REQUEST_CHECKSUM_CALCULATION" in checksums
    assert "AWS_RESPONSE_CHECKSUM_VALIDATION" in checksums


# --- S10 ---


def test_s10_security_policy_uses_private_reporting():
    text = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "private vulnerability reporting" in text
    assert "Report a vulnerability" in text
    assert "do not open a public issue" in text


def test_changelog_has_0_1_0():
    assert "## 0.1.0" in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
