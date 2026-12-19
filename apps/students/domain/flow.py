"""A teacher's students over a stretch of days (SPEC §42). Pure: no Django.

A student is with a teacher on a day when any of their enrollments in that teacher's groups
covers the day (start inclusive, end exclusive: the end date is the first day away). Moving
between two groups of the same teacher is no change.
"""

import datetime as dt
from dataclasses import dataclass

Interval = tuple[dt.date, dt.date | None]  # [start, end); end None = still there


@dataclass(frozen=True)
class Flow:
    at_start: int  # with the teacher on the day before the window (carried over)
    added: int  # came to the teacher during the window
    left: int  # went away during the window (left, or moved to another teacher)
    at_end: int  # with the teacher on the window's last day

    # at_start + added - left == at_end, and one window's at_end is the next one's at_start.


def merge(intervals: list[Interval]) -> list[Interval]:
    """Touching or overlapping enrollments of one student become one stay."""
    far = dt.date.max
    out: list[list] = []
    for start, end in sorted(intervals, key=lambda i: i[0]):
        end = end or far
        if out and start <= out[-1][1]:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return [(s, None if e == far else e) for s, e in out]


def _covers(stay: Interval, day: dt.date) -> bool:
    return stay[0] <= day and (stay[1] is None or day < stay[1])


def flow(students: list[list[Interval]], first: dt.date, last: dt.date) -> Flow:
    """`students`: each student's enrollments with one teacher; the window is first..last."""
    before = first - dt.timedelta(days=1)
    at_start = added = left = at_end = 0
    for intervals in students:
        stays = merge(intervals)
        at_start += any(_covers(s, before) for s in stays)
        at_end += any(_covers(s, last) for s in stays)
        added += sum(first <= s[0] <= last for s in stays)
        left += sum(s[1] is not None and first <= s[1] <= last for s in stays)
    return Flow(at_start, added, left, at_end)
