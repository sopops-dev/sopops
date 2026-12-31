"""Load dev/test secrets directly from AWS Secrets Manager into process memory.

Never prints secret values and never writes `.env` files to disk. Set `AWS_PROFILE`,
`AWS_REGION`, `SOPOPS_VOICE_TEST_SECRET`, and optionally `SOPOPS_AWS_ACCOUNT_ID` to lock
reads to a specific AWS account.
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import Iterable

ALLOWED_ACCOUNT = os.environ.get("SOPOPS_AWS_ACCOUNT_ID", "")
DEFAULT_PROFILE = os.environ.get("AWS_PROFILE", "")
DEFAULT_REGION = os.environ.get("AWS_REGION", "us-east-1")
DEFAULT_SECRET = os.environ.get("SOPOPS_VOICE_TEST_SECRET", "sopops/dev/voice-tests")


def load_voice_test_secrets(
    *,
    profile: str = DEFAULT_PROFILE,
    region: str = DEFAULT_REGION,
    secret_id: str = DEFAULT_SECRET,
    expected_account: str = ALLOWED_ACCOUNT,
    required: Iterable[str] = (),
) -> dict[str, str]:
    """Optionally verify the AWS account and return the JSON secret's key/value pairs in memory."""
    base = ["aws", *(["--profile", profile] if profile else [])]
    if expected_account:
        ident = json.loads(
            subprocess.check_output(
                [*base, "sts", "get-caller-identity", "--output", "json"],
                text=True,
            )
        )
        if ident.get("Account") != expected_account:
            raise RuntimeError(f"refusing AWS account {ident.get('Account')}; expected {expected_account}")
    raw = subprocess.check_output(
        [
            *base,
            "--region",
            region,
            "secretsmanager",
            "get-secret-value",
            "--secret-id",
            secret_id,
            "--query",
            "SecretString",
            "--output",
            "text",
        ],
        text=True,
    )
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise RuntimeError(f"secret {secret_id} is not a JSON object")
    out = {str(k): str(v).strip() for k, v in data.items() if isinstance(v, str) and v.strip()}
    missing = [k for k in required if k not in out]
    if missing:
        raise RuntimeError(f"secret {secret_id} is missing required keys: {', '.join(missing)}")
    return out


def inject_into_env(**kwargs) -> list[str]:
    """Populate `os.environ` in memory and return only the key names loaded."""
    secrets = load_voice_test_secrets(**kwargs)
    for k, v in secrets.items():
        os.environ[k] = v
    return sorted(secrets)
