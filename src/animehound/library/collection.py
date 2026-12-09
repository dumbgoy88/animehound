"""Collection intelligence: duplicates, release comparison, completeness,
franchise gaps and smart collections."""

from __future__ import annotations

import os
import time
from collections import defaultdict
from dataclasses import dataclass, field

from ..db import Database, jdump, jload
from ..fsops import quick_fingerprint
from ..parsing import ParsedRelease

# ---------------------------------------------------------------------------
# Duplicates
# ---------------------------------------------------------------------------


@dataclass
class DuplicateGroup:
    kind: str                   # hardlinks | identical | same_episode | same_anime_releases
    key: str
    anime_id: int | None
    title: str | None
    files: list[dict] = field(default_factory=list)
    releases: list[dict] = field(default_factory=list)
    reclaimable_bytes: int = 0
    note: str = ""


class Duplicates:
    def __init__(self, db: Database):
        self.db = db

    def hardlink_groups(self) -> list[DuplicateGroup]:
        """Paths sharing one inode: ONE physical copy (never counted twice)."""
        out = []
        for r in self.db.query("SELECT dev, inode, count(*) c, max(size) s FROM files WHERE status='present' "
                               "AND inode IS NOT NULL GROUP BY dev, inode HAVING c > 1"):
            files = [dict(f) for f in self.db.query("SELECT id, path, size FROM files WHERE dev=? AND inode=? "
                                                    "AND status='present'", (r["dev"], r["inode"]))]
            out.append(DuplicateGroup("hardlinks", f"{r['dev']}:{r['inode']}", None, None, files, [], 0,
                                      "same underlying data; no extra space used"))
        return out

    def identical_files(self, *, min_size: int = 50 * 1024 * 1024, full_hash: bool = False,
                        progress=None) -> list[DuplicateGroup]:
        """Physically duplicated content: same size, then partial fingerprint
        (and optionally a full hash). Hardlinks are collapsed first."""
        groups = []
        sizes = self.db.query("SELECT size FROM files WHERE status='present' AND kind='video' AND size>=? "
                              "GROUP BY size HAVING count(DISTINCT dev || ':' || inode) > 1", (min_size,))
        for k, (size,) in enumerate(sizes):
            if progress:
                progress(k, len(sizes))
            rows = self.db.query("SELECT id, path, dev, inode, quick_fp, full_hash FROM files WHERE size=? "
                                 "AND status='present'", (size,))
            by_inode = {}
            for r in rows:
                by_inode.setdefault((r["dev"], r["inode"]), r)
            fps = defaultdict(list)
            for r in by_inode.values():
                fp = r["quick_fp"]
                if fp is None:
                    try:
                        fp = quick_fingerprint(r["path"], size)
                        self.db.execute("UPDATE files SET quick_fp=? WHERE id=?", (fp, r["id"]))
                    except OSError:
                        continue
                fps[fp].append(r)
            for fp, rs in fps.items():
                if len(rs) < 2:
                    continue
                if full_hash:
                    from ..fsops import hash_file
                    hs = defaultdict(list)
                    for r in rs:
                        h = r["full_hash"] or hash_file(r["path"])
                        self.db.execute("UPDATE files SET full_hash=? WHERE id=?", (h, r["id"]))
                        hs[h].append(r)
                    sets = [v for v in hs.values() if len(v) > 1]
                else:
                    sets = [rs]
                for s in sets:
                    groups.append(DuplicateGroup(
                        "identical", fp, None, None, [{"id": r["id"], "path": r["path"], "size": size} for r in s],
                        [], size * (len(s) - 1),
                        "identical content (full hash verified)" if full_hash else
                        "identical size and sampled content (run with full hash to verify)"))
        return groups

    def logical(self) -> list[DuplicateGroup]:
        """Same anime present in several releases (different groups/encodes)."""
        out = []
        for r in self.db.query(
                "SELECT eff_anime_id a, count(*) c FROM release_effective r JOIN library_roots lr ON lr.id=r.root_id "
                "WHERE eff_anime_id IS NOT NULL AND r.status='present' AND eff_class IN ('anime','probable') "
                "AND lr.kind!='library' GROUP BY 1 HAVING c > 1"):
            title = self.db.scalar("SELECT title FROM anime WHERE id=?", (r["a"],))
            rels = [self.release_profile(x["id"]) for x in self.db.query(
                "SELECT r.id FROM release_effective r JOIN library_roots lr ON lr.id=r.root_id WHERE "
                "eff_anime_id=? AND r.status='present' AND lr.kind!='library'", (r["a"],))]
            # releases that are hardlinks of each other are not real duplicates
            inode_sets = [frozenset(x["inodes"]) for x in rels]
            distinct = len({s for s in inode_sets})
            if distinct < 2:
                continue
            out.append(DuplicateGroup("same_anime_releases", str(r["a"]), r["a"], title, [], rels, 0,
                                      f"{len(rels)} releases"))
        return out

    def release_profile(self, release_id: int) -> dict:
        r = self.db.one("SELECT * FROM releases WHERE id=?", (release_id,))
        pr = ParsedRelease.model_validate_json(r["parsed"]) if r["parsed"] else ParsedRelease(raw=r["name"])
        files = self.db.query("SELECT * FROM files WHERE release_id=? AND status='present'", (release_id,))
        videos = [f for f in files if f["kind"] == "video"]
        subs = [f for f in files if f["kind"] == "subtitle"]
        info = [jload(f["media_info"], {}) for f in videos if f["media_info"]]
        audio_langs = sorted({l for i in info for l in i.get("audio_languages", [])})
        sub_langs = sorted({l for i in info for l in i.get("subtitle_languages", [])})
        sub_formats = sorted({(f["ext"] or "").lower() for f in subs} |
                             {c for i in info for c in i.get("subtitle_codecs", [])})
        eps = sorted({f["episode"] for f in videos if f["episode"] is not None})
        return {"id": release_id, "name": r["name"], "path": r["path"], "group": pr.group,
                "resolution": pr.resolution or next((i.get("resolution") for i in info if i.get("resolution")), None),
                "video_codec": pr.video_codec or next((i.get("video_codec") for i in info), None),
                "audio": pr.audio, "audio_languages": audio_langs, "subtitle_languages": sub_langs,
                "subtitle_formats": sub_formats, "source": pr.source, "version": pr.version,
                "size": sum(f["size"] for f in videos), "episodes": eps, "episode_count": len(eps),
                "video_files": len(videos), "torrent_hash": r["torrent_hash"],
                "inodes": [(f["dev"], f["inode"]) for f in videos]}

    def compare(self, release_ids: list[int], prefs: dict | None = None) -> list[dict]:
        """Release comparison with preference scoring. Never decides deletion."""
        prefs = prefs or {}
        rows = [self.release_profile(i) for i in release_ids]
        for r in rows:
            score, why = 0.0, []
            if prefs.get("prefer_japanese_audio") and any(l in ("ja", "jpn", "japanese") for l in r["audio_languages"]):
                score += 2; why.append("Japanese audio")
            if prefs.get("prefer_english_softsubs") and (
                    any(l in ("en", "eng", "english") for l in r["subtitle_languages"]) or
                    {"ass", "ssa", "srt"} & set(r["subtitle_formats"])):
                score += 1.5; why.append("soft subtitles")
            if prefs.get("prefer_bluray") and r["source"] == "BD":
                score += 1; why.append("Blu-ray")
            groups = [g.lower() for g in prefs.get("preferred_groups", [])]
            if r["group"] and r["group"].lower() in groups:
                score += 2; why.append(f"preferred group {r['group']}")
            if prefs.get("prefer_smaller"):
                score -= r["size"] / 1e11
            if prefs.get("prefer_quality"):
                res = int((r["resolution"] or "0").rstrip("pP") or 0) if str(r["resolution"] or "").rstrip("pP").isdigit() else 0
                score += res / 1080
            score += r["episode_count"] / 100  # completeness tie-breaker
            r["preference_score"] = round(score, 3)
            r["preference_reasons"] = why
        return sorted(rows, key=lambda r: -r["preference_score"])


