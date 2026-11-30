"""Check the Modal token secrets' shape without printing them, and clean whitespace.

In GitHub Actions: masks the values, writes whitespace-stripped copies to $GITHUB_ENV
for later steps, and fails with a description of what looks wrong (length, the first
three characters, stray characters) — never the value itself.

Run: python scripts/check_secrets.py
"""

import os
import sys

EXPECTED = {"MODAL_TOKEN_ID": "ak-", "MODAL_TOKEN_SECRET": "as-"}


def clean(value: str) -> str:
    return value.strip()


def diagnose(name: str, raw: str, prefix: str) -> list[str]:
    value = clean(raw)
    if not value:
        return [f"{name} is empty"]
    problems = []
    if "--token" in value or value.startswith("modal "):
        problems.append(
            f"{name} looks like a whole command was pasted; keep only the {prefix}... part"
        )
    if any(q in value for q in "\"'`"):
        problems.append(f"{name} contains quote characters; remove them")
    if any(ch.isspace() for ch in value):
        problems.append(f"{name} contains a space or line break inside it")
    if not value.startswith(prefix):
        other = "as-" if prefix == "ak-" else "ak-"
        hint = ""
        if value.startswith(other):
            hint = " (looks like the ID and secret are swapped)"
        elif value.startswith(("wk-", "ws-")):
            hint = (
                " (this is a Modal Proxy Auth Token; deploying needs an API token from"
                " Modal Settings > API Tokens)"
            )
        problems.append(
            f"{name} should start with '{prefix}' but starts with '{value[:3]}'"
            f" (length {len(value)}){hint}"
        )
    return problems


def main() -> int:
    problems: list[str] = []
    github_env = os.environ.get("GITHUB_ENV")
    for name, prefix in EXPECTED.items():
        raw = os.environ.get(name, "")
        value = clean(raw)
        if value:
            print(f"::add-mask::{value}")
        problems += diagnose(name, raw, prefix)
        if raw != value:
            print(f"{name}: stripped surrounding whitespace")
        if github_env and value and "\n" not in value:
            with open(github_env, "a") as fh:
                fh.write(f"{name}={value}\n")
        print(f"{name}: length {len(value)}, starts with '{value[:3]}'")
    for p in problems:
        print(f"::error::{p}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
