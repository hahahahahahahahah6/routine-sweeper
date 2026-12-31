"""Configuration for routine-sweeper.

Defaults live in ``~/.claude/routine-sweeper.json``; every CLI flag overrides
the file. The file is never written by the tool -- create it yourself if you
want machine-wide defaults.
"""

import json
import math
import os

DEFAULTS = {
    "keep": 10,                  # newest runs kept per routine
    "older_than_days": None,     # additionally require this age for deletion
    "include_engaged": False,    # also sweep runs a human replied in
    "live_window_minutes": 15,   # runs active this recently are never touched
    "whitelist": [],             # routine names / session ids / fnmatch patterns
}


def validate(data, path="policy"):
    if not isinstance(data, dict):
        raise ValueError("%s: expected a JSON object" % path)
    for key, value in data.items():
        if key not in DEFAULTS:
            raise ValueError("%s: unknown key %s" % (path, key))
        if key == "keep":
            valid = isinstance(value, int) and not isinstance(value, bool) and value >= 0
        elif key in ("older_than_days", "live_window_minutes"):
            valid = (value is None and key == "older_than_days") or (
                isinstance(value, (int, float)) and not isinstance(value, bool)
                and value >= 0 and math.isfinite(value))
        elif key == "include_engaged":
            valid = isinstance(value, bool)
        else:
            valid = isinstance(value, (list, tuple)) and all(isinstance(x, str) for x in value)
        if not valid:
            raise ValueError("%s: invalid value for %s" % (path, key))


def load(claude_dir=None):
    cfg = dict(DEFAULTS)
    cfg["whitelist"] = []
    path = os.path.join(claude_dir or os.path.join(os.path.expanduser("~"), ".claude"),
                        "routine-sweeper.json")
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return cfg
    except (OSError, ValueError) as exc:
        raise ValueError("%s: %s" % (path, exc)) from exc
    validate(data, path)
    if "whitelist" in data and not isinstance(data["whitelist"], list):
        raise ValueError("%s: invalid value for whitelist" % path)
    cfg.update(data)
    return cfg