# ---------------------------------------------------------------------------
# Completeness
# ---------------------------------------------------------------------------


def completeness(db: Database, anime_id: int) -> dict:
    a = db.one("SELECT id, title, episodes, format, status FROM anime WHERE id=?", (anime_id,))
    if a is None:
        return {}
    files = db.query("SELECT f.episode, f.episode_end, f.season, f.path, f.parsed FROM files f JOIN release_effective r "
                     "ON r.id=f.release_id WHERE r.eff_anime_id=? AND f.kind='video' AND f.status='present'",
                     (anime_id,))
    have: set[float] = set()
    specials, extras, unknown = 0, 0, 0
    seasons = set()
    for f in files:
        pr = ParsedRelease.model_validate_json(f["parsed"]) if f["parsed"] else None
        if pr and pr.is_extra:
            extras += 1
            continue
        if f["season"]:
            seasons.add(f["season"])
        if f["episode"] is None:
            unknown += 1
            continue
        lo = f["episode"]
        hi = f["episode_end"] or lo
        if hi - lo <= 50:
            e = lo
            while e <= hi:
                have.add(e)
                e += 1
        if lo != int(lo):
            specials += 1
    total = a["episodes"]
    whole = sorted(e for e in have if e == int(e))
    notes, confident = [], True
    missing: list[int] = []
    if total and a["format"] in ("TV", "ONA", "OVA"):
        # absolute numbering across seasons (e.g. 13-24 for "season 2") is detected and shifted
        if whole and min(whole) > 1 and max(whole) - min(whole) + 1 <= total and max(whole) > total:
            offset = min(whole) - 1
            notes.append(f"episodes appear to use absolute numbering (offset {int(offset)})")
            whole = [e - offset for e in whole]
        missing = [e for e in range(1, total + 1) if e not in set(whole)]
        extra = [e for e in whole if e > total]
        if extra:
            confident = False
            notes.append(f"episode numbers beyond the catalog count ({len(extra)}): numbering may differ "
                         "between providers or include recaps")
        if len(seasons) > 1:
            confident = False
            notes.append("files span several seasons; per-season numbering is ambiguous")
    elif total == 1 or a["format"] == "MOVIE":
        missing = [] if files else [1]
    else:
        confident = False
        notes.append("episode count unknown")
    if a["status"] in ("ONGOING", "UPCOMING"):
        notes.append("series still airing; episode count may grow")
    if unknown:
        notes.append(f"{unknown} file(s) without recognizable episode numbers")
        confident = False if unknown and missing else confident
    return {"anime_id": anime_id, "title": a["title"], "expected": total, "present": len(whole),
            "missing": missing if confident else [], "possibly_missing": missing if not confident else [],
            "complete": bool(total) and not missing, "confident": confident, "specials": specials,
            "extras": extras, "notes": notes}


