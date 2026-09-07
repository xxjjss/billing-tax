"""A drop-in config loader that reads config.yaml next to this module.

Other Python projects can copy this module together with config.yaml.template
into their own project and start reading configuration immediately:

    from config_loader import get_config

    cfg = get_config()
    app_folder = cfg["app-folder"]       # /Users/me/billing-tax (already ~-expanded)
    bin_folder = cfg["bin-folder"]       # /Users/me/billing-tax/bin ({app-folder} resolved)
    log_dir    = cfg["logging"]["dir"]   # nested section -> dict

A plain YAML-subset is parsed (no deps): flat ``key: value`` lines, ``#``
comments, indented blocks turning into nested dicts, quoted values, and
``{other-key}`` interpolation that resolves against previously defined keys.

Resolution order:
  1. if config.yaml does not exist next to this module, it is generated from
     config.yaml.template (a fresh checkout gets a working config for free);
  2. if neither exists, get_config() raises FileNotFoundError.

``~`` in values is expanded to the user home directory so consumers can use
paths without a second os.path.expanduser call.
"""

import os
import re
from pathlib import Path

_MODULE_DIR = Path(__file__).resolve().parent
_TEMPLATE_NAME = "config.yaml.template"
_CONFIG_NAME = "config.yaml"

_INTERPOLATION = re.compile(r"\{([\w.-]+)\}")


def config_file() -> Path:
    """Return the path of the config.yaml for this module (may not exist yet)."""
    return _MODULE_DIR / _CONFIG_NAME


def _parse_yaml(path):
    """Minimal YAML-subset parser with nested mappings and mapping lists."""
    root = {"": {}}  # sentinel level for the top-level mapping
    stack = [(-1, root[""])]
    lines = list(open(path, "r", encoding="utf-8"))

    for index, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue

        indent = len(raw) - len(raw.lstrip(" "))

        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        scope = stack[-1][1]

        if stripped.startswith("- "):
            if not isinstance(scope, list):
                continue
            item = {}
            scope.append(item)
            stack.append((indent, item))
            scope = item
            stripped = stripped[2:].strip()
        if ":" not in stripped:
            continue

        key, _, value = stripped.partition(":")
        key = key.strip()
        value = value.split("#", 1)[0].strip().strip("\"'").strip()

        if value == "":
            nested = {}
            for next_line in lines[index + 1 :]:
                next_stripped = next_line.strip()
                if not next_stripped or next_stripped.startswith("#"):
                    continue
                next_indent = len(next_line) - len(next_line.lstrip(" "))
                if next_indent > indent and next_stripped.startswith("- "):
                    nested = []
                break
            scope[key] = nested
            stack.append((indent, nested))
        else:
            scope[key] = value

    return root[""]


def _expand_home(value):
    if isinstance(value, dict):
        return {k: _expand_home(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_home(item) for item in value]
    if isinstance(value, str) and (value == "~" or value.startswith("~/")):
        return str(Path(value).expanduser())
    return value


def _interpolate(value, cfg):
    """Resolve {key} references against the parsed config (top-level and dotted)."""

    def resolve(match):
        ref = match.group(1)
        target = cfg
        for part in ref.split("."):
            if not isinstance(target, dict) or part not in target:
                raise ValueError(f"config key {ref!r} not set")
            target = target[part]
        return target if isinstance(target, str) else str(target)

    if isinstance(value, dict):
        return {k: _interpolate(v, cfg) for k, v in value.items()}
    if isinstance(value, list):
        return [_interpolate(item, cfg) for item in value]
    if isinstance(value, str) and _INTERPOLATION.search(value):
        return _INTERPOLATION.sub(resolve, value)
    return value


def write_default_config() -> Path:
    """Generate config.yaml from config.yaml.template (overwrites if present)."""
    template = _MODULE_DIR / _TEMPLATE_NAME
    config = config_file()
    if not template.is_file():
        raise FileNotFoundError(
            f"{template} not found - copy config.yaml.template into {_MODULE_DIR}"
        )
    config.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    return config


def get_config():
    """Return config.yaml settings as a dict, generating the file on first use.

    Values are ~-expanded and {key} references are resolved. Nested sections
    (e.g. ``logging:``) become nested dicts.
    """
    config = config_file()
    if not config.is_file():
        try:
            write_default_config()
        except FileNotFoundError:
            raise FileNotFoundError(
                f"neither {config} nor {_MODULE_DIR / _TEMPLATE_NAME} exists; "
                "add a config.yaml.template (see config.yaml.template in this repo)"
            ) from None

    parsed = _expand_home(_parse_yaml(config))
    active = dict(parsed)
    while True:
        expanded = _interpolate(active, active)
        if expanded == active:
            return expanded
        active = expanded


__all__ = ["get_config", "config_file", "write_default_config"]