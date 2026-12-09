"""Optional local AI: natural-language discovery queries and text embeddings.

Grounding rules:
* An LLM only *translates* a request into structured recommender parameters.
  Every title it mentions is resolved against the local catalog; every tag
  is validated against the known tag vocabulary; anything unresolvable is
  dropped. Results always come from the recommender, never from the model.
* The LLM never authorizes filesystem operations (no code path exists).
* Everything works without AI: a rule-based parser handles common queries.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any

import httpx
import numpy as np

from ..catalog.normalize import norm_tag
from ..recommend.engine import RecParams
from ..recommend.features import load_features

FORMAT_WORDS = {"ova": "OVA", "ovas": "OVA", "oav": "OVA", "movie": "MOVIE", "movies": "MOVIE", "film": "MOVIE",
                "films": "MOVIE", "ona": "ONA", "special": "SPECIAL", "specials": "SPECIAL", "tv": "TV",
                "short": "SPECIAL", "shorts": "SPECIAL", "series": "TV"}
MOOD_EXPANSIONS = {
    "disturbing": ["psychological", "horror", "gore", "tragedy"],
    "dark": ["psychological", "tragedy", "dark fantasy"],
    "cozy": ["iyashikei", "slice of life", "cozy"],
    "cute": ["cute", "moe"],
    "funny": ["comedy"],
    "weird": ["surreal", "absurdity", "experimental"],
    "surreal": ["surreal"],
    "sad": ["tragedy", "melancholic"],
    "animal": ["animal characters", "anthropomorphic", "animals"],
    "animals": ["animal characters", "anthropomorphic", "animals"],
    "deadpan": ["deadpan"],
    "supernatural": ["supernatural"],
}


class AIClient:
    """Minimal OpenAI-compatible client (Ollama, llama.cpp server, LM Studio, vLLM...)."""

    def __init__(self, endpoint: str, model: str, embedding_model: str | None = None, timeout: float = 60,
                 api_key: str | None = None):
        self.endpoint = endpoint.rstrip("/")
        self.model = model
        self.embedding_model = embedding_model
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.http = httpx.Client(timeout=timeout, headers=headers)

    @classmethod
    def from_app(cls, app) -> "AIClient":
        """Local endpoints need no key; hosted OpenAI-compatible ones (free tiers
        included) read ``[ai] api_key`` from secrets.toml. Only the query text or
        catalog text is sent -- never paths, filenames or ratings."""
        ai = app.settings.ai
        key = (app.secrets.get("ai") or {}).get("api_key")
        return cls(ai.endpoint, ai.model, ai.embedding_model, api_key=key)

    def available(self) -> bool:
        try:
            return self.http.get(f"{self.endpoint}/models", timeout=3).status_code < 500
        except httpx.HTTPError:
            return False

    def chat_json(self, system: str, user: str) -> dict | None:
        r = self.http.post(f"{self.endpoint}/chat/completions", json={
            "model": self.model, "temperature": 0, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        r.raise_for_status()
        txt = r.json()["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", txt, re.S)
        return json.loads(m.group(0)) if m else None

    def embed(self, texts: list[str]) -> list[list[float]]:
        r = self.http.post(f"{self.endpoint}/embeddings", json={"model": self.embedding_model, "input": texts})
        r.raise_for_status()
        return [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]


SYSTEM_PROMPT = """You convert an anime discovery request into JSON parameters for a local recommender.
Output ONLY a JSON object with these optional keys:
mode: one of general, more_like, hidden_gems, retro, obscure_ova, deep_cuts, mood, experimental, rediscover, complete
similar_to: list of anime titles the user mentions (exact names as written)
mood_tags: list of short thematic tags (e.g. "psychological", "surreal comedy", "animal characters", "deadpan")
exclude_tags: list of tags to avoid
formats: subset of TV, MOVIE, OVA, ONA, SPECIAL
year_min, year_max: integers
obscurity: one of any, less_mainstream, hidden_gems, obscure, deep_cuts, extremely_obscure
Never invent anime titles, staff or facts. Do not answer the request yourself."""


def heuristic_params(app, q: str) -> dict[str, Any]:
    ql = q.lower()
    out: dict[str, Any] = {}
    m = re.search(r"((?:19|20)\d{2})\s*(?:-|–|to|until)\s*((?:19|20)\d{2})", ql)
    if m:
        out["year_min"], out["year_max"] = int(m.group(1)), int(m.group(2))
    for d in re.findall(r"\b((?:19|20)\d0)s\b", ql):
        out.setdefault("decades", []).append(int(d))
    for d in re.findall(r"\b([5-9]0)s\b", ql):
        out.setdefault("decades", []).append(1900 + int(d))
    fm = sorted({FORMAT_WORDS[w] for w in re.findall(r"[a-z]+", ql) if w in FORMAT_WORDS and w not in ("series", "tv")})
    if fm:
        out["formats"] = fm
    if re.search(r"\b(obscure|forgotten|overlooked|niche|without (?:recommending )?(?:obvious )?mainstream)\b", ql):
        out["obscurity"] = "obscure"
    elif re.search(r"\bhidden gems?\b", ql):
        out["obscurity"] = "hidden_gems"
    sim = re.findall(r"(?:similar to|like|resembling|in the vein of)\s+(.+?)(?:,| but | without | with |$)", q,
                     re.I)
    if sim:
        out["similar_to"] = [s.strip(" .!?\"'") for s in sim]
    tags = []
    for w, exp in MOOD_EXPANSIONS.items():
        if re.search(rf"\b{w}\b", ql):
            tags += exp
    F = load_features(app.db)
    words = re.findall(r"[a-z][a-z'\-]+", ql)
    for n in (3, 2, 1):
        for i in range(len(words) - n + 1):
            phrase = " ".join(words[i:i + n])
            if norm_tag(phrase) in F.tag_norm_col and phrase not in {"anime", "find", "with", "show", "like", "me",
                                                                       "all", "my", "the", "and", "more"}:
                tags.append(phrase)
    if tags:
        out["mood_tags"] = list(dict.fromkeys(tags))
    if re.search(r"\b(already own|i own|in my (?:library|collection))\b", ql) and "unwatched" in ql:
        out["mode"] = "rediscover"
    elif re.search(r"\bmissing (?:installments?|sequels?|entries)\b", ql):
        out["mode"] = "complete"
    elif out.get("similar_to"):
        out["mode"] = "more_like"
    elif out.get("formats") and out.get("obscurity"):
        out["mode"] = "obscure_ova"
    elif out.get("mood_tags"):
        out["mode"] = "mood"
    return out


def ground(app, raw: dict[str, Any]) -> tuple[RecParams, list[str]]:
    """Validate model/heuristic output against the catalog; drop anything unknown."""
    notes = []
    F = load_features(app.db)
    seeds = []
    for t in raw.get("similar_to", []) or []:
        hits = app.library.search_catalog(str(t), limit=1)
        if hits and hits[0]["score"] >= 0.85:
            seeds.append(hits[0]["id"])
        else:
            notes.append(f"could not find '{t}' in the catalog; ignored")
    tags = [t for t in (raw.get("mood_tags") or []) if norm_tag(str(t)) in F.tag_norm_col]
    dropped = [t for t in (raw.get("mood_tags") or []) if t not in tags]
    if dropped:
        notes.append(f"unknown tags ignored: {', '.join(map(str, dropped))}")
    mode = raw.get("mode") or ("more_like" if seeds else "mood" if tags else "general")
    if mode == "more_like" and not seeds:
        mode = "mood" if tags else "general"
    p = RecParams(
        mode=mode if mode in RecParams.model_fields["mode"].annotation.__args__ else "general",
        count=int(raw.get("count", 50)), seed_anime=seeds, mood_tags=tags,
        exclude_tags=[t for t in raw.get("exclude_tags", []) or [] if norm_tag(str(t)) in F.tag_norm_col],
        formats=[f for f in raw.get("formats", []) or [] if f in ("TV", "MOVIE", "OVA", "ONA", "SPECIAL")],
        decades=[int(d) for d in raw.get("decades", []) or []],
        year_min=raw.get("year_min"), year_max=raw.get("year_max"),
        obscurity=raw.get("obscurity") if raw.get("obscurity") in (
            "any", "mainstream", "less_mainstream", "hidden_gems", "obscure", "deep_cuts", "extremely_obscure")
        else "any",
        include_owned_unwatched=mode == "rediscover")
    if mode == "more_like" and tags:
        p.weights = {"tag_affinity": 1.2}
    return p, notes


def nl_query(app, query: str, use_llm: bool = True) -> dict:
    raw = heuristic_params(app, query)
    used = "rules"
    ai = app.settings.ai
    if use_llm and ai.enabled:
        try:
            cl = AIClient.from_app(app)
            got = cl.chat_json(SYSTEM_PROMPT, query)
            if got:
                # merge: rule-detected numeric constraints win over model guesses
                merged = {**got, **{k: v for k, v in raw.items() if k in ("year_min", "year_max", "decades")}}
                raw, used = merged, "llm+rules"
        except (httpx.HTTPError, ValueError, KeyError) as e:
            raw["_llm_error"] = str(e)
    p, notes = ground(app, raw)
    res = app.recommender().run(p)
    note = " ".join(x for x in [res.note, *notes] if x) or None
    return {"params": p.model_dump(exclude_defaults=True) | {"parser": used}, "items": res.items,
            "run_id": res.run_id, "note": note}


# ---------------------------------------------------------------------------
# Embeddings (semantic similarity)
# ---------------------------------------------------------------------------

def embedding_text(db, anime_id: int) -> str:
    a = db.one("SELECT title, title_english, synopsis, format, year FROM anime WHERE id=?", (anime_id,))
    tags = [r[0] for r in db.query("SELECT t.name FROM anime_tags x JOIN tags t ON t.id=x.tag_id WHERE x.anime_id=? "
                                   "ORDER BY x.score DESC LIMIT 25", (anime_id,))]
    recs = [r[0] for r in db.query("SELECT a.title FROM anime_recs r JOIN anime a ON a.id=r.rec_anime_id "
                                   "WHERE r.anime_id=? ORDER BY r.weight DESC LIMIT 5", (anime_id,))]
    return (f"{a['title']} ({a['title_english'] or ''}) {a['format']} {a['year'] or ''}. "
            f"Themes: {', '.join(tags)}. {(a['synopsis'] or '')[:1500]} Related: {', '.join(recs)}")


def build_embeddings(app, anime_ids: list[int] | None = None, batch: int = 32, progress=None, cancel=None) -> int:
    ai = app.settings.ai
    cl = AIClient.from_app(app)
    db = app.db
    if anime_ids is None:
        anime_ids = [r[0] for r in db.query(
            "SELECT DISTINCT a FROM (SELECT eff_anime_id a FROM release_effective WHERE eff_anime_id IS NOT NULL "
            "UNION SELECT anime_id FROM user_anime UNION SELECT anime_id FROM rec_items)")]
    todo = []
    for a in anime_ids:
        txt = embedding_text(db, a)
        sig = hashlib.blake2b(txt.encode(), digest_size=8).hexdigest()
        if db.scalar("SELECT text_sig FROM embeddings WHERE anime_id=? AND model=?", (a, ai.embedding_model)) != sig:
            todo.append((a, txt, sig))
    n = 0
    for k in range(0, len(todo), batch):
        if cancel and cancel():
            break
        chunk = todo[k:k + batch]
        vecs = cl.embed([t for _, t, _ in chunk])
        with db.tx():
            for (a, _, sig), v in zip(chunk, vecs):
                arr = np.asarray(v, dtype=np.float16)
                db.execute("INSERT OR REPLACE INTO embeddings VALUES (?,?,?,?,?,?)",
                           (a, ai.embedding_model, len(arr), arr.tobytes(), sig, time.time()))
                n += 1
        if progress:
            progress(min(k + batch, len(todo)), len(todo))
    return n
