"""Pure desired-vs-observed configuration diff.

No I/O here on purpose: the whole drift policy (what counts as a change,
which paths are volatile, which paths are critical) is unit-testable
without a database or HTTP layer.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
from dataclasses import dataclass
from typing import Any

MISSING = object()


@dataclass(frozen=True)
class Drift:
    path: str
    change_type: str  # added | removed | changed
    desired_value: Any
    observed_value: Any
    severity: str  # critical | warning | info


def canonical_fingerprint(config: dict) -> str:
    """Stable hash of a config, independent of key order."""
    payload = json.dumps(config, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def _matches(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def _severity(path: str, change_type: str, critical_paths: list[str]) -> str:
    if _matches(path, critical_paths):
        return "critical"
    if change_type == "added":
        return "info"
    return "warning"


def diff_configs(
    desired: dict,
    observed: dict,
    ignore_paths: list[str] | None = None,
    critical_paths: list[str] | None = None,
) -> list[Drift]:
    """Compare two JSON-like configs and return one Drift per differing leaf.

    Rules:
    - dicts are compared recursively, path segments joined with ``.``;
    - any other value (including lists) is compared as a whole, so a list
      reordering is a change unless the path is ignored;
    - a subtree present on only one side is a single added/removed drift at
      the subtree root, not one drift per leaf inside it;
    - ``ignore_paths``/``critical_paths`` are fnmatch patterns over the
      dotted path (e.g. ``tags.*`` or ``network.ingress``). An ignored
      subtree is skipped entirely.
    """
    ignore = ignore_paths or []
    critical = critical_paths or []
    drifts: list[Drift] = []

    def walk(path: str, want: Any, got: Any) -> None:
        if path and _matches(path, ignore):
            return
        if isinstance(want, dict) and isinstance(got, dict):
            for key in sorted(set(want) | set(got)):
                child = f"{path}.{key}" if path else key
                walk(child, want.get(key, MISSING), got.get(key, MISSING))
            return
        if want is MISSING:
            drifts.append(
                Drift(path, "added", None, got, _severity(path, "added", critical))
            )
        elif got is MISSING:
            drifts.append(
                Drift(path, "removed", want, None, _severity(path, "removed", critical))
            )
        elif want != got or type(want) is not type(got):
            drifts.append(
                Drift(path, "changed", want, got, _severity(path, "changed", critical))
            )

    walk("", desired, observed)
    return drifts
