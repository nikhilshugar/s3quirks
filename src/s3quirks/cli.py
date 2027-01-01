"""The `s3quirks` command.

Credentials are never accepted as options: anything that needs them uses the normal boto3
credential chain. Endpoint URLs with a username or password are rejected, and endpoint URLs
are never printed, only their hostname. The exception is `aws-profile`, whose output needs the
URL: it accepts only a scheme, a host, a port and a path. Pasted error messages, and error
messages from botocore (which can contain the URL), are never printed either. Usage errors name
the problem without repeating what was typed.
"""

import argparse
import json
import re
import sys
import textwrap

from s3quirks import __version__, probe
from s3quirks.aws_profile import LEFT_OUT, check_input, profile_block
from s3quirks.detect import InputError, is_disabled, parse_endpoint, provider_ids
from s3quirks.explain import NOTE_PREFIX, explain, parse_error
from s3quirks.factory import CHECKSUM_SETTINGS, Settings, resolve, warn_if_insecure
from s3quirks.profiles import VALUE_FIELDS, Profile, load_profiles

SETTING_NAMES = ("region", "addressing_style", *CHECKSUM_SETTINGS, "signature_version")


class BadInput(Exception):
    """Input the command can't work with. Exit code 2."""


class Parser(argparse.ArgumentParser):
    """An ArgumentParser whose errors never repeat what the user typed (S3).

    A mistyped command can hold a secret ("--secret-key VALUE", "https://KEY:SECRET@host"), and
    most argparse messages repeat it. Subcommands use this class too.
    """

    def error(self, message: str):
        super().error(self._safe_message(message))

    def _safe_message(self, message: str) -> str:
        # Keep only wording that is known to hold nothing but our own names and choices. Any other
        # message, such as a new one in a later Python version, becomes a general one.
        if message.startswith("the following arguments are required: "):
            return message
        if message.startswith("unrecognized arguments: "):
            return "unrecognized arguments (not shown: they can contain a secret)"
        if message.startswith("ambiguous option: "):
            return "ambiguous option: write its full name"
        match = re.match(r"argument (\S+): (.*)", message, re.DOTALL)
        if match:
            name, problem = match.groups()
            if problem == "expected one argument":
                return message
            if problem.startswith("ignored explicit argument "):
                return f"argument {name}: doesn't take a value"
            if problem.startswith("invalid choice: "):
                return f"argument {name}: invalid choice (choose from {self._choices(name)})"
        return "invalid arguments"

    def _choices(self, name: str) -> str:
        for action in self._actions:
            if action.choices and (name in action.option_strings or name == action.metavar):
                return ", ".join(action.choices)
        return "the values in --help"


def build_parser() -> argparse.ArgumentParser:
    parser = Parser(
        prog="s3quirks",
        description="Configure boto3 for S3-compatible providers and explain their errors.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="command")
    providers = [*provider_ids(), "custom"]

    detect = commands.add_parser(
        "detect", help="show the provider profile and settings for an endpoint"
    )
    detect.add_argument("endpoint_url", help="e.g. https://s3.us-west-004.backblazeb2.com")
    detect.add_argument(
        "--provider", choices=providers, help="force a profile (for custom domains)"
    )
    detect.add_argument(
        "--sources",
        action="store_true",
        help="show the docs page and last_verified date behind every value from the profile",
    )
    add_json_option(detect)
    detect.set_defaults(run=run_detect)

    profiles = commands.add_parser("profiles", help="list the bundled provider profiles")
    add_json_option(profiles)
    profiles.set_defaults(run=run_profiles)

    explain_cmd = commands.add_parser(
        "explain", help="explain a pasted S3 error message ('-' reads it from stdin)"
    )
    explain_cmd.add_argument("error_text", help="the error text, or - to read stdin")
    explain_cmd.add_argument(
        "--endpoint", metavar="URL", help="the endpoint_url the failing client used"
    )
    explain_cmd.add_argument(
        "--provider", choices=providers, help="force a profile (for custom domains)"
    )
    add_json_option(explain_cmd)
    explain_cmd.set_defaults(run=run_explain)

    aws_profile = commands.add_parser(
        "aws-profile",
        help="print a ~/.aws/config profile for the AWS CLI and other AWS SDKs",
        description=(
            "Print a profile block to paste into ~/.aws/config. Nothing is written and no "
            "credentials are printed. The output depends only on these arguments, not on AWS_* "
            "env vars or your own ~/.aws/config."
        ),
    )
    aws_profile.add_argument("endpoint_url", help="e.g. https://s3.us-west-004.backblazeb2.com")
    aws_profile.add_argument("--name", metavar="NAME", required=True, help="name for the profile")
    aws_profile.add_argument(
        "--provider", choices=providers, help="force a profile (for custom domains)"
    )
    aws_profile.add_argument("--region", metavar="R", help="region to sign requests for")
    add_json_option(aws_profile)
    aws_profile.set_defaults(run=run_aws_profile)

    probe_cmd = commands.add_parser(
        "probe",
        help="check a live endpoint with your boto3 credentials",
        description=(
            "Check how a live endpoint behaves, using credentials from the normal boto3 chain "
            "(env vars, ~/.aws files, ...). Uses an existing bucket, writes only under a new "
            "s3quirks-probe-<random>/ prefix and deletes everything it wrote. "
            "Exit code 1 when a check fails."
        ),
    )
    probe_cmd.add_argument("--endpoint", metavar="URL", required=True, help="the endpoint_url")
    probe_cmd.add_argument("--bucket", metavar="NAME", required=True, help="an existing bucket")
    probe_cmd.add_argument("--region", metavar="R", help="region to sign requests for")
    probe_cmd.add_argument(
        "--multipart",
        action="store_true",
        help="also test a 2-part multipart upload (uploads 5 MiB + 1 byte)",
    )
    add_json_option(probe_cmd)
    probe_cmd.set_defaults(run=run_probe)
    return parser


def add_json_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="print JSON")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    try:
        return args.run(args) or 0
    except (BadInput, InputError) as e:  # our own messages, which never contain the URL
        print(f"s3quirks {args.command}: error: {e}", file=sys.stderr)
        return 2
    except Exception as e:
        # Messages from botocore and other libraries can contain the endpoint URL (for example
        # "Invalid endpoint: <URL>"), so only a safe description is printed, never the message.
        print(
            f"s3quirks {args.command}: error: {probe.describe_error(e)} "
            "(details not shown: they can contain the endpoint URL)",
            file=sys.stderr,
        )
        return 2 if isinstance(e, ValueError) else 1


