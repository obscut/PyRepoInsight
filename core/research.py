"""Pure contracts for the V3 research baseline. No ORM or network access."""
import re
from dataclasses import dataclass
from datetime import date
from statistics import median


@dataclass(frozen=True)
class Cohort:
    repository: str
    run_id: int
    start: date
    end: date
    protocol: str
    state: str
    complete: bool
    total: int
    confirmed: int


def compare(runs):
    """One row per repository. Denominator is all eligible landed commits."""
    runs = list(runs)
    if len(runs) < 2:
        raise ValueError("need two repositories")
    identities, ids, result = set(), set(), []
    first = runs[0]
    for r in runs:
        if not re.fullmatch(r"[a-z0-9-]+/[a-z0-9_.-]+", r.repository):
            raise ValueError("canonical slug required")
        if type(r.run_id) is not int or r.run_id <= 0 or r.run_id in ids or r.repository in identities:
            raise ValueError("duplicate repository or invalid run id")
        ids.add(r.run_id)
        identities.add(r.repository)
        if r.state != "SUCCESS" or r.complete is not True:
            raise ValueError("incomplete history")
        if type(r.start) is not date or type(r.end) is not date or r.start >= r.end:
            raise ValueError("invalid window")
        if not re.fullmatch("[a-f0-9]{64}", r.protocol) or (
            r.start, r.end, r.protocol
        ) != (first.start, first.end, first.protocol):
            raise ValueError("incompatible protocol or window")
        if any(type(n) is not int for n in (r.total, r.confirmed)) or not 0 <= r.confirmed <= r.total:
            raise ValueError("invalid counts")
        result.append(dict(repository=r.repository, run_id=r.run_id,
                           total=r.total, confirmed=r.confirmed,
                           per_100=100 * r.confirmed / r.total if r.total else None))
    return result


def describe(samples):
    for kind in ("bug", "feature"):
        group = [cc for c, cc in samples if c.kind == kind and c.link.grade == "B"]
        valid = [cc for cc in group if cc is not None]
        yield kind, len(group), len(valid), median(valid) if valid else None
