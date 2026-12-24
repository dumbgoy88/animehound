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
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Iterable

import httpx

from ..db import Database
from ..fetch import private_file, save
from .normalize import (GENRE_TAGS, fold, norm_tag, norm_title, origin_from_tags)

# manami-project archived the original in July 2026 (last release 2026-27). This continuation was seeded from
# that release, keeps its format and licence, and publishes weekly.
AOD_URL = ("https://github.com/cedya77/anime-offline-database/releases/latest/"
           "download/anime-offline-database-minified.json")

MAX_DOWNLOAD = 500 * 1024 * 1024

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
                        progress: Callable[[int, int | None], None] | None = None,
                        client: httpx.Client | None = None) -> Path:
    dest = dest_dir / "anime-offline-database-minified.json"
    own = client is None
    client = client or httpx.Client(follow_redirects=True, timeout=timeout,
                                    headers={"User-Agent": "AnimeHound/0.1 (local catalog import)"})
    try:
        with private_file(dest) as fh, client.stream("GET", AOD_URL) as r:
            save(r, fh, most=MAX_DOWNLOAD, name="the anime catalog", progress=progress)
    finally:
        if own:
            client.close()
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


def _prepare(e: dict[str, Any]) -> dict[str, Any]:
    """Everything about one entry that can be worked out without the database."""
    season, dur = e.get("animeSeason") or {}, e.get("duration") or {}
    tag_list = [norm_tag(t) for t in e.get("tags", [])]
    country, _co = origin_from_tags(e.get("tags", []))
    synonyms = e.get("synonyms", [])
    jp = _japanese_title(synonyms)
    kinds = {e["title"]: "main"}
    for s in synonyms:
        kinds.setdefault(s, "japanese" if s == jp else "synonym")
    return {
        "ids": [p for p in (parse_source(u) for u in e.get("sources", [])) if p],
        "row": dict(
            title=e["title"], title_japanese=jp, format=e.get("type") or "UNKNOWN",
            episodes=e.get("episodes") or None, status=e.get("status"),
            year=season.get("year"), season=season.get("season"),
            duration_s=dur.get("value") if dur.get("unit") == "SECONDS" else None,
            picture_url=e.get("picture"), thumbnail_url=e.get("thumbnail"),
            origin_country=country, score=(e.get("score") or {}).get("arithmeticMean"),
            is_adult=int(bool({"hentai", "pornography", "explicit sex"} & set(tag_list)))),
        "titles": [(t, n, kind) for t, kind in kinds.items() if (n := norm_title(t))],
        "tags": set(tag_list), "studios": e.get("studios", []), "producers": e.get("producers", []),
        "sources": e.get("sources", []), "related": e.get("relatedAnime", []),
    }


def import_offline_db(db: Database, source: Path | dict,
                      progress: Callable[[int, int], None] | None = None, *, derive: bool = True) -> dict[str, int]:
    """Import or update the catalog, all or nothing. The slow part comes first and needs no lock, so the
    app can keep saving ratings meanwhile. ``derive=False``: the caller runs recompute_derived itself."""
    data = source if isinstance(source, dict) else json.loads(Path(source).read_text("utf-8"))
    entries: list[dict[str, Any]] = data["data"]
    stats = {"inserted": 0, "updated": 0, "total": len(entries)}
    prepared = []
    for i, e in enumerate(entries):
        prepared.append(_prepare(e))
        if progress and i % 500 == 0:
            progress(i, len(entries))
    now = time.time()
    with db.tx():
        _write(db, prepared, now, stats)
        db.kv_set("catalog.offline_db.last_update", data.get("lastUpdate"))
        db.kv_set("catalog.offline_db.imported_at", now)
        db.kv_set("catalog.offline_db.license", (data.get("license") or {}).get("name"))
    if derive:
        recompute_derived(db)
    if progress:
        progress(len(entries), len(entries))
    log.info("offline catalog imported (%s): %s", data.get("lastUpdate"), stats)
    return stats