def incomplete_series(db: Database) -> list[dict]:
    out = []
    for (aid,) in db.query("SELECT DISTINCT eff_anime_id FROM release_effective WHERE eff_anime_id IS NOT NULL "
                           "AND eff_class IN ('anime','probable') AND status='present'"):
        c = completeness(db, aid)
        if c and (c["missing"] or c["possibly_missing"]):
            out.append(c)
    return sorted(out, key=lambda c: (not c["confident"], c["title"]))


def franchise_gaps(db: Database, anime_id: int | None = None) -> list[dict]:
    """Related works (same franchise) not owned, for owned or liked anime."""
    owned = {r[0] for r in db.query("SELECT DISTINCT eff_anime_id FROM release_effective WHERE eff_anime_id IS NOT "
                                    "NULL AND status!='missing' AND eff_class IN ('anime','probable')")}
    seen = {r[0] for r in db.query("SELECT anime_id FROM user_anime WHERE status IN ('completed','watching')")}
    base = {anime_id} if anime_id else owned | seen
    frs = {r[0]: r[1] for r in db.query(
        f"SELECT franchise_id, min(id) FROM anime WHERE id IN ({','.join('?' * len(base))}) GROUP BY 1", list(base))} \
        if base else {}
    out = []
    for fr in frs:
        members = db.query("SELECT id, title, year, format, episodes FROM anime WHERE franchise_id=? AND "
                           "coalesce(status,'') != 'UPCOMING' ORDER BY year, id", (fr,))
        missing = [dict(m) for m in members if m["id"] not in owned and m["id"] not in seen
                   and m["format"] != "MUSIC"]
        have = [m["title"] for m in members if m["id"] in owned or m["id"] in seen]
        if missing and have:
            out.append({"franchise_id": fr, "have": have, "missing": missing})
    return out


# ---------------------------------------------------------------------------
# Smart collections
# ---------------------------------------------------------------------------

