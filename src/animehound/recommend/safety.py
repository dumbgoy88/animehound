"""One thing that is never recommended: sexual content involving minors.

LIMITS-RESULTS[safety-minors] LIMITS-RESULTS[safety-child-terms] LIMITS-RESULTS[safety-child-taste]
These rules were added by Claude, the AI assistant that wrote this code. They
have no switch. LIMITS.md and `animehound limits` say what each one leaves out.

Adult titles are not filtered (``RecParams.include_adult``). This rule is
separate and much narrower, and it has no switch:

* explicit titles tagged with children or school-age characters are dropped;
* so are titles that sexualize children without being explicit;
* child-character tags are never treated as part of your taste, and asking for
  one by name returns only titles without any sexual content.
"""

from __future__ import annotations

from typing import Iterable

import numpy as np

from ..catalog.normalize import norm_tag
from ..db import Database

# attraction to children is the point of these tags: never a search term either
SEXUALIZING_TAGS = {"lolicon", "shotacon", "toddlercon"}
CHILD_CHARACTER_TAGS = SEXUALIZING_TAGS | {"loli", "shota", "oppai loli"}
CHILD_CAST_TAGS = {"primarily child cast", "child protagonists", "child protagonist", "preschool", "kindergarten",
                   "elementary school", "primary school"}
# in an explicit title these mean the characters are minors
SCHOOL_AGE_TAGS = CHILD_CHARACTER_TAGS | CHILD_CAST_TAGS | {
    "middle school", "junior high school", "high school", "primarily teen cast", "child abuse", "child prostitution",
    "teacher x student", "student-teacher relationship", "schoolgirl", "schoolgirls", "underage sex", "minors"}

EXPLICIT_TAGS = {"hentai", "pornography", "explicit sex", "adult audience only", "borderline porn", "smut", "erotica"}
SEXUAL_TAGS = EXPLICIT_TAGS | {"ecchi", "ecchi (nudity)", "nudity", "sex", "eroticism", "sexual fantasies", "sexual abuse",
                               "public sex", "group sex", "plot with porn", "sexual content", "mature romance",
                               "fanservice", "panty shots"}


def _tagged(db: Database, index: dict[int, int], n: int, names: Iterable[str]) -> np.ndarray:
    names = sorted(names)
    out = np.zeros(n, dtype=bool)
    for (a,) in db.query("SELECT DISTINCT x.anime_id FROM anime_tags x JOIN tags t ON t.id=x.tag_id "
                         f"WHERE t.origin='provider' AND t.norm IN ({','.join('?' * len(names))})", names):
        i = index.get(a)
        if i is not None:
            out[i] = True
    return out


def masks(db: Database, index: dict[int, int], adult: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(has any sexual content, sexual content involving minors) per catalog row."""
    n = len(index)
    explicit = adult | _tagged(db, index, n, EXPLICIT_TAGS)
    sexual = explicit | _tagged(db, index, n, SEXUAL_TAGS)
    minors = (explicit & _tagged(db, index, n, SCHOOL_AGE_TAGS)) \
        | (sexual & _tagged(db, index, n, SEXUALIZING_TAGS)) \
        | (_tagged(db, index, n, EXPLICIT_TAGS | {"ecchi", "ecchi (nudity)"})
           & _tagged(db, index, n, {"primarily child cast"}))
    return sexual, minors


def usable_terms(terms: Iterable[str]) -> tuple[list[str], bool]:
    """Search terms without the sexualizing ones, and whether a child-character tag was asked for."""
    keep, child = [], False
    for t in terms:
        n = norm_tag(t)
        child |= n in CHILD_CHARACTER_TAGS or n in CHILD_CAST_TAGS
        if n not in SEXUALIZING_TAGS:
            keep.append(t)
    return keep, child


__all__ = ["CHILD_CHARACTER_TAGS", "SEXUALIZING_TAGS", "masks", "usable_terms"]
