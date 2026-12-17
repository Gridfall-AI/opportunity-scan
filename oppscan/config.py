"""Profile loading and API-key resolution.

Key resolution order, first hit wins:
  1. --api-key on the command line
  2. $SAM_API_KEY
  3. .env in this directory (SAM_API_KEY=...)
  4. Azure Key Vault, only when both SAM_KEYVAULT_NAME and SAM_KEYVAULT_SECRET
     are set in the environment

The key is never printed in full or written into the cache database.
"""

from __future__ import annotations

import os
import re
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROFILE = REPO_ROOT / "config" / "profile.toml"
EXAMPLE_PROFILE = REPO_ROOT / "config" / "profile.example.toml"


class ConfigError(RuntimeError):
    pass


@dataclass
class Profile:
    path: Path
    raw: dict = field(repr=False)

    def __getitem__(self, key):
        return self.raw[key]

    def get(self, key, default=None):
        return self.raw.get(key, default)

    @property
    def entity(self) -> dict:
        return self.raw.get("entity", {})

    @property
    def api(self) -> dict:
        return self.raw.get("api", {})

    @property
    def budget(self) -> dict:
        return self.raw.get("budget", {})

    @property
    def themes(self) -> list:
        return self.raw.get("themes", [])

    @property
    def disqualifiers(self) -> list:
        return self.raw.get("disqualifiers", [])

    @property
    def weights(self) -> dict:
        return self.raw.get("weights", {})

    @property
    def grants(self) -> dict:
        return self.raw.get("grants", {})


def load_profile(path: str | Path | None = None) -> Profile:
    if path:
        p = Path(path)
    elif DEFAULT_PROFILE.exists():
        p = DEFAULT_PROFILE
    else:
        p = EXAMPLE_PROFILE
    if not p.exists():
        raise ConfigError(f"profile not found: {p}")
    with p.open("rb") as fh:
        return Profile(path=p, raw=tomllib.load(fh))


def _from_dotenv() -> str | None:
    env_file = REPO_ROOT / ".env"
    if not env_file.exists():
        return None
    for line in env_file.read_text().splitlines():
        if line.strip().startswith("#") or "=" not in line:
            continue
        match = re.match(r"\s*SAM_API_KEY\s*=\s*(.*?)\s*$", line)
        if match:
            return match.group(1).strip().strip("'\"") or None
    return None


def _from_keyvault(timeout: int = 90) -> str | None:
    """Read a secret only when the caller named both the vault and the secret."""
    name = os.environ.get("SAM_KEYVAULT_NAME", "").strip()
    secret = os.environ.get("SAM_KEYVAULT_SECRET", "").strip()
    if not name or not secret:
        return None
    try:
        proc = subprocess.run(
            ["az", "keyvault", "secret", "show",
             "--vault-name", name, "--name", secret,
             "--query", "value", "-o", "tsv"],
            capture_output=True, text=True, timeout=timeout,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def resolve_api_key(explicit: str | None = None, *, allow_keyvault: bool = True) -> tuple[str | None, str]:
    """Return (key, source-label). The key is None when nothing is configured."""
    if explicit:
        return explicit, "--api-key"
    if os.environ.get("SAM_API_KEY"):
        return os.environ["SAM_API_KEY"].strip(), "$SAM_API_KEY"
    dotenv = _from_dotenv()
    if dotenv:
        return dotenv, ".env"
    if allow_keyvault:
        vault = os.environ.get("SAM_KEYVAULT_NAME", "").strip()
        secret = os.environ.get("SAM_KEYVAULT_SECRET", "").strip()
        value = _from_keyvault()
        if value:
            return value, f"keyvault:{vault}/{secret}"
    return None, "unset"


def redact(key: str | None) -> str:
    if not key:
        return "(unset)"
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:4]}…{key[-4:]} ({len(key)} chars)"
