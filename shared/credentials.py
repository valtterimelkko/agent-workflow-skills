#!/usr/bin/env python3
"""Shared credential loading module for skills.

Hierarchical loading strategy:
1. Environment variables (highest priority)
2. An optional per-skill config file passed as `config_file` (e.g.
   ``~/.config/video-deep-understanding/.env``), read before the shell fallback
3. ~/.bashrc export lines (fallback)
"""

import os
from pathlib import Path
from typing import Optional


class CredentialNotFound(Exception):
    """Raised when a credential cannot be found in any source."""
    pass


def _clean_env_value(raw_value: str) -> Optional[str]:
    """Return a config value, stripping quotes, an inline comment and whitespace."""
    value = raw_value.strip()
    if not value:
        return None
    if value[0] in ('"', "'"):
        end = value.find(value[0], 1)
        value = value[1:end] if end != -1 else value[1:]
    else:
        # Unquoted values: an unescaped " #" starts a shell-style comment.
        value = value.split(' #', 1)[0].strip()
    return value or None


def _read_env_file(config_file: Optional[Path], key: str) -> Optional[str]:
    """Read ``KEY=value`` (or ``export KEY=value``) from a per-skill .env file."""
    if config_file is None:
        return None
    try:
        with open(Path(config_file).expanduser(), 'r', encoding='utf-8') as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line or line.startswith('#'):
                    continue
                if line.startswith('export '):
                    line = line[len('export '):].strip()
                name, separator, value = line.partition('=')
                if not separator or name.strip() != key:
                    continue
                return _clean_env_value(value)
    except (OSError, UnicodeDecodeError):
        return None
    return None


def load_credential(
    env_var: str,
    bashrc_key: Optional[str] = None,
    required: bool = True,
    config_file: Optional[Path] = None
) -> Optional[str]:
    """
    Load a credential using the hierarchical loading strategy.

    Priority order:
    1. Environment variable `env_var`
    2. `config_file` (an explicit per-skill .env file), when one is given
    3. ~/.bashrc line `export <bashrc_key>=...` (defaults to env_var)

    Args:
        env_var: Name of the environment variable to check
        bashrc_key: Alternative key name in ~/.bashrc (defaults to env_var)
        required: If True, raises CredentialNotFound when not found
        config_file: Optional per-skill .env file to read before ~/.bashrc

    Returns:
        The credential value, or None if not found and not required
    """
    # 1. Environment variable
    value = os.environ.get(env_var)
    if value:
        return value

    # 2. Explicit per-skill config file
    value = _read_env_file(config_file, env_var)
    if value:
        return value

    # 3. ~/.bashrc fallback
    bashrc_key = bashrc_key or env_var
    bashrc_path = Path.home() / '.bashrc'

    try:
        with open(bashrc_path, 'r', encoding='utf-8') as f:
            for raw_line in f:
                line = raw_line.strip()
                # Must start with export and the exact key
                prefix = f"export {bashrc_key}="
                if line.startswith(prefix):
                    value = _clean_env_value(line.split('=', 1)[1])
                    if value:
                        return value
    except (FileNotFoundError, PermissionError, Exception):
        pass

    if required:
        raise CredentialNotFound(
            f"Credential '{env_var}' not found in environment, "
            f"{config_file or 'the config file'} or ~/.bashrc"
        )
    return None


def get_env_or_bashrc(var_name: str, default: Optional[str] = None) -> Optional[str]:
    """
    Get a value from environment or ~/.bashrc, never raising.

    Args:
        var_name: Name of the variable
        default: Default value if not found

    Returns:
        The value, or default if not found
    """
    try:
        return load_credential(var_name, required=False) or default
    except Exception:
        return default
