"""Collection management: library entries, personal data, tags, feedback,
classification review and exclusion rules.

All mutating methods are small, transactional and shared by GUI/TUI/CLI.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Iterable, Sequence

from ..catalog.normalize import norm_tag, norm_title
from ..config import LimitSettings
from ..db import Database, jdump, jload

WATCH_STATUSES = ("watching", "completed", "on_hold", "dropped", "plan_to_watch")
FEEDBACK_KINDS = ("liked", "loved", "disliked", "dropped", "not_interested", "watched", "more_like",
                  "less_like", "hide_franchise", "hide_tag", "save_later", "accept", "reject", "skip",
                  "non_anime")

STARTER_TAGS = {
    "Themes and atmosphere": ["Dark comedy", "Absurd comedy", "Psychological", "Existential", "Surreal",
                              "Uncomfortable realism", "Social isolation", "Melancholic", "Cozy", "Nostalgic",
                              "Chaotic", "Cute", "Unhinged", "Experimental", "Wholesome"],
    "Characters and relationships": ["Kuudere", "Deadpan characters", "Furry", "Kemono", "Animal characters",
                                     "Mascot characters", "Boys' love", "Shounen-ai", "Unusual friendships",
                                     "Dysfunctional relationships", "Strong character chemistry"],
    "Production characteristics": ["Retro", "Cel animation", "1980s anime", "1990s anime", "Early 2000s anime",
                                   "Obscure OVA", "Experimental animation", "Distinctive soundtrack",
                                   "Unusual art direction"],
}

# Library entry = one logical anime (all local releases collapse onto it).
# LIMITS-RESULTS[not-anime]: downloads that were not recognised as anime are listed in Review, not in the Library
ENTRY_SQL = """
WITH owned AS MATERIALIZED (
  SELECT coalesce(r.user_anime_id, r.auto_anime_id) AS anime_id,
         -- organized library copies (usually hardlinks) are not extra releases
         CASE WHEN sum(lr.kind != 'library') > 0 THEN sum(lr.kind != 'library') ELSE count(*) END AS n_releases,
         CASE WHEN sum(lr.kind != 'library') > 0 THEN sum(CASE WHEN lr.kind != 'library' THEN r.video_count END)
              ELSE sum(r.video_count) END AS n_videos,
         CASE WHEN sum(lr.kind != 'library') > 0 THEN sum(CASE WHEN lr.kind != 'library' THEN r.total_size END)
              ELSE sum(r.total_size) END AS bytes,
         max(r.last_seen) AS last_seen, min(r.first_seen) AS added,
         sum(r.status='present') AS n_present, sum(r.status!='present') AS n_unavailable,
         group_concat(DISTINCT lr.kind) AS root_kinds
  FROM releases r JOIN library_roots lr ON lr.id = r.root_id
  WHERE coalesce(r.user_class, r.auto_class) IN ('anime','probable')
    AND coalesce(r.user_anime_id, r.auto_anime_id) IS NOT NULL AND r.status != 'missing'
  GROUP BY 1
),
ids AS MATERIALIZED (SELECT anime_id FROM owned UNION SELECT anime_id FROM user_anime)
SELECT a.id, a.title, a.title_english, a.title_japanese, a.format, a.year, a.episodes, a.score,
       a.popularity_rank, a.franchise_id, a.thumbnail_url, a.picture_url, a.origin_country,
       o.n_releases, o.n_videos, o.bytes, o.added, o.n_present, o.n_unavailable, o.root_kinds,
       u.status, u.rating, u.favorite, u.not_interested, u.exclude_training, u.notes, u.episodes_watched, u.updated_at AS touched,
       (o.anime_id IS NOT NULL) AS owned
