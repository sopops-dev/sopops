"""Interactively add or update keys in AWS Secrets Manager (`sopops/dev/voice-tests`).

Merges into the existing JSON secret without printing any secret values and without
writing any `.env` file to disk. Works identically in zsh, bash, and fish.

Usage:
    python3 examples/otel-orgs/set_aws_secret.py RETELL_API_KEY OPENAI_API_KEY
    python3 examples/otel-orgs/set_aws_secret.py DEEPGRAM_API_KEY CARTESIA_API_KEY
    python3 examples/otel-orgs/set_aws_secret.py --list
"""

from __future__ import annotations

import argparse
import getpass
import json
import subprocess
import sys

from aws_secrets import ALLOWED_ACCOUNT, DEFAULT_PROFILE, DEFAULT_REGION, DEFAULT_SECRET


def _aws(profile: str, region: str | None, *args: str) -> str:
    cmd = ["aws", *(["--profile", profile] if profile else [])]
    if region:
        cmd += ["--region", region]
    cmd += list(args)
    return subprocess.check_output(cmd, text=True)


def _check_account(profile: str) -> None:
    if not ALLOWED_ACCOUNT:
        return
    ident = json.loads(_aws(profile, None, "sts", "get-caller-identity", "--output", "json"))
    if ident.get("Account") != ALLOWED_ACCOUNT:
        sys.exit(f"Refusing AWS account {ident.get('Account')}; expected {ALLOWED_ACCOUNT}.")


def _read_existing(profile: str, region: str, secret_id: str) -> tuple[dict[str, str], bool]:
    try:
        raw = _aws(profile, region, "secretsmanager", "get-secret-value", "--secret-id", secret_id, "--query", "SecretString", "--output", "text")
        data = json.loads(raw or "{}")
        return (data if isinstance(data, dict) else {}), True
    except subprocess.CalledProcessError:
        return {}, False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("keys", nargs="*", help="Key names to add or update (e.g. RETELL_API_KEY OPENAI_API_KEY)")
    parser.add_argument("--list", action="store_true", help="List stored key names (never values)")
    parser.add_argument("--delete", metavar="KEY", help="Remove one key from the JSON secret")
    parser.add_argument("--profile", default=DEFAULT_PROFILE)
    parser.add_argument("--region", default=DEFAULT_REGION)
    parser.add_argument("--secret-id", default=DEFAULT_SECRET)
    args = parser.parse_args()

    _check_account(args.profile)
    data, exists = _read_existing(args.profile, args.region, args.secret_id)

    if args.list:
        if not data:
            print(f"{args.secret_id}: (empty or not created yet)")
        else:
            for k in sorted(data):
                print(f"- {k} ({'set' if str(data[k]).strip() else 'empty'})")
        return

    changed = False
    if args.delete:
        if args.delete in data:
            del data[args.delete]
            changed = True
            print(f"Removed {args.delete}")
        else:
            print(f"{args.delete} not present")

    names = args.keys
    if not names and not args.delete:
        raw = input("Key name to add/update (e.g. RETELL_API_KEY): ").strip()
        if raw:
            names = [raw]

    for key in names:
        status = "already set — Enter to keep" if key in data else "new"
        val = getpass.getpass(f"{key} ({status}): ").strip()
        if val:
            data[key] = val
            changed = True

    if not changed:
        print("No changes.")
        return

    payload = json.dumps(data, sort_keys=True)
    base_cmd = ["aws", *(["--profile", args.profile] if args.profile else []), "--region", args.region]
    if exists:
        subprocess.run(
            [*base_cmd, "secretsmanager", "put-secret-value",
             "--secret-id", args.secret_id, "--secret-string", payload],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    else:
        subprocess.run(
            [*base_cmd, "secretsmanager", "create-secret",
             "--name", args.secret_id, "--description", "Dev/test voice platform keys for SopOps OTEL verification",
             "--secret-string", payload],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    print(f"Saved {args.secret_id}. Keys stored: {', '.join(sorted(data))}")


if __name__ == "__main__":
    main()
