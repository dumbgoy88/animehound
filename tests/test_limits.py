"""Nothing may limit results without a label: every marker in the code has a row in LIMITS.md and the other way round."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARK = re.compile(r"LIMITS-RESULTS\[([\w-]+)\]")


def test_every_limit_is_labelled_and_documented():
    code: dict[str, list[str]] = {}
    for path in [*(ROOT / "src").rglob("*.py"), *(ROOT / "scripts").glob("*.py")]:
        for name in MARK.findall(path.read_text(encoding="utf-8")):
            code.setdefault(name, []).append(path.name)
    documented = set(re.findall(r"^\| `([\w-]+)` \|", (ROOT / "LIMITS.md").read_text(encoding="utf-8"), re.M))
    assert code and set(code) - documented == set(), "add these to LIMITS.md"
    assert documented - set(code) == set(), "these rows in LIMITS.md have no LIMITS-RESULTS marker in the code"


# every reason the engine can give for dropping a title -> its row in LIMITS.md
DROPS = {
    "non-Japanese origin (policy)": "origin", "duplicate catalog entry": "duplicates", "unreleased": "unreleased",
    "adult": "your-filters", "rejected / marked non-anime": "your-decisions", "hidden franchise": "your-decisions",
    "excluded titles": "your-decisions", "hidden tag": "your-decisions", "seed titles": "your-filters",
    "shown in the last {p.avoid_runs} run(s)": "your-filters", "not owned": "already-known", "already watched": "already-known",
    "already watched / rated": "already-known", "already decided in review": "already-known",
    "already in your collection": "already-known", "not in a franchise you own": "already-known",
    "installment of a franchise you already have": "already-known", "format filter": "your-filters", "excluded formats": "music",
    "decade filter": "your-filters", "not retro (before 2005)": "mode-filters", "year range": "your-filters",
    "below minimum score": "your-filters", "too popular": "your-filters", "episode count": "your-filters",
    "missing tag '{t}'": "your-filters", "unknown tag '{t}'": "your-filters", "has excluded tag '{t}'": "your-filters",
    "genre strictness": "your-filters", "no meaningful connection to your taste": "evidence",
}


def test_the_recommender_never_drops_titles_without_a_label():
    documented = set(re.findall(r"^\| `([\w-]+)` \|", (ROOT / "LIMITS.md").read_text(encoding="utf-8"), re.M))
    engine = (ROOT / "src/animehound/recommend/engine.py").read_text(encoding="utf-8")
    calls = re.findall(r"\bdrop\((?!name)", engine)
    reasons = re.findall(r"\bdrop\(\s*f?\"([^\"]+)\"", engine)
    assert len(reasons) == len(calls), "a drop() needs its reason written out"
    assert set(reasons) - set(DROPS) == set(), "label these: add them here and to LIMITS.md"
    assert set(DROPS.values()) <= documented