# --- detect ---


def run_detect(args) -> None:
    host, _ = parse_endpoint(args.endpoint_url)
    settings = resolve(args.endpoint_url, provider=args.provider)
    result = {
        "endpoint_host": host,
        "provider": profile_dict(settings.profile) if settings.profile else None,
        "changes_nothing": settings.changes_nothing,
        "settings": settings_dict(settings),
    }
    if args.sources:
        result["profile_values"] = profile_values(settings.profile)
    if args.json:
        print_json(result)
        return

    profile = settings.profile
    print(f"Endpoint host:  {host}")
    print(f"Provider:       {f'{profile.name} ({profile.id})' if profile else '-'}")
    if settings.changes_nothing:
        if profile is None:  # only the kill switch gives no profile for an endpoint
            print("S3QUIRKS_DISABLE=1 is set, so s3quirks changes nothing.")
        else:
            print("s3quirks changes nothing for AWS endpoints: boto3's defaults apply.")
    else:
        print("Settings:")
        width = max(len(name) for name in result["settings"])
        for name, setting in result["settings"].items():
            print(f"  {name:<{width}}  {setting['value']:<14}  ({setting['source']})")
    if profile is None:
        return
    print(f"Unsupported:    {', '.join(profile.unsupported) or '-'}")
    if profile.last_verified:
        print(f"Last verified:  {profile.last_verified.isoformat()}")
    if profile.notes:
        print("Notes:")
        print(textwrap.fill(profile.notes, width=88, initial_indent="  ", subsequent_indent="  "))
    if args.sources:
        print_profile_values(result["profile_values"])
    elif profile.sources:
        print("Sources:")
        for url in profile.sources:
            print(f"  {url}")


def profile_values(profile: Profile | None) -> dict:
    """Every value the bundled profile sets, with its docs pages and last_verified date."""
    if profile is None or profile.last_verified is None:  # nothing, or the generic fallback
        return {}
    values = {name: getattr(profile, name) for name in VALUE_FIELDS}
    return {
        name: {
            "value": list(value) if isinstance(value, tuple) else value,
            "sources": list(profile.value_sources.get(name, ())),
            "last_verified": profile.last_verified.isoformat(),
        }
        for name, value in values.items()
        if value
    }


def print_profile_values(values: dict) -> None:
    if not values:
        print("Values from the profile: none (the generic fallback has no docs to cite)")
        return
    print("Values from the profile:")
    for name, entry in values.items():
        value = entry["value"]
        print(f"  {name} = {', '.join(value) if isinstance(value, list) else value}")
        for url in entry["sources"]:
            print(f"    {url} (last verified {entry['last_verified']})")


# --- profiles ---


def run_profiles(args) -> None:
    profiles = list(load_profiles().values())
    if args.json:
        print_json([profile_dict(profile) for profile in profiles])
        return
    id_width = max(len(p.id) for p in profiles)
    name_width = max(len(p.name) for p in profiles)
    print(f"{'ID':<{id_width}}  {'NAME':<{name_width}}  LAST VERIFIED")
    for p in profiles:
        print(f"{p.id:<{id_width}}  {p.name:<{name_width}}  {p.last_verified.isoformat()}")


