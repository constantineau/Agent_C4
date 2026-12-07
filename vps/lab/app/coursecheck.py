"""Which course positions are missing: one check for the playbook build and Deploy (#151).

`shared.race_def.course_to_marks` (shared with the boat) drops a mark with no position and an
incomplete finish, and reports them as skipped. Two more gaps pass it silently: a gate with only
one end set becomes a waypoint at that end (the route goes TO it, not through the gate), and a
course with no finish at all ends at its last mark. Both are missing positions here. A finish given
only as the last mark (type "finish", with a position) is the finish.

`refusal` is the Gameplan route's check before any weather is fetched (#370): a missing position,
one position only, or every position on one spot can't be routed, and the run said "0 hours".
"""
from __future__ import annotations

from shared import race_def


def _course(definition, course_id):
    courses = (definition or {}).get("courses") or []
    return next((c for c in courses if c.get("id") == course_id), None) or \
        (courses[0] if courses else None)


def _has(m, a, b):
    return m.get(a) is not None and m.get(b) is not None


def missing(definition, course_id=None):
    """Names of the course's missing positions, in plain words ([] when complete or no course)."""
    course = _course(definition, course_id)
    if not course:
        return []
    _marks, out, _cid = race_def.course_to_marks(definition, course_id)
    out = list(out)
    for m in course.get("marks") or []:
        if m.get("type") == "gate" and _has(m, "lat", "lon") != _has(m, "lat2", "lon2") \
                and m.get("lat") is not None:
            out.append(f"{m.get('name', 'gate')} (one end)")
    if course.get("finish") is None and not _finish_mark(course):
        out.append("Finish")
    return out


def _finish_mark(course):
    """Is the course's last mark a finish with a position? (`course_to_marks` routes to it)"""
    marks = [m for m in course.get("marks") or [] if m.get("type") != "island"]
    return bool(marks) and marks[-1].get("type") == "finish" and _has(marks[-1], "lat", "lon")


MISSING = "Missing positions: {names}. Fix them in Course & Marks."
ONE_SPOT = "The course has one position only. Add the marks in Course & Marks."
MIN_COURSE_NM = 0.05            # under ~90 m from start to finish, every mark included: one spot


def refusal(definition, course_id=None):
    """Why this course can't be routed, in plain words, or None. A course with no position at
    all is left to the route run (its own note, "No mark positions yet")."""
    marks, _skip, _cid = race_def.course_to_marks(definition, course_id)
    pts = [(la, lo) for _s, _n, la, lo in marks if la is not None and lo is not None]
    if not pts:
        return None
    gone = missing(definition, course_id)
    if gone:
        return MISSING.format(names=", ".join(gone))
    from .optimizer import _hav_nm
    length = sum(_hav_nm(*a, *b) for a, b in zip(pts, pts[1:]))
    if len(pts) < 2 or length < MIN_COURSE_NM:
        return ONE_SPOT
    return None