def _write(db: Database, prepared: list[dict[str, Any]], now: float, stats: dict[str, int]) -> None:
    existing = {(r["provider"], r["provider_id"]): r["anime_id"]
                for r in db.query("SELECT provider, provider_id, anime_id FROM anime_ids")}
    first_import = not existing
    # fields a better source has filled stay as they are
    kept: dict[int, set[str]] = {}
    for a, f in db.query("SELECT anime_id, field FROM field_provenance WHERE provider!='offline_db'"):
        kept.setdefault(a, set()).add(f)
    next_id = (db.scalar("SELECT max(id) FROM anime") or 0) + 1
    url_to_local: dict[str, int] = {}
    inserts, ids, touched = [], [], set()
    updates: dict[tuple[str, ...], list[tuple]] = {}
    last: dict[int, dict[str, Any]] = {}      # two entries may be one anime by now: the later one counts
    locals_: list[int] = []
    covers: list[tuple[int, dict[int, int]]] = []       # (entry, {row: ids they share}) where a show has several rows
    for item in prepared:
        row = item["row"]
        found = {} if first_import else dict(Counter(existing[k] for k in item["ids"] if k in existing))
        local = next(iter(found), None)
        if len(found) > 1:
            covers.append((local, found))
        if local is None:
            local, next_id = next_id, next_id + 1
            inserts.append((local, *row.values(), min(1.0, 0.3 + 0.07 * len(item["ids"]))))
            stats["inserted"] += 1
        else:
            cols = tuple(c for c in row if c not in kept.get(local, ()))
            if cols:
                updates.setdefault(cols, []).append((*(row[c] for c in cols), now, local))
            touched.add(local)
            stats["updated"] += 1
        for key in item["ids"]:
            ids.append((local, *key))
            existing[key] = local
        for u in item["sources"]:
            url_to_local[u] = local
        last[local] = item
        locals_.append(local)

    if prepared:
        cols = list(prepared[0]["row"])
        db.executemany(f"INSERT INTO anime(id, {','.join(cols)}, metadata_confidence) VALUES "
                       f"({','.join('?' * (len(cols) + 2))})", inserts)
    for cols_, rows in updates.items():       # column names are the fixed keys in _prepare
        db.executemany(f"UPDATE anime SET {','.join(f'{c}=?' for c in cols_)}, updated_at=? WHERE id=?", rows)
    db.execute("CREATE TEMP TABLE IF NOT EXISTS touched(id INTEGER PRIMARY KEY)")
    db.execute("DELETE FROM touched")
    db.executemany("INSERT INTO touched VALUES (?)", [(a,) for a in touched])
    db.execute("DELETE FROM anime_titles WHERE kind!='user' AND anime_id IN (SELECT id FROM touched)")
    db.execute("DELETE FROM anime_tags WHERE source='offline_db' AND anime_id IN (SELECT id FROM touched)")
    db.execute("DELETE FROM anime_studios WHERE anime_id IN (SELECT id FROM touched)")
    db.execute("DROP TABLE touched")
    db.executemany("INSERT OR IGNORE INTO anime_ids(anime_id, provider, provider_id) VALUES (?,?,?)", ids)
    db.executemany("INSERT OR IGNORE INTO anime_titles(anime_id,title,norm,kind) VALUES (?,?,?,?)",
                   [(a, *t) for a, item in last.items() for t in item["titles"]])
    tags, studios = _TagCache(db), _StudioCache(db)
    tag_id = {t: tags.get(t) for t in sorted({t for item in last.values() for t in item["tags"]})}
    db.executemany("INSERT OR IGNORE INTO anime_tags(anime_id, tag_id, source) VALUES (?,?, 'offline_db')",
                   [(a, tag_id[t]) for a, item in last.items() for t in item["tags"]])
    db.executemany("INSERT OR IGNORE INTO anime_studios VALUES (?,?,?)",
                   [(a, studios.get(s), role) for a, item in last.items()
                    for role, names in (("studio", item["studios"]), ("producer", item["producers"])) for s in names])
    db.executemany("INSERT OR REPLACE INTO field_provenance VALUES (?, 'core', 'offline_db', ?)", [(a, now) for a in last])

    _declare_merges(db, covers, set(last))

    # The search index in one go: removing one title from it means reading all of it, so doing
    # that per entry made a second import take many minutes.
    db.execute("DELETE FROM anime_titles_fts")
    db.execute("INSERT INTO anime_titles_fts(norm, anime_id) SELECT DISTINCT norm, anime_id FROM anime_titles")

    db.execute("DELETE FROM anime_relations WHERE source='offline_db'")
    links = set()
    for local, item in zip(locals_, prepared):
        for u in item["related"]:
            other = url_to_local.get(u)
            if other is None:
                key = parse_source(u)
                other = existing.get(key) if key else None
            if other and other != local:
                links.add((local, other))
    db.executemany("INSERT OR IGNORE INTO anime_relations(anime_id, related_id, relation, source) "
                   "VALUES (?,?, 'RELATED', 'offline_db')", sorted(links))


def _declare_merges(db: Database, covers: list[tuple[int, dict[int, int]]], entries: set[int]) -> None:
    """The catalog now lists as one show what used to be several rows: remember which row stands for them."""
    best: dict[int, tuple[int, int]] = {}
    for keep, found in covers:
        for a, shared in found.items():
            # a row that is an entry of its own is not a duplicate, whatever ids it shares
            if a != keep and a not in entries and shared > best.get(a, (0, 0))[0]:
                best[a] = (shared, keep)
    db.execute("DELETE FROM catalog_merges")
    db.executemany("INSERT INTO catalog_merges(anime_id, into_id) VALUES (?,?)", [(a, k) for a, (_n, k) in best.items()])


