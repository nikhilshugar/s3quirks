"""Regenerate the provider table in README.md from src/s3quirks/data/providers.toml.

uv run python scripts/gen_provider_table.py           # rewrite the table in README.md
uv run python scripts/gen_provider_table.py --check   # exit 1 if README.md is out of date
"""

import sys
from pathlib import Path

from s3quirks.profiles import Profile, load_profiles

README = Path(__file__).resolve().parent.parent / "README.md"
START = "<!-- providers:start -->"
END = "<!-- providers:end -->"
FALLBACK = "(fallback)"


def provider_table(profiles: list[Profile]) -> str:
    rows = [
        "| Provider | `provider=` | Detected from hostname | Addressing | Checksums | Region "
        "| Not supported | Sources | Last verified |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for p in profiles:
        sources = " ".join(f"[{n}]({url})" for n, url in enumerate(p.sources, 1))
        if p.id == "aws":
            settings = ["boto3 default"] * 3
        else:
            settings = [_addressing(p), _checksums(p), _region(p)]
        cells = [
            p.name,
            f"`{p.id}`",
            "yes" if p.endpoint_patterns else "no",
            *settings,
            ", ".join(f"`{f}`" for f in p.unsupported) or "-",
            sources or "-",
            p.last_verified.isoformat(),
        ]
        rows.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows)


def _addressing(p: Profile) -> str:
    return f"`{p.addressing_style}`" if p.addressing_style else f"auto or path {FALLBACK}"


def _checksums(p: Profile) -> str:
    request, response = p.request_checksum_calculation, p.response_checksum_validation
    fallback = f"`when_required` {FALLBACK}"
    request, response = (f"`{value}`" if value else fallback for value in (request, response))
    if request == response:
        return request
    return f"request {request}, response {response}"


def _region(p: Profile) -> str:
    if p.region_from_host:
        return "from hostname"
    if p.default_region:
        return f"`{p.default_region}`"
    return f"`us-east-1` {FALLBACK}"


def update_readme(text: str, table: str) -> str:
    """Put `table` between the provider markers in `text`."""
    before, found, rest = text.partition(START)
    _, found_end, after = rest.partition(END)
    if not found or not found_end:
        raise ValueError(f"README.md needs the {START} and {END} markers")
    return f"{before}{START}\n{table}\n{END}{after}"


def main(argv: list[str]) -> int:
    text = README.read_text(encoding="utf-8")
    updated = update_readme(text, provider_table(list(load_profiles().values())))
    if "--check" in argv:
        if updated != text:
            print("README.md provider table is out of date: run scripts/gen_provider_table.py")
            return 1
        return 0
    README.write_text(updated, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
