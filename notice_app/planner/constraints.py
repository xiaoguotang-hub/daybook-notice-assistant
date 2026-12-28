"""Shared, read-only constraint diagnostics.

Only the handful of facts that need identical explanation wording live here;
the verifier deliberately recomputes schedule validity from scratch.
"""
from __future__ import annotations

from typing import Any

from . import timeutil as tm


def locked_conflicts(busy: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """List every overlapping pair of fixed/locked intervals, without merging."""
    conflicts: list[dict[str, Any]] = []
    ordered = sorted(busy, key=lambda b: (b["start"], b["id"]))
    for index, left in enumerate(ordered):
        for right in ordered[index + 1 :]:
            if right["start"] >= left["end"]:
                continue
            overlap = tm.overlap_minutes(left["start"], left["end"], right["start"], right["end"])
            if overlap <= 0:
                continue
            conflicts.append(
                {
                    "kind": "locked_overlap",
                    "title": f"「{left['title']}」与「{right['title']}」相撞",
                    "a_id": left["id"],
                    "a_title": left["title"],
                    "b_id": right["id"],
                    "b_title": right["title"],
                    "blocking_ids": [left["id"], right["id"]],
                    "overlap_minutes": overlap,
                    "overlap_start": tm.iso_text(max(left["start"], right["start"])),
                    "overlap_end": tm.iso_text(min(left["end"], right["end"])),
                    "message": (
                        f"「{left['title']}」与「{right['title']}」重叠 {overlap} 分钟"
                        "（固定/锁定安排不能悄悄合并成无冲突）。"
                    ),
                }
            )
    return conflicts


def busy_grid_mask(busy: list[dict[str, Any]], grid: int) -> set[int]:
    """Return grid-cell start minutes conservatively intersected by any busy interval."""
    cells: set[int] = set()
    for item in busy:
        first = tm.floor_grid(item["start"], grid)
        cursor = first
        while cursor < item["end"]:
            if cursor + grid > item["start"]:
                cells.add(cursor)
            cursor += grid
    return cells
