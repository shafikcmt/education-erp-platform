"""Simple seat plans (Phase 9 M8; ADR-088 Q7): pure allocation, no database or clock.

Candidates are ordered by class and roll. With ``mix`` they are dealt one class at a time, so
neighbours usually sit different papers. Rooms are filled in the order given, up to their
capacity, and seats are numbered from 1 in each room.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any


class SeatingError(ValueError):
    """The plan cannot be made (no rooms, a room without capacity, or too few seats)."""


@dataclass(frozen=True)
class Candidate:
    student: str
    group: str  # the class or section the candidate belongs to
    roll: str
    name: str


@dataclass(frozen=True)
class Room:
    id: str
    name: str
    capacity: int | None


def _order(c: Candidate) -> tuple[str, int, str, str, str]:
    number = int(c.roll) if c.roll.isdigit() else 10**9
    return (c.group, number, c.roll, c.name, c.student)


def arrange(candidates: Sequence[Candidate], mix: bool) -> list[Candidate]:
    ordered = sorted(candidates, key=_order)
    if not mix:
        return ordered
    queues: dict[str, list[Candidate]] = {}
    for c in ordered:
        queues.setdefault(c.group, []).append(c)
    out: list[Candidate] = []
    index = 0
    while len(out) < len(ordered):
        out.extend(q[index] for _, q in sorted(queues.items()) if index < len(q))
        index += 1
    return out


def allocate(
    candidates: Sequence[Candidate], rooms: Sequence[Room], *, mix: bool = False
) -> list[dict[str, Any]]:
    """``[{"room": Room, "seats": [(seat number, Candidate), ...]}, ...]`` for the rooms used."""
    if not rooms:
        raise SeatingError("Choose at least one room.")
    if len({r.id for r in rooms}) != len(rooms):
        raise SeatingError("A room is listed twice.")
    unsized = [r.name for r in rooms if not r.capacity]
    if unsized:
        raise SeatingError(f"Give these rooms a capacity first: {', '.join(unsized)}.")
    ordered = arrange(candidates, mix)
    seats = sum(r.capacity or 0 for r in rooms)
    if len(ordered) > seats:
        raise SeatingError(f"{len(ordered)} candidates need seats; the rooms have {seats}.")
    out: list[dict[str, Any]] = []
    start = 0
    for room in rooms:
        chunk = ordered[start : start + (room.capacity or 0)]
        if not chunk:
            break
        out.append({"room": room, "seats": list(enumerate(chunk, start=1))})
        start += len(chunk)
    return out
