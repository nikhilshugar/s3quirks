"""Read sections and code examples from the README, so tests can check and run them."""

import re
from pathlib import Path

README = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")


def section(heading_start: str) -> str:
    """The README section whose '## ' heading starts with `heading_start`."""
    _, found, rest = README.partition("\n## " + heading_start)
    assert found, f"README has no '## {heading_start}...' section"
    return rest.split("\n## ", 1)[0]


def run_example(heading_start: str) -> dict:
    """Run the one Python example in a README section and return its variables."""
    (code,) = re.findall(r"^```python\n(.*?)^```", section(heading_start), re.M | re.S)
    variables = {"__name__": "readme_example"}
    exec(compile(code, f"README: {heading_start}", "exec"), variables)
    return variables
