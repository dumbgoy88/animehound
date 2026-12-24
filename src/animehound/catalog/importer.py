"""Import the anime-offline-database (ODbL 1.0 / DbCL 1.0), started by manami-project.

The dataset gives ~40k anime with merged cross-provider IDs, synonyms, tags,
studios, relations and aggregate scores. It is the backbone of the offline
catalog: recommendations can rank tens of thousands of candidates without a
single live API call. Live providers only enrich (popularity, staff,
community recommendations, synopses).

Re-imports are idempotent and preserve local ``anime.id`` values (user data
references them) by matching on any shared provider identifier.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterable

import httpx

from ..db import Database
from .normalize import (GENRE_TAGS, fold, norm_tag, norm_title, origin_from_tags)

# manami-project archived the original in July 2026 (last release 2026-27). This continuation was seeded from
# that release, keeps its format and licence, and publishes weekly.
AOD_URL = ("https://github.com/cedya77/anime-offline-database/releases/latest/"
           "download/anime-offline-database-minified.json")

_SOURCE_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("anidb", re.compile(r"anidb\.net/anime/(\d+)")),
    ("anilist", re.compile(r"anilist\.co/anime/(\d+)")),
    ("animeplanet", re.compile(r"anime-planet\.com/anime/([^/?#]+)")),
    ("animecountdown", re.compile(r"animecountdown\.com/(\d+)")),
    ("ann", re.compile(r"animenewsnetwork\.com/encyclopedia/anime\.php\?id=(\d+)")),
    ("anisearch", re.compile(r"anisearch\.com/anime/(\d+)")),
    ("kitsu", re.compile(r"kitsu\.(?:app|io)/anime/([^/?#]+)")),
    ("livechart", re.compile(r"livechart\.me/anime/(\d+)")),
    ("mal", re.compile(r"myanimelist\.net/anime/(\d+)")),
    ("simkl", re.compile(r"simkl\.com/anime/(\d+)")),
    ("notify", re.compile(r"notify\.moe/anime/([^/?#]+)")),
]


def parse_source(url: str) -> tuple[str, str] | None:
    for prov, rx in _SOURCE_PATTERNS:
        m = rx.search(url)
        if m:
            return prov, m.group(1)
    return None


def download_offline_db(dest_dir: Path, *, timeout: float = 120.0,
                        progress: Callable[[int, int | None], None] | None = None) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "anime-offline-database-minified.json"
    tmp = dest.with_suffix(".part")
    with httpx.stream("GET", AOD_URL, follow_redirects=True, timeout=timeout,
                      headers={"User-Agent": "AnimeHound/0.1 (local catalog import)"}) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0) or None
        done = 0
        with tmp.open("wb") as fh:
            for chunk in r.iter_bytes(1 << 20):
                fh.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    tmp.replace(dest)
    return dest


class _TagCache:
    def __init__(self, db: Database):
        self.db = db
        self.ids: dict[str, int] = {
            r["norm"]: r["id"] for r in db.query("SELECT id, norm FROM tags WHERE origin='provider'")}

    def get(self, raw: str) -> int:
        n = norm_tag(raw)
        tid = self.ids.get(n)
        if tid is None:
            cur = self.db.execute(
                "INSERT INTO tags(name, norm, origin, is_genre) VALUES (?,?, 'provider', ?)",
                (n, n, int(n in GENRE_TAGS)))
            tid = cur.lastrowid
            self.ids[n] = tid
        return tid


class _StudioCache:
    def __init__(self, db: Database):
        self.db = db
        self.ids = {r["norm"]: r["id"] for r in db.query("SELECT id, norm FROM studios")}

    def get(self, name: str) -> int:
        n = fold(name).strip()
        sid = self.ids.get(n)
        if sid is None:
            sid = self.db.execute("INSERT INTO studios(name, norm) VALUES (?,?)", (name, n)).lastrowid
            self.ids[n] = sid
        return sid


def _japanese_title(synonyms: Iterable[str]) -> str | None:
    for s in synonyms:
        if re.search(r"[぀-ヿ]", s):  # kana => Japanese
            return s
    for s in synonyms:
        if re.search(r"[一-鿿]", s) and not re.search(r"[가-힯]", s):
            return s
    return None


log = logging.getLogger("animehound.catalog")


def import_offline_db(db: Database, source: Path | dict,
                      progress: Callable[[int, int], None] | None = None) -> dict[str, int]:
    data = source if isinstance(source, dict) else json.loads(Path(source).read_text("utf-8"))
    entries: list[dict[str, Any]] = data["data"]
    stats = {"inserted": 0, "updated": 0, "total": len(entries)}

    existing = {(r["provider"], r["provider_id"]): r["anime_id"]
                for r in db.query("SELECT provider, provider_id, anime_id FROM anime_ids")}
    first_import = not existing
    tags = _TagCache(db)
    studios = _StudioCache(db)
    now = time.time()
    url_to_local: dict[str, int] = {}
    pending_relations: list[tuple[int, list[str]]] = []

    with db.tx():
        for i, e in enumerate(entries):
            ids = [p for p in (parse_source(u) for u in e.get("sources", [])) if p]
            local = None
            if not first_import:
                for key in ids:
                    if key in existing:
                        local = existing[key]
                        break
            season = e.get("animeSeason") or {}
            dur = e.get("duration") or {}
            score = (e.get("score") or {}).get("arithmeticMean")
            tag_list = [norm_tag(t) for t in e.get("tags", [])]
            country, _co = origin_from_tags(e.get("tags", []))
            synonyms = e.get("synonyms", [])
            jp = _japanese_title(synonyms)
            row = dict(
                title=e["title"], title_japanese=jp, format=e.get("type") or "UNKNOWN",
                episodes=e.get("episodes") or None, status=e.get("status"),
                year=season.get("year"), season=season.get("season"),
                duration_s=dur.get("value") if dur.get("unit") == "SECONDS" else None,
                picture_url=e.get("picture"), thumbnail_url=e.get("thumbnail"),
                origin_country=country, score=score,
                is_adult=int(bool({"hentai", "pornography", "explicit sex"} & set(tag_list))),
            )
            if local is None:
                cols = ",".join(row)
                local = db.execute(
                    f"INSERT INTO anime({cols}, metadata_confidence) VALUES "
                    f"({','.join('?' * len(row))}, ?)",
                    (*row.values(), min(1.0, 0.3 + 0.07 * len(ids)))).lastrowid
                stats["inserted"] += 1
            else:
                # Only overwrite fields whose provenance is the offline db (or unknown).
                owned = {r["field"] for r in db.query(
                    "SELECT field FROM field_provenance WHERE anime_id=? AND provider!='offline_db'",
                    (local,))}
                upd = {k: v for k, v in row.items() if k not in owned}
                if upd:
                    db.execute(f"UPDATE anime SET {','.join(f'{k}=?' for k in upd)}, "
                               "updated_at=? WHERE id=?", (*upd.values(), now, local))
                stats["updated"] += 1
                db.execute("DELETE FROM anime_titles WHERE anime_id=? AND kind!='user'", (local,))
                db.execute("DELETE FROM anime_tags WHERE anime_id=? AND source='offline_db'", (local,))
                db.execute("DELETE FROM anime_studios WHERE anime_id=?", (local,))

            for prov, pid in ids:
                db.execute("INSERT OR IGNORE INTO anime_ids(anime_id, provider, provider_id, url) "
                           "VALUES (?,?,?,?)", (local, prov, pid, None))
                existing[(prov, pid)] = local
            for u in e.get("sources", []):
                url_to_local[u] = local

            titles = {e["title"]: "main"}
            for s in synonyms:
                titles.setdefault(s, "japanese" if s == jp else "synonym")
            for t, kind in titles.items():
                n = norm_title(t)
                if not n:
                    continue
                db.execute("INSERT OR IGNORE INTO anime_titles(anime_id,title,norm,kind) VALUES (?,?,?,?)",
                           (local, t, n, kind))
            for t in set(tag_list):
                db.execute("INSERT OR IGNORE INTO anime_tags(anime_id, tag_id, source) VALUES (?,?, 'offline_db')",
                           (local, tags.get(t)))
            for s in e.get("studios", []):
                db.execute("INSERT OR IGNORE INTO anime_studios VALUES (?,?, 'studio')", (local, studios.get(s)))
            for s in e.get("producers", []):
                db.execute("INSERT OR IGNORE INTO anime_studios VALUES (?,?, 'producer')", (local, studios.get(s)))
            db.execute("INSERT OR REPLACE INTO field_provenance VALUES (?, 'core', 'offline_db', ?)", (local, now))
            # popularity proxy inputs stashed for the post-pass
            pending_relations.append((local, e.get("relatedAnime", [])))
            if progress and i % 500 == 0:
                progress(i, len(entries))

        # The search index in one go: removing one title from it means reading all of it, so doing
        # that per entry made a second import take many minutes.
        db.execute("DELETE FROM anime_titles_fts")
        db.execute("INSERT INTO anime_titles_fts(norm, anime_id) SELECT DISTINCT norm, anime_id FROM anime_titles")

        # Relations (need every entry's local id first).
        db.execute("DELETE FROM anime_relations WHERE source='offline_db'")
        for local, urls in pending_relations:
            for u in urls:
                other = url_to_local.get(u)
                if other is None:
                    p = parse_source(u)
                    other = existing.get(p) if p else None
                if other and other != local:
                    db.execute("INSERT OR IGNORE INTO anime_relations(anime_id, related_id, relation, source) "
                               "VALUES (?,?, 'RELATED', 'offline_db')", (local, other))

        recompute_derived(db)
        db.kv_set("catalog.offline_db.last_update", data.get("lastUpdate"))
        db.kv_set("catalog.offline_db.imported_at", now)
        db.kv_set("catalog.offline_db.license", (data.get("license") or {}).get("name"))
    if progress:
        progress(len(entries), len(entries))
    log.info("offline catalog imported (%s): %s", data.get("lastUpdate"), stats)
    return stats


def recompute_derived(db: Database) -> None:
    """Recompute tag document frequencies, franchises and popularity ranks."""
    with db.tx():
        db.execute("UPDATE tags SET doc_freq = (SELECT count(DISTINCT anime_id) FROM anime_tags "
                   "WHERE anime_tags.tag_id = tags.id)")
        _compute_franchises(db)
        compute_duplicates(db)
        _compute_popularity_rank(db)


def compute_duplicates(db: Database) -> int:
    """Mark thin duplicate catalog entries (``anime.duplicate_of``) and move any
    local references (releases, ratings, tags, decisions) onto the canonical entry.

    A pair is a duplicate when both share the same format, years within one,
    compatible episode counts, and either two normalized titles or a main/English
    title -- and the weaker entry is listed by at most 3 sources while the other
    is listed by more.
    """
    from collections import Counter, defaultdict
    meta = {r[0]: (r[1], r[2], r[3]) for r in db.query("SELECT id, format, year, episodes FROM anime")}
    nsrc = Counter({r[0]: r[1] for r in db.query("SELECT anime_id, count(*) FROM anime_ids GROUP BY 1")})
    mains: dict[int, set] = defaultdict(set)
    groups: dict[str, set] = defaultdict(set)
    for a, norm, kind in db.query("SELECT anime_id, norm, kind FROM anime_titles WHERE length(norm) >= 4"):
        groups[norm].add(a)
        if kind in ("main", "english"):
            mains[a].add(norm)
    shared: Counter = Counter()
    via_main: set = set()
    for norm, ids in groups.items():
        if len(ids) < 2 or len(ids) > 12:
            continue
        ids = sorted(ids)
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                shared[(a, b)] += 1
                if norm in mains[a] or norm in mains[b]:
                    via_main.add((a, b))
    dup: dict[int, int] = {}
    best: dict[int, tuple] = {}
    for (a, b), k in shared.items():
        A, B = meta[a], meta[b]
        if A[0] != B[0] or not (A[1] and B[1]) or abs(A[1] - B[1]) > 1:
            continue
        if A[2] and B[2] and A[2] != B[2]:
            continue
        if k < 2 and (a, b) not in via_main:
            continue
        na, nb = nsrc[a], nsrc[b]
        if min(na, nb) > 3 or na == nb:
            continue
        weak, strong = (a, b) if na < nb else (b, a)
        # best partner: same year first, then most shared titles, then most sources
        rank = (A[1] == B[1], k + ((a, b) in via_main), nsrc[strong])
        if weak not in best or rank > best[weak]:
            best[weak] = rank
            dup[weak] = strong

    def canon(x: int) -> int:
        seen = set()
        while x in dup and x not in seen:
            seen.add(x)
            x = dup[x]
        return x
    pairs = [(canon(w), w) for w in dup if canon(w) != w]
    with db.tx():
        db.execute("UPDATE anime SET duplicate_of=NULL WHERE duplicate_of IS NOT NULL")
        db.executemany("UPDATE anime SET duplicate_of=? WHERE id=?", pairs)
        for c, w in pairs:
            db.execute("UPDATE releases SET auto_anime_id=? WHERE auto_anime_id=?", (c, w))
            db.execute("UPDATE releases SET user_anime_id=? WHERE user_anime_id=?", (c, w))
            for t in ("user_anime", "rec_decisions", "watch_progress", "user_tags"):
                db.execute(f"UPDATE OR IGNORE {t} SET anime_id=? WHERE anime_id=?", (c, w))
                db.execute(f"DELETE FROM {t} WHERE anime_id=?", (w,))
    db.kv_set("catalog.dedupe_version", 2)
    return len(pairs)


def _compute_franchises(db: Database) -> None:
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    import os.path

    titles: dict[int, list[str]] = {}
    for r in db.query("SELECT anime_id, norm FROM anime_titles WHERE kind IN ('main','english','japanese','user')"):
        titles.setdefault(r[0], []).append(r[1])

    def same_series(a: int, b: int) -> bool:
        # Untyped offline relations include crossovers, collaborations and
        # compilations, which would chain unrelated franchises together.
        # Merge only works whose primary titles share a real common prefix;
        # a "A x B" crossover then joins A but never bridges to B.
        for x in titles.get(a, []):
            for y in titles.get(b, []):
                p = os.path.commonprefix([x, y])
                if x.isascii() and y.isascii():
                    shorter = min(len(x), len(y))
                    if len(p) >= min(8, shorter) and (len(p) == shorter or p.endswith(" ")
                                                      or len(p) >= 8):
                        return True
                elif len(p) >= 3:
                    return True
        return False

    for a, b in db.query("SELECT anime_id, related_id FROM anime_relations"):
        if not same_series(a, b):
            continue
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    _merge_renamed_series(db, titles, parent, find)
    db.execute("UPDATE anime SET franchise_id = id")
    db.executemany("UPDATE anime SET franchise_id=? WHERE id=?",
                   [(find(a), a) for a in parent])


# "A x B", "A vs B", adverts and collaborations belong to two series at once
_COLLAB = {"x", "vs", "versus", "meets", "collab", "collaboration", "korabo", "cm", "feat", "ft", "and", "to"}


def _shared_name(x: str, y: str) -> bool:
    """Do two normalized titles share a distinctive chunk that is not at the start?
    "zoku moonlit garden club" / "moonlit garden club"; "umimonogatari" / "yamamonogatari"."""
    a, b = x.split(), y.split()
    if len(_COLLAB & set(a)) != len(_COLLAB & set(b)):
        return False
    best = max((" ".join(a[i:i + k]) for i in range(len(a)) for k in range(1, len(a) - i + 1)
                if a[i:i + k] in [b[j:j + k] for j in range(len(b) - k + 1)]), key=len, default="")
    if len(best) >= 10 and " " in best and len(best) >= 0.5 * min(len(x), len(y)):
        return True
    for s in a:
        for t in b:
            n = 0
            while n < min(len(s), len(t)) and s[-1 - n] == t[-1 - n]:
                n += 1
            if n >= 9 and n >= 0.6 * min(len(s), len(t)):
                return True
    return False


def _merge_renamed_series(db: Database, titles: dict[int, list[str]], parent: dict[int, int], find) -> None:
    """Second pass for sequels whose title does not start like the first season's.

    Two groups merge when related entries share a distinctive chunk of their title *and* at least half
    of the smaller group is related to the larger one. A crossover ("Lupin vs Conan") shares both names
    but only ties one or two members of a large franchise to the other, so it never bridges them."""
    from collections import defaultdict
    pairs = [(a, b) for a, b in db.query("SELECT anime_id, related_id FROM anime_relations")]
    for _ in range(3):
        members: dict[int, set[int]] = defaultdict(set)
        for a in titles:
            members[find(a)].add(a)
        touch: dict[tuple[int, int], set[int]] = defaultdict(set)
        named: set[tuple[int, int]] = set()
        for a, b in pairs:
            ra, rb = find(a), find(b)
            if ra == rb:
                continue
            key = (min(ra, rb), max(ra, rb))
            touch[key] |= {a, b}
            if key not in named and any(x.isascii() and y.isascii() and _shared_name(x, y)
                                        for x in titles.get(a, []) for y in titles.get(b, [])):
                named.add(key)
        merged = False
        partners: dict[int, set[int]] = defaultdict(set)
        for ra, rb in named:
            partners[ra].add(rb)
            partners[rb].add(ra)
        for ra, rb in sorted(named):
            small, big = sorted((ra, rb), key=lambda r: len(members[r]))
            tied = len(touch[(ra, rb)] & members[small])
            # a small group that fits several large ones equally well is a crossover: leave it alone
            if sum(len(members[o]) > 12 for o in partners[small]) > 1:
                continue
            if tied >= 0.5 * max(1, len(members[small])) and len(members[small]) <= 40 and find(ra) != find(rb):
                x, y = find(ra), find(rb)
                parent[max(x, y)] = min(x, y)
                merged = True
        if not merged:
            break


def _compute_popularity_rank(db: Database) -> None:
    """Estimate popularity percentile.

    Real member counts (from AniList/MAL enrichment) win when present.
    Otherwise use an offline proxy: how many databases list the title, how
    many localized synonyms exist, and whether an aggregate score exists.
    Obscure works tend to be listed by few sites with few translations.
    """
    rows = db.query("""
        SELECT a.id, a.popularity,
               (SELECT count(*) FROM anime_ids i WHERE i.anime_id=a.id) AS nsrc,
               (SELECT count(*) FROM anime_titles t WHERE t.anime_id=a.id) AS ntitles,
               (SELECT count(*) FROM anime_tags g WHERE g.anime_id=a.id) AS ntags,
               a.score IS NOT NULL AS has_score
        FROM anime a""")
    if not rows:
        return
    known = sorted(r["popularity"] for r in rows if r["popularity"])
    proxy = {}
    for r in rows:
        proxy[r["id"]] = (r["nsrc"] * 1.0 + math.log1p(r["ntitles"]) * 2.2
                          + math.log1p(r["ntags"]) * 0.8 + (0.5 if r["has_score"] else 0))
    order = sorted(proxy, key=lambda k: -proxy[k])
    n = len(order)
    proxy_rank = {aid: i / max(1, n - 1) for i, aid in enumerate(order)}
    updates = []
    if known:
        import bisect
        for r in rows:
            if r["popularity"]:
                pct = 1 - bisect.bisect_left(known, r["popularity"]) / max(1, len(known))
                # blend real percentile with proxy (real dominates)
                updates.append((0.8 * pct + 0.2 * proxy_rank[r["id"]], r["id"]))
            else:
                updates.append((proxy_rank[r["id"]], r["id"]))
    else:
        updates = [(proxy_rank[a], a) for a in proxy_rank]
    db.executemany("UPDATE anime SET popularity_rank=? WHERE id=?", updates)


def catalog_size(db: Database) -> int:
    return db.scalar("SELECT count(*) FROM anime") or 0