_FURTHER = {None: 0, "plan_to_watch": 1, "on_hold": 2, "watching": 3, "dropped": 4, "completed": 5}


def move_references(db: Database, pairs: list[tuple[int, int]]) -> None:
    """``pairs``: (row that stays, duplicate). Your releases, ratings, status, notes, tags, progress, decisions and
    downloads move to the row that stays. When both rows carry something of yours, both are kept: the further
    status, the later rating, and every note."""
    used = {r[0] for r in db.query(
        "SELECT auto_anime_id FROM releases UNION SELECT user_anime_id FROM releases UNION SELECT anime_id FROM user_anime "
        "UNION SELECT anime_id FROM rec_decisions UNION SELECT anime_id FROM watch_progress UNION SELECT anime_id FROM user_tags "
        "UNION SELECT anime_id FROM feedback UNION SELECT anime_id FROM downloads")}
    for keep, dup in pairs:
        if dup not in used:
            continue
        # you confirmed an automatic match to a row that no longer stands for anything: the verdict stays, but the
        # title is matched afresh (the row may have been a later season's). A title you picked yourself moves along.
        db.execute("UPDATE releases SET user_anime_id=NULL WHERE user_anime_id=? AND auto_anime_id=?", (dup, dup))
        db.execute("UPDATE releases SET auto_anime_id=? WHERE auto_anime_id=?", (keep, dup))
        db.execute("UPDATE releases SET user_anime_id=? WHERE user_anime_id=?", (keep, dup))
        a, b = (db.one("SELECT * FROM user_anime WHERE anime_id=?", (x,)) for x in (keep, dup))
        if a is not None and b is not None:
            new, old = (a, b) if (a["updated_at"] or 0) >= (b["updated_at"] or 0) else (b, a)
            notes = [n for n in dict.fromkeys((a["notes"], b["notes"])) if n]
            db.execute("UPDATE user_anime SET status=?, rating=?, favorite=?, not_interested=?, exclude_training=?, notes=?, "
                       "episodes_watched=?, added_at=?, updated_at=? WHERE anime_id=?",
                       (max(a["status"], b["status"], key=lambda s: _FURTHER.get(s, 0)),
                        new["rating"] if new["rating"] is not None else old["rating"],
                        *(max(a[k], b[k]) for k in ("favorite", "not_interested", "exclude_training")),
                        "\n".join(notes) or None, max(a["episodes_watched"] or 0, b["episodes_watched"] or 0) or None,
                        min(a["added_at"], b["added_at"]), new["updated_at"], keep))
        for t in ("user_anime", "rec_decisions", "watch_progress", "user_tags"):
            db.execute(f"UPDATE OR IGNORE {t} SET anime_id=? WHERE anime_id=?", (keep, dup))
            db.execute(f"DELETE FROM {t} WHERE anime_id=?", (dup,))
        db.execute("UPDATE feedback SET anime_id=? WHERE anime_id=?", (keep, dup))
        db.execute("UPDATE downloads SET anime_id=? WHERE anime_id=?", (keep, dup))


def recompute_derived(db: Database) -> None:
    """Recompute tag document frequencies, franchises and popularity ranks. Everything here follows from
    the catalog and can be redone at any time, so each step computes first and locks only to write."""
    db.execute("UPDATE tags SET doc_freq = (SELECT count(DISTINCT anime_id) FROM anime_tags "
               "WHERE anime_tags.tag_id = tags.id)")
    _compute_franchises(db)
    compute_duplicates(db)
    _compute_popularity_rank(db)


def compute_duplicates(db: Database) -> int:
    """Mark duplicate catalog entries (``anime.duplicate_of``) and move any
    local references (releases, ratings, tags, decisions) onto the canonical entry.

    Rows the catalog itself has merged (``catalog_merges``) come first. Beyond
    those, a pair is a duplicate when both share the same format, years within one,
    compatible episode counts, and either two normalized titles or a main/English
    title -- and the weaker entry is listed by at most 3 sources while the other
    is listed by more.
    """
    from collections import defaultdict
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
    dup: dict[int, int] = {r[0]: r[1] for r in db.query("SELECT anime_id, into_id FROM catalog_merges")}
    declared = set(dup)
    best: dict[int, tuple] = {}
    for (a, b), k in shared.items():
        if a in declared or b in declared:
            continue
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
        move_references(db, pairs)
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
    rows = [(find(a), a) for a in parent]
    with db.tx():
        db.execute("UPDATE anime SET franchise_id = id")
        db.executemany("UPDATE anime SET franchise_id=? WHERE id=?", rows)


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
    with db.tx():
        db.executemany("UPDATE anime SET popularity_rank=? WHERE id=?", updates)


def catalog_size(db: Database) -> int:
    return db.scalar("SELECT count(*) FROM anime") or 0