FROM ids JOIN anime a ON a.id = ids.anime_id
LEFT JOIN owned o ON o.anime_id = a.id
LEFT JOIN user_anime u ON u.anime_id = a.id
"""


@dataclass
class EntryFilter:
    text: str | None = None
    owned: bool | None = None
    status: str | None = None          # watch status or 'unwatched'
    min_rating: float | None = None
    favorite: bool | None = None
    tag_ids: Sequence[int] = ()
    decade: int | None = None
    format: str | None = None
    unrated: bool = False
    sort: str = "title"                # title year rating added score size recent progress left
    limit: int | None = None
    offset: int = 0


class Library:
    def __init__(self, db: Database, limits: LimitSettings | None = None):
        self.db = db
        self.limits = limits or LimitSettings()
        self.medium = db.kv_get("medium") or "anime"

    @property
    def _entry_sql(self) -> str:
        """ENTRY_SQL, with uncertain matches as well when the not-anime limit is off."""
        return ENTRY_SQL if self.limits.not_anime else ENTRY_SQL.replace("('anime','probable')",
                                                                         "('anime','probable','uncertain')")

    # ------------------------------------------------------------------ entries
    def entries(self, f: EntryFilter | None = None) -> list[dict]:
        f = f or EntryFilter()
        where, params = [], []
        if f.text:
            n = norm_title(f.text)
            where.append("(e.id IN (SELECT anime_id FROM anime_titles WHERE norm LIKE ?) OR e.title LIKE ?)")
            params += [f"%{n}%", f"%{f.text}%"]
        if f.owned is not None:
            where.append("e.owned = ?")
            params.append(int(f.owned))
        if f.status == "unwatched":
            where.append("coalesce(e.status,'') NOT IN ('completed','dropped','watching')")
        elif f.status:
            where.append("e.status = ?")
            params.append(f.status)
        if f.min_rating is not None:
            where.append("e.rating >= ?")
            params.append(f.min_rating)
        if f.unrated:
            where.append("e.rating IS NULL")
        if f.favorite is not None:
            where.append("coalesce(e.favorite,0) = ?")
            params.append(int(f.favorite))
        if f.decade:
            where.append("e.year BETWEEN ? AND ?")
            params += [f.decade, f.decade + 9]
        if f.format:
            where.append("e.format = ?")
            params.append(f.format)
        for t in f.tag_ids:
            where.append("(e.id IN (SELECT anime_id FROM user_tags WHERE tag_id=? AND polarity>=0) OR "
                         "e.id IN (SELECT anime_id FROM anime_tags WHERE tag_id=?))")
            params += [t, t]
        order = {"title": "e.title COLLATE NOCASE", "year": "e.year DESC, e.title",
                 "rating": "e.rating DESC NULLS LAST, e.title", "added": "e.added DESC NULLS LAST",
                 "score": "e.score DESC NULLS LAST", "size": "e.bytes DESC NULLS LAST, e.title COLLATE NOCASE",
                 "recent": "e.touched DESC NULLS LAST", "progress": "e.episodes_watched DESC NULLS LAST, e.title",
                 "left": "CASE WHEN e.episodes_watched>0 AND e.status IN ('watching','on_hold') "
                         "THEN e.episodes-e.episodes_watched END DESC NULLS LAST, e.title",
                 }.get(f.sort, "e.title COLLATE NOCASE")
        sql = f"SELECT * FROM ({self._entry_sql}) e"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += f" ORDER BY {order}"
        if f.limit:
            sql += f" LIMIT {int(f.limit)} OFFSET {int(f.offset)}"
        return [dict(r) for r in self.db.query(sql, params)]

    def entry(self, anime_id: int) -> dict | None:
        r = self.db.one(f"SELECT * FROM ({self._entry_sql}) e WHERE e.id=?", (anime_id,))
        if r is None:
            r = self.db.one("SELECT a.*, 0 AS owned FROM anime a WHERE id=?", (anime_id,))
        return dict(r) if r else None

    def details(self, anime_id: int) -> dict:
        a = self.db.one("SELECT * FROM anime WHERE id=?", (anime_id,))
        if a is None:
            return {}
        d = dict(a)
        d["user"] = dict(self.db.one("SELECT * FROM user_anime WHERE anime_id=?", (anime_id,)) or {})
        d["titles"] = [dict(r) for r in self.db.query("SELECT title, kind FROM anime_titles WHERE anime_id=?",
                                                       (anime_id,))]
        d["ids"] = [dict(r) for r in self.db.query("SELECT provider, provider_id FROM anime_ids WHERE anime_id=?",
                                                    (anime_id,))]
        d["provider_tags"] = [r[0] for r in self.db.query(
            "SELECT t.name FROM anime_tags x JOIN tags t ON t.id=x.tag_id WHERE x.anime_id=? "
            "ORDER BY x.score DESC, t.doc_freq", (anime_id,))]
        d["personal_tags"] = [dict(r) for r in self.db.query(
            "SELECT t.id, t.name, u.polarity, u.source, u.confirmed FROM user_tags u JOIN tags t ON t.id=u.tag_id "
            "WHERE u.anime_id=? ORDER BY t.name", (anime_id,))]
        d["studios"] = [r[0] for r in self.db.query(
            "SELECT s.name FROM anime_studios x JOIN studios s ON s.id=x.studio_id WHERE x.anime_id=? "
            "AND x.role='studio'", (anime_id,))]
        d["staff"] = [dict(r) for r in self.db.query(
            "SELECT s.name, x.role FROM anime_staff x JOIN staff s ON s.id=x.staff_id WHERE x.anime_id=? "
            "ORDER BY x.role", (anime_id,))]
        d["related"] = [dict(r) for r in self.db.query(
            "SELECT a.id, a.title, a.year, a.format, x.relation, "
            "EXISTS(SELECT 1 FROM release_effective r WHERE r.eff_anime_id=a.id AND r.status!='missing') AS owned "
            "FROM anime_relations x JOIN anime a ON a.id=x.related_id WHERE x.anime_id=? ORDER BY a.year",
            (anime_id,))]
        d["releases"] = [dict(r) for r in self.db.query(
            "SELECT id, path, name, status, video_count, total_size, torrent_hash, eff_class "
            "FROM release_effective WHERE eff_anime_id=? ORDER BY path", (anime_id,))]
        d["ratings"] = [dict(r) for r in self.db.query("SELECT * FROM provider_ratings WHERE anime_id=?",
                                                        (anime_id,))]
        return d

    # ------------------------------------------------------------- personal data
    def _ensure_user(self, ids: Iterable[int]) -> list[int]:
        ids = list(ids)
        self.db.executemany("INSERT OR IGNORE INTO user_anime(anime_id) VALUES (?)", [(i,) for i in ids])
        return ids

    def _update(self, ids: Iterable[int], **fields) -> int:
        with self.db.tx():
            ids = self._ensure_user(ids)
            sets = ", ".join(f"{k}=?" for k in fields) + ", updated_at=?"
            self.db.executemany(f"UPDATE user_anime SET {sets} WHERE anime_id=?",
                                [(*fields.values(), time.time(), i) for i in ids])
        return len(ids)

    def set_rating(self, ids: Iterable[int], rating: float | None) -> int:
        if rating is not None and not 0 <= rating <= 10:
            raise ValueError("rating must be 0..10")
        return self._update(ids, rating=rating)

    def set_status(self, ids: Iterable[int], status: str | None) -> int:
        if status is not None and status not in WATCH_STATUSES:
            raise ValueError(f"status must be one of {WATCH_STATUSES}")
        n = self._update(ids, status=status)
        if status == "completed":
            self.db.executemany("INSERT OR REPLACE INTO rec_decisions VALUES (?, 'watched', ?)",
                                [(i, time.time()) for i in ids])
        return n

    def set_favorite(self, ids: Iterable[int], fav: bool = True) -> int:
        return self._update(ids, favorite=int(fav))

    def set_not_interested(self, ids: Iterable[int], value: bool = True) -> int:
        return self._update(ids, not_interested=int(value))

    def set_exclude_training(self, ids: Iterable[int], value: bool = True) -> int:
        return self._update(ids, exclude_training=int(value))

    def set_notes(self, anime_id: int, notes: str) -> None:
        self._update([anime_id], notes=notes)

    def mark_episode(self, anime_id: int, episode: float, watched: bool = True) -> None:
        if watched:
            self.db.execute("INSERT OR REPLACE INTO watch_progress VALUES (?,?,?)", (anime_id, episode, time.time()))
        else:
            self.db.execute("DELETE FROM watch_progress WHERE anime_id=? AND episode=?", (anime_id, episode))
        n = self.db.scalar("SELECT count(*) FROM watch_progress WHERE anime_id=?", (anime_id,))
        self._update([anime_id], episodes_watched=n)
        if watched:
            self._follow_progress(anime_id, n)

    def _follow_progress(self, anime_id: int, n: int) -> None:
        """Status follows what you actually watch (dropped / on hold are left alone)."""
        total = self.db.scalar("SELECT episodes FROM anime WHERE id=?", (anime_id,))
        status = self.db.scalar("SELECT status FROM user_anime WHERE anime_id=?", (anime_id,))
        if status in (None, "plan_to_watch", "watching"):
            new = "completed" if total and n >= total else "watching"
            if new != status:
                self.set_status([anime_id], new)

    def record_watched(self, anime_id: int, episodes: dict[float, float]) -> int:
        """Add episodes watched elsewhere, {number: when}. Only ever adds: what is recorded
        already keeps its date, and a higher progress count stays. Returns how many were new."""
        with self.db.tx():
            have = {r[0] for r in self.db.query("SELECT episode FROM watch_progress WHERE anime_id=?", (anime_id,))}
            new = [(anime_id, e, at) for e, at in episodes.items() if e not in have]
            if new:
                self.db.executemany("INSERT INTO watch_progress VALUES (?,?,?)", new)
                n = len(have) + len(new)
                before = self.db.scalar("SELECT episodes_watched FROM user_anime WHERE anime_id=?", (anime_id,)) or 0
                self._update([anime_id], episodes_watched=max(n, before))
                self._follow_progress(anime_id, n)
        return len(new)

    # ---------------------------------------------------------------------- tags
    def ensure_starter_tags(self) -> None:
        if self.db.scalar("SELECT count(*) FROM tags WHERE origin='personal'"):
            return
        for group, names in STARTER_TAGS.items():
            for n in names:
                self.create_tag(n, group)

    def create_tag(self, name: str, group: str | None = None, weight: float = 1.0) -> int:
        n = norm_tag(name)
        self.db.execute("INSERT OR IGNORE INTO tags(name, norm, origin, group_name, weight) VALUES (?,?, 'personal', ?, ?)",
                        (name.strip(), n, group, weight))
        return self.db.scalar("SELECT id FROM tags WHERE norm=? AND origin='personal'", (n,))

    def tags(self, origin: str | None = "personal") -> list[dict]:
        q = ("SELECT t.*, (SELECT count(*) FROM user_tags u WHERE u.tag_id=t.id) AS uses FROM tags t "
             "WHERE merged_into IS NULL")
        params: list = []
        if origin:
            q += " AND origin=?"
            params.append(origin)
        return [dict(r) for r in self.db.query(q + " ORDER BY group_name, name", params)]

    def rename_tag(self, tag_id: int, name: str) -> None:
        self.db.execute("UPDATE tags SET name=?, norm=? WHERE id=? AND origin='personal'",
                        (name.strip(), norm_tag(name), tag_id))

    def set_tag_props(self, tag_id: int, *, group: str | None = None, weight: float | None = None) -> None:
        if group is not None:
            self.db.execute("UPDATE tags SET group_name=? WHERE id=?", (group or None, tag_id))
        if weight is not None:
            self.db.execute("UPDATE tags SET weight=? WHERE id=?", (weight, tag_id))

    def merge_tags(self, src_id: int, dst_id: int) -> None:
        with self.db.tx():
            self.db.execute("INSERT OR IGNORE INTO user_tags(anime_id, tag_id, polarity, source, confirmed, created_at) "
                            "SELECT anime_id, ?, polarity, source, confirmed, created_at FROM user_tags WHERE tag_id=?",
                            (dst_id, src_id))
            self.db.execute("DELETE FROM user_tags WHERE tag_id=?", (src_id,))
            self.db.execute("UPDATE tags SET merged_into=? WHERE id=?", (dst_id, src_id))

    def delete_tag(self, tag_id: int) -> None:
        self.db.execute("DELETE FROM tags WHERE id=? AND origin='personal'", (tag_id,))

    def tag(self, anime_ids: Iterable[int], tag_id: int, polarity: int = 1, *, suggested: bool = False) -> int:
        rows = [(a, tag_id, polarity, "suggested" if suggested else "user", int(not suggested), time.time())
                for a in anime_ids]
        self.db.executemany(
            "INSERT INTO user_tags(anime_id, tag_id, polarity, source, confirmed, created_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(anime_id, tag_id) DO UPDATE SET polarity=excluded.polarity, "
            "source=CASE WHEN excluded.source='user' THEN 'user' ELSE user_tags.source END, "
            "confirmed=max(user_tags.confirmed, excluded.confirmed)", rows)
        return len(rows)

    def untag(self, anime_ids: Iterable[int], tag_id: int) -> int:
        ids = list(anime_ids)
        self.db.executemany("DELETE FROM user_tags WHERE anime_id=? AND tag_id=?", [(a, tag_id) for a in ids])
        return len(ids)

    def confirm_suggestion(self, anime_id: int, tag_id: int) -> None:
        self.db.execute("UPDATE user_tags SET confirmed=1, source='user' WHERE anime_id=? AND tag_id=?",
                        (anime_id, tag_id))

    def suggest_tags(self, anime_id: int, limit: int = 5) -> list[dict]:
        """Suggest personal tags: personal tags whose name matches a provider tag of
        this anime, or that co-occur with this anime's provider tags across the
        user's own tagging history. Stored as unconfirmed suggestions only on request."""
        prov = {r[0] for r in self.db.query(
            "SELECT t.norm FROM anime_tags x JOIN tags t ON t.id=x.tag_id WHERE x.anime_id=?", (anime_id,))}
        have = {r[0] for r in self.db.query("SELECT tag_id FROM user_tags WHERE anime_id=?", (anime_id,))}
        out = []
        for t in self.tags("personal"):
            if t["id"] in have:
                continue
            score = 0.0
            if t["norm"] in prov:
                score += 1.0
            co = self.db.query(
                "SELECT tt.norm, count(*) c FROM user_tags u JOIN anime_tags x ON x.anime_id=u.anime_id "
                "JOIN tags tt ON tt.id=x.tag_id WHERE u.tag_id=? AND u.polarity>0 GROUP BY 1 ORDER BY c DESC LIMIT 30",
                (t["id"],))
            if co:
                total = max(c["c"] for c in co)
                score += sum(c["c"] / total for c in co if c["norm"] in prov) / 10
            if score >= 0.3:
                out.append({"tag_id": t["id"], "name": t["name"], "score": round(score, 2)})
        return sorted(out, key=lambda x: -x["score"])[:limit]

    # ------------------------------------------------------------------ feedback
    def feedback(self, anime_id: int | None, kind: str, target: str | None = None, context: dict | None = None) -> int:
        if kind not in FEEDBACK_KINDS:
            raise ValueError(kind)
        fid = self.db.execute("INSERT INTO feedback(anime_id, kind, target, context) VALUES (?,?,?,?)",
                              (anime_id, kind, target, jdump(context) if context else None)).lastrowid
        now = time.time()
        if kind in ("loved", "liked") and anime_id:
            self._ensure_user([anime_id])
            if kind == "loved":
                self.set_favorite([anime_id])
        elif kind == "not_interested" and anime_id:
            self.set_not_interested([anime_id])
            self.db.execute("INSERT OR REPLACE INTO rec_decisions VALUES (?, 'rejected', ?)", (anime_id, now))
        elif kind == "reject" and anime_id:
            self.db.execute("INSERT OR REPLACE INTO rec_decisions VALUES (?, 'rejected', ?)", (anime_id, now))
        elif kind == "accept" and anime_id:
            self.db.execute("INSERT OR REPLACE INTO rec_decisions VALUES (?, 'accepted', ?)", (anime_id, now))
        elif kind == "save_later" and anime_id:
            self.db.execute("INSERT OR REPLACE INTO rec_decisions VALUES (?, 'watchlist', ?)", (anime_id, now))
            self.set_status([anime_id], "plan_to_watch")
        elif kind == "watched" and anime_id:
            self.db.execute("INSERT OR REPLACE INTO rec_decisions VALUES (?, 'watched', ?)", (anime_id, now))
            self._update([anime_id], status="completed")
        elif kind == "dropped" and anime_id:
            self._update([anime_id], status="dropped")
        elif kind == "non_anime" and anime_id:
            self.db.execute("INSERT OR REPLACE INTO rec_decisions VALUES (?, 'non_anime', ?)", (anime_id, now))
        elif kind == "hide_franchise":
            fr = target or str(self.db.scalar("SELECT franchise_id FROM anime WHERE id=?", (anime_id,)))
            self.db.execute("INSERT OR IGNORE INTO hidden(kind, value) VALUES ('franchise', ?)", (fr,))
        elif kind == "hide_tag" and target:
            self.db.execute("INSERT OR IGNORE INTO hidden(kind, value) VALUES ('tag', ?)", (target,))
        return fid

    def undo_last_feedback(self) -> dict | None:
        r = self.db.one("SELECT * FROM feedback WHERE undone=0 ORDER BY id DESC LIMIT 1")
        if r is None:
            return None
        self.db.execute("UPDATE feedback SET undone=1 WHERE id=?", (r["id"],))
        k, aid = r["kind"], r["anime_id"]
        if k in ("reject", "accept", "save_later", "watched", "non_anime", "not_interested") and aid:
            self.db.execute("DELETE FROM rec_decisions WHERE anime_id=?", (aid,))
            if k == "not_interested":
                self.set_not_interested([aid], False)
            if k in ("save_later", "accept"):
                self.db.execute("UPDATE user_anime SET status=NULL WHERE anime_id=? AND status='plan_to_watch'", (aid,))
            if k == "watched":
                self.db.execute("UPDATE user_anime SET status=NULL WHERE anime_id=? AND status='completed'", (aid,))
        elif k == "hide_franchise":
            fr = r["target"] or str(self.db.scalar("SELECT franchise_id FROM anime WHERE id=?", (aid,)))
            self.db.execute("DELETE FROM hidden WHERE kind='franchise' AND value=?", (fr,))
        elif k == "hide_tag":
            self.db.execute("DELETE FROM hidden WHERE kind='tag' AND value=?", (r["target"],))
        elif k == "loved" and aid:
            self.set_favorite([aid], False)
        return dict(r)

    def reset_decision(self, anime_id: int) -> None:
        self.db.execute("DELETE FROM rec_decisions WHERE anime_id=?", (anime_id,))
        self.set_not_interested([anime_id], False)

    # -------------------------------------------------- classification review
    def review_queue(self, states: Sequence[str] = ("needs_review",), classes: Sequence[str] | None = None,
                     limit: int | None = None, group_by_show: bool = False) -> list[dict]:
        q = ("SELECT r.*, a.title AS anime_title, a.year AS anime_year, a.format AS anime_format "
             "FROM release_effective r LEFT JOIN anime a ON a.id=r.eff_anime_id WHERE r.status!='missing'")
        params: list = []
        if states:
            q += f" AND r.review_state IN ({','.join('?' * len(states))})"
            params += list(states)
        if classes:
            q += f" AND r.eff_class IN ({','.join('?' * len(classes))})"
            params += list(classes)
        q += (" ORDER BY coalesce(a.title, r.name) COLLATE NOCASE, r.name" if group_by_show
              else " ORDER BY r.auto_confidence DESC, r.name")
        if limit:
            q += f" LIMIT {int(limit)}"
        out = []
        for r in self.db.query(q, params):
            d = dict(r)
            d["reasons"] = jload(d.pop("auto_reasons"), [])
            d["candidates"] = jload(d["candidates"], [])
            out.append(d)
        return out

    last_propagated = 0

    def correct_release(self, release_ids: Iterable[int], *, anime_id: int | None = None,
                        cls: str | None = None, category: str | None = None) -> int:
        """User correction. ``last_propagated`` tells how many *other* releases a
        non-anime verdict was also applied to."""
        ids = list(release_ids)
        wrong_matches: set[int] = set()
        self.last_propagated = 0
        with self.db.tx():
            for rid in ids:
                if anime_id is not None:
                    self.db.execute("UPDATE releases SET user_anime_id=?, user_class=coalesce(?, 'anime'), "
                                    "review_state='confirmed' WHERE id=?", (anime_id, cls, rid))
                elif cls is not None:
                    if cls in ("non_anime", "ignored"):
                        matched = self.db.scalar("SELECT coalesce(user_anime_id, auto_anime_id) FROM releases "
                                                 "WHERE id=?", (rid,))
                        if matched:
                            wrong_matches.add(matched)
                    self.db.execute("UPDATE releases SET user_class=?, user_category=coalesce(?, user_category), "
                                    "review_state='confirmed', user_anime_id=CASE WHEN ?='non_anime' THEN NULL "
                                    "ELSE user_anime_id END WHERE id=?", (cls, category, cls, rid))
            # "Not anime" is about the *match*: apply it to every other release that was
            # automatically matched to the same catalog entry, and remember it as a rule
            # (visible/removable via `animehound rules`) so future releases follow suit.
            for aid in wrong_matches:
                self.db.execute("INSERT OR IGNORE INTO exclusion_rules(level, pattern, action, note) "
                                "VALUES ('title', ?, 'force_non_anime', 'marked not anime in review')", (str(aid),))
                cur = self.db.execute(
                    "UPDATE releases SET user_class='non_anime', review_state='confirmed' WHERE user_class IS NULL "
                    "AND user_anime_id IS NULL AND auto_anime_id=?", (aid,))
                self.last_propagated += cur.rowcount
        return len(ids)

    def confirm_releases(self, release_ids: Iterable[int]) -> int:
        """Accept the automatic verdict (copies it into the user override columns)."""
        ids = list(release_ids)
        self.db.executemany("UPDATE releases SET user_class=CASE WHEN auto_class='probable' THEN 'anime' "
                            "ELSE auto_class END, user_anime_id=coalesce(user_anime_id, auto_anime_id), "
                            "review_state='confirmed' WHERE id=?", [(i,) for i in ids])
        return len(ids)

    def same_show_queued(self, release_ids: Iterable[int]) -> list[int]:
        """Releases still waiting for review that are matched to the same title(s)
        as ``release_ids`` (e.g. all single-episode files of one show)."""
        ids = list(release_ids)
        if not ids:
            return []
        q = ",".join("?" * len(ids))
        return [r[0] for r in self.db.query(
            "SELECT id FROM release_effective WHERE status!='missing' AND review_state IN ('needs_review','pending') "
            "AND eff_class IN ('probable','uncertain') AND eff_anime_id IN "
            f"(SELECT eff_anime_id FROM release_effective WHERE id IN ({q}) AND eff_anime_id IS NOT NULL) "
            f"UNION SELECT id FROM releases WHERE id IN ({q})", ids + ids)]

    def clear_correction(self, release_ids: Iterable[int]) -> None:
        self.db.executemany("UPDATE releases SET user_class=NULL, user_anime_id=NULL, user_category=NULL, "
                            "review_state='pending' WHERE id=?", [(i,) for i in release_ids])

    def add_rule(self, level: str, pattern: str, action: str = "exclude", note: str | None = None) -> int:
        if level not in ("file", "directory", "title", "franchise", "glob", "regex", "category"):
            raise ValueError(level)
        if level == "regex":
            import re
            re.compile(pattern)
        self.db.execute("INSERT OR IGNORE INTO exclusion_rules(level, pattern, action, note) VALUES (?,?,?,?)",
                        (level, pattern, action, note))
        return self.db.scalar("SELECT id FROM exclusion_rules WHERE level=? AND pattern=? AND action=?",
                              (level, pattern, action))

    def rules(self) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT * FROM exclusion_rules ORDER BY id")]

    def delete_rule(self, rule_id: int) -> None:
        self.db.execute("DELETE FROM exclusion_rules WHERE id=?", (rule_id,))

    # ------------------------------------------------------------ external pages
    URL_TEMPLATES = [
        ("mal", "MyAnimeList", "https://myanimelist.net/anime/{}"),
        ("anilist", "AniList", "https://anilist.co/anime/{}"),
        ("anidb", "AniDB", "https://anidb.net/anime/{}"),
        ("kitsu", "Kitsu", "https://kitsu.app/anime/{}"),
        ("ann", "Anime News Network", "https://www.animenewsnetwork.com/encyclopedia/anime.php?id={}"),
        ("animeplanet", "Anime-Planet", "https://www.anime-planet.com/anime/{}"),
        ("anisearch", "aniSearch", "https://www.anisearch.com/anime/{}"),
        ("livechart", "LiveChart", "https://www.livechart.me/anime/{}"),
        ("simkl", "Simkl", "https://simkl.com/anime/{}"),
    ]
    MANGA_URLS = [
        ("mangabaka", "MangaBaka", "https://mangabaka.org/{}"),
        ("mal", "MyAnimeList", "https://myanimelist.net/manga/{}"),
        ("anilist", "AniList", "https://anilist.co/manga/{}"),
        ("mangaupdates", "MangaUpdates", "https://www.mangaupdates.com/series/{}"),
        ("kitsu", "Kitsu", "https://kitsu.app/manga/{}"),
        ("animeplanet", "Anime-Planet", "https://www.anime-planet.com/manga/{}"),
    ]

    def external_links(self, anime_id: int) -> list[tuple[str, str]]:
        """(site, url) for every known provider id, best first. Includes ids from
        thin duplicate entries of the same work."""
        ids: dict[str, str] = {}
        for prov, pid in self.db.query(
                "SELECT provider, provider_id FROM anime_ids WHERE anime_id=? OR anime_id IN "
                "(SELECT id FROM anime WHERE duplicate_of=?) OR anime_id=(SELECT duplicate_of FROM anime WHERE id=?)",
                (anime_id, anime_id, anime_id)):
            ids.setdefault(prov, pid)
        from urllib.parse import quote
        sites = self.MANGA_URLS if self.medium == "manga" else self.URL_TEMPLATES
        return [(name, tpl.format(quote(str(ids[p]), safe=""))) for p, name, tpl in sites if p in ids]

    def best_url(self, anime_id: int) -> str | None:
        links = self.external_links(anime_id)
        if links:
            return links[0][1]
        from urllib.parse import quote
        title = self.db.scalar("SELECT title FROM anime WHERE id=?", (anime_id,))
        return f"https://myanimelist.net/{'manga' if self.medium == 'manga' else 'anime'}.php?q={quote(title)}" if title else None

    # ------------------------------------------------------------ catalog search
    # LIMITS-RESULTS[list-length]: the closest matches only (20, or 25 to 40 where a screen asks for more)
    def search_catalog(self, text: str, limit: int = 20) -> list[dict]:
        if not self.limits.list_length and limit > 1:        # 1 = "the title that is meant", not a list
            limit = 1000
        from ..catalog.match import TitleMatcher
        from ..parsing import ParsedRelease
        m = TitleMatcher(self.db)
        pr = ParsedRelease(raw=text, title=text, title_candidates=[text])
        res = m.match(pr, limit=limit)
        return [{"id": c.anime_id, "title": c.title, "year": c.year, "format": c.format,
                 "score": round(c.score, 3), "matched": c.matched_title} for c in res]

    def stats(self) -> dict:
        s = {r["c"]: r["n"] for r in self.db.query(
            "SELECT eff_class c, count(*) n FROM release_effective WHERE status!='missing' GROUP BY 1")}
        return {
            "catalog": self.db.scalar("SELECT count(*) FROM anime"),
            "releases": sum(s.values()), "by_class": s,
            "library_anime": self.db.scalar(f"SELECT count(*) FROM ({ENTRY_SQL}) e WHERE owned"),
            "rated": self.db.scalar("SELECT count(*) FROM user_anime WHERE rating IS NOT NULL"),
            "review_pending": self.db.scalar("SELECT count(*) FROM releases WHERE review_state='needs_review'"),
            "unavailable": self.db.scalar("SELECT count(*) FROM releases WHERE status='unavailable'"),
            "plans_pending": self.db.scalar("SELECT count(*) FROM plans WHERE status IN ('draft','approved')"),
        }