BUILTIN_COLLECTIONS: dict[str, str] = {
    "Unwatched retro anime": "owned AND year < 2000 AND coalesce(status,'') NOT IN ('completed','watching','dropped')",
    "Incomplete series": "id IN (SELECT anime_id FROM _incomplete)",
    "Anime with multiple releases": "n_releases > 1",
    "Anime missing subtitles": "id IN (SELECT r.eff_anime_id FROM release_effective r WHERE r.status='present' "
                               "AND NOT EXISTS (SELECT 1 FROM files f WHERE f.release_id=r.id AND f.kind='subtitle') "
                               "AND NOT EXISTS (SELECT 1 FROM files f WHERE f.release_id=r.id AND f.media_info LIKE "
                               "'%subtitle_languages\":[\"%'))",
    "Recently added anime": "added > strftime('%s','now') - 30*86400",
    "Forgotten favorites": "(favorite=1 OR rating >= 8) AND id NOT IN (SELECT anime_id FROM watch_progress WHERE "
                           "watched_at > strftime('%s','now') - 365*86400)",
    "Unwatched short anime": "owned AND coalesce(status,'') NOT IN ('completed','watching','dropped') AND "
                             "(episodes <= 13 OR format IN ('MOVIE','OVA','SPECIAL'))",
    "Anime not yet organized": "owned AND coalesce(root_kinds,'') NOT LIKE '%library%'",
    "Unidentified media": "_unidentified",
    "Anime requiring metadata review": "id IN (SELECT eff_anime_id FROM release_effective WHERE "
                                       "review_state='needs_review')",
    "Anime with broken or unavailable paths": "n_unavailable > 0",
}


class SmartCollections:
    def __init__(self, db: Database):
        self.db = db

    def ensure_builtins(self) -> None:
        for name, expr in BUILTIN_COLLECTIONS.items():
            self.db.execute("INSERT OR IGNORE INTO smart_collections(name, definition, builtin) VALUES (?,?,1)",
                            (name, jdump({"where": expr})))

    def list(self) -> list[dict]:
        self.ensure_builtins()
        return [dict(r) for r in self.db.query("SELECT * FROM smart_collections ORDER BY builtin DESC, name")]

    def create(self, name: str, definition: dict) -> int:
        """User collections use the structured EntryFilter fields (safe), not raw SQL."""
        allowed = {"text", "owned", "status", "min_rating", "favorite", "tag_ids", "decade", "format", "unrated",
                   "sort"}
        bad = set(definition) - allowed
        if bad:
            raise ValueError(f"unsupported fields: {bad}")
        self.db.execute("INSERT INTO smart_collections(name, definition) VALUES (?,?) ON CONFLICT(name) DO UPDATE "
                        "SET definition=excluded.definition", (name, jdump({"filter": definition})))
        return self.db.scalar("SELECT id FROM smart_collections WHERE name=?", (name,))

    def delete(self, cid: int) -> None:
        self.db.execute("DELETE FROM smart_collections WHERE id=? AND builtin=0", (cid,))

    def evaluate(self, cid: int) -> list[dict]:
        from . import ENTRY_SQL, EntryFilter, Library
        r = self.db.one("SELECT * FROM smart_collections WHERE id=?", (cid,))
        d = jload(r["definition"], {})
        if "filter" in d:
            return Library(self.db).entries(EntryFilter(**d["filter"]))
        expr = d["where"]
        if not r["builtin"]:
            raise ValueError("raw SQL collections are reserved for built-ins")
        if expr == "_unidentified":
            return [dict(x) | {"title": x["name"]} for x in self.db.query(
                "SELECT id, name, path, eff_class, auto_confidence FROM release_effective WHERE status='present' "
                "AND eff_anime_id IS NULL AND eff_class IN ('uncertain','probable','anime')")]
        if "_incomplete" in expr:
            ids = [c["anime_id"] for c in incomplete_series(self.db)]
            self.db.execute("CREATE TEMP TABLE IF NOT EXISTS _incomplete(anime_id INTEGER)")
            self.db.execute("DELETE FROM _incomplete")
            self.db.executemany("INSERT INTO _incomplete VALUES (?)", [(i,) for i in ids])
        return [dict(x) for x in self.db.query(f"SELECT * FROM ({ENTRY_SQL}) e WHERE {expr} ORDER BY title")]