# --- explain ---


def run_explain(args) -> None:
    text = sys.stdin.read() if args.error_text == "-" else args.error_text
    exc = parse_error(text)
    if exc is None:
        raise BadInput(
            "no S3 error found in the text; paste the line starting 'An error occurred (...)', "
            "a 'Could not connect to the endpoint URL' line, or an <Error> XML body"
        )
    hint = explain(exc, endpoint_url=args.endpoint, provider=args.provider)
    code = getattr(exc, "response", {}).get("Error", {}).get("Code")
    operation = getattr(exc, "operation_name", None)
    if args.json:
        print_json({"error_code": code, "operation": operation, "hint": hint})
        return

    if code:
        print(f"Error: {code}" + (f" ({operation})" if operation else ""))
    else:
        print("Error: could not connect to the endpoint")
    if hint:
        for line in hint.splitlines():
            print(NOTE_PREFIX + line)
        return
    print("No known cause for this error.")
    if args.endpoint is None and args.provider is None:
        print(
            "Tip: pass --endpoint (and --provider for a custom domain) so the rules that "
            "depend on the provider can run."
        )


# --- aws-profile ---


def run_aws_profile(args) -> None:
    check_input(args.endpoint_url, args.name, args.region)
    if not is_disabled():
        warn_if_insecure(args.endpoint_url)
    settings = resolve(
        args.endpoint_url,
        provider=args.provider,
        region_name=args.region,
        use_environment=False,
    )
    profile = settings.profile
    block = None
    if not settings.changes_nothing:
        block = profile_block(args.endpoint_url, args.name, settings)
    if args.json:
        print_json(
            {
                "endpoint_host": parse_endpoint(args.endpoint_url)[0],
                "provider": profile_dict(profile) if profile else None,
                "changes_nothing": settings.changes_nothing,
                "name": args.name,
                "settings": settings_dict(settings),
                "left_out": [name for name in LEFT_OUT if name in settings.sources],
                "warning": profile.checksum_warning if profile else None,
                "config": block,
            }
        )
    elif block:
        print(block)
    # Comments, so that the output is harmless if it is redirected into a config file.
    elif profile is None:  # only the kill switch gives no profile for an endpoint
        print("# S3QUIRKS_DISABLE=1 is set, so s3quirks changes nothing.")
    else:
        print("# AWS endpoint: there is nothing to change. The AWS defaults are right.")


# --- probe ---


def run_probe(args) -> int:
    report = probe.run_probe(
        args.endpoint, args.bucket, region=args.region, multipart=args.multipart
    )
    if args.json:
        print_json(report.to_dict())
        return 1 if report.failed else 0

    print(f"Endpoint host:  {report.endpoint_host}")
    print(f"Provider:       {report.provider_name} ({report.provider_id})")
    print(f"Bucket:         {report.bucket}")
    print(f"Region:         {report.region or '(boto3 default)'}")
    print(f"Test prefix:    {report.prefix}")
    print()
    name_width = max(len(check.name) for check in report.checks)
    print(f"#  {'CHECK':<{name_width}}  RESULT  DETAILS")
    for check in report.checks:
        print(f"{check.number}  {check.name:<{name_width}}  {check.status:<6}  {check.detail}")
    print()
    if report.cleanup_errors:
        print("Cleanup problems (delete these yourself):")
        for error in report.cleanup_errors:
            print(f"  {error}")
    else:
        print(f"Cleanup: deleted {report.deleted} test object(s).")

    if report.is_aws:
        print("s3quirks changes nothing for AWS endpoints, so there is no config to suggest.")
    elif not report.has_suggestion:
        print("No suggested settings: the checks that decide them did not run.")
    else:
        print()
        print("Suggested boto3 config:")
        print(textwrap.indent(report.config_snippet(), "    "))
        print()
        print("Profile block for providers.toml (back every value with official docs):")
        print(textwrap.indent(report.toml_block(), "    "))
    return 1 if report.failed else 0


# --- helpers ---


def settings_dict(settings: Settings) -> dict:
    """Every setting with its value and where it came from. Empty when nothing is changed."""
    return {
        name: {"value": getattr(settings, name), "source": settings.sources[name]}
        for name in SETTING_NAMES
        if name in settings.sources
    }


def profile_dict(profile: Profile) -> dict:
    return {
        "id": profile.id,
        "name": profile.name,
        "last_verified": profile.last_verified.isoformat() if profile.last_verified else None,
        "unsupported": list(profile.unsupported),
        "notes": profile.notes,
        "sources": list(profile.sources),
    }


def print_json(data) -> None:
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    raise SystemExit(main())
