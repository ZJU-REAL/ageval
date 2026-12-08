"""Describe lock changes without deciding whether two configurations are equivalent."""

from __future__ import annotations

import json
from collections.abc import Mapping
from copy import deepcopy


def lock_diff(
    old_lock: Mapping[str, object], new_lock: Mapping[str, object]
) -> list[dict[str, object]]:
    changes: list[dict[str, object]] = []

    def compare(before: object, after: object, path: str) -> None:
        if isinstance(before, dict) and isinstance(after, dict):
            for key in sorted(before.keys() | after.keys()):
                if not path and key == "digest":
                    continue
                pointer = f"{path}/{key.replace('~', '~0').replace('/', '~1')}"
                if key not in before:
                    changes.append({"op": "add", "path": pointer, "after": deepcopy(after[key])})
                elif key not in after:
                    changes.append(
                        {"op": "remove", "path": pointer, "before": deepcopy(before[key])}
                    )
                else:
                    compare(before[key], after[key], pointer)
        elif json.dumps(before, sort_keys=True) != json.dumps(after, sort_keys=True):
            changes.append(
                {
                    "op": "replace",
                    "path": path,
                    "before": deepcopy(before),
                    "after": deepcopy(after),
                }
            )

    compare(dict(old_lock), dict(new_lock), "")
    return changes
