"""Export application data and import watch lists into the local library."""

import logging
import os
import tarfile
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from ..config import atomic_write_text
from ..core import App
from ..db import Database, jdump, jload
from ..library.collection import Duplicates, SmartCollections, franchise_gaps, incomplete_series
from ..recommend.engine import run_items
from .formats import (
    Row,
    parse_anilist_json,
    parse_mal_xml,
    to_csv,
    to_html,
    to_json,
    to_mal_xml,
    to_markdown_table,
    to_text,
)

_LOG = logging.getLogger(__name__)
_TABLE_FORMATS = {"csv": to_csv, "md": to_markdown_table, "txt": to_text}
_FORCED_FORMATS = {"mal": "xml", "anilist": "json", "collections": "json", "backup": "tar.gz"}
_ANILIST_STATUS = {
    "watching": "CURRENT",
    "completed": "COMPLETED",
    "on_hold": "PAUSED",
    "dropped": "DROPPED",
    "plan_to_watch": "PLANNING",
}


def _provider_ids(db: Database, anime_id: int) -> Row:
    return dict(db.query(
        "SELECT provider || '_id', CAST(min(provider_id) AS INTEGER) FROM anime_ids "
        "WHERE anime_id=? AND provider IN ('mal', 'anilist') GROUP BY provider",
        (anime_id,),
    ))


def _anime_metadata(app: App, anime_id: int, title: str) -> Row:
    ids = _provider_ids(app.db, anime_id)
    title_q = quote(title, safe="")
    return {
        "mal_id": ids.get("mal_id"),
        "anilist_id": ids.get("anilist_id"),
        "links": {
            name: template.replace("{title_q}", title_q)
            for name, template in app.settings.external_links.items()
        },
    }


def _library_rows(app: App) -> list[Row]:
    rows = app.library.entries()
    for row in rows:
        row.update(_anime_metadata(app, row["id"], row["title"]))
        row["personal_tags"] = [name for (name,) in app.db.query(
            "SELECT t.name FROM user_tags u JOIN tags t ON t.id=u.tag_id "
            "WHERE u.anime_id=? AND t.origin='personal' ORDER BY t.name", (row["id"],),
        )]
    return rows


def _recommendation_rows(app: App, run_id: int | None) -> list[Row]:
    if run_id is None:
        run_id = app.db.scalar("SELECT max(id) FROM rec_runs")
    if run_id is None:
        return []
    created_at = app.db.scalar("SELECT created_at FROM rec_runs WHERE id=?", (run_id,))
    rows = []
    fields = ("run_id", "rank", "anime_id", "title", "year", "format", "score", "status", "decided_at")
    for item in run_items(app.db, run_id):
        explanation = item["explanation"]
        row = {field: item[field] for field in fields}
        row["created_at"] = created_at
        row["reasons"] = " | ".join(explanation.get("reasons", []))
        row["matching_tags"] = explanation.get("matching_tags", [])
        row.update(_anime_metadata(app, item["anime_id"], item["title"]))
        rows.append(row)
    return rows


def _plan_rows(db: Database, plan_id: int | None) -> list[Row]:
    if plan_id is None:
        plan_id = db.scalar("SELECT max(id) FROM plans")
    rows = [dict(row) for row in db.query(
        "SELECT i.id, i.plan_id, i.anime_id, a.title, p.created_at, i.source_path AS source, "
        "i.dest_path AS dest, i.operation, i.status, i.size, i.extra_bytes, i.warnings, "
        "i.conflict, i.torrent, i.error FROM plan_items i "
        "JOIN plans p ON p.id=i.plan_id LEFT JOIN anime a ON a.id=i.anime_id "
        "WHERE i.plan_id=? ORDER BY i.id", (plan_id,),
    )]
    for row in rows:
        row["warnings"] = jload(row["warnings"], [])
        row["torrent"] = jload(row["torrent"])
    return rows


def _missing_rows(db: Database) -> list[Row]:
    rows = [{"kind": "incomplete_series", **series} for series in incomplete_series(db)]
    for gap in franchise_gaps(db):
        for member in gap["missing"]:
            rows.append({
                "kind": "franchise_gap",
                "anime_id": member["id"],
                "title": member["title"],
                "year": member["year"],
                "format": member["format"],
                "expected": member["episodes"],
                "franchise_id": gap["franchise_id"],
                "have": gap["have"],
            })
    return rows


def _user_list(db: Database, provider: str) -> list[Row]:
    rows = []
    for row in db.query(
        "SELECT u.anime_id, a.title, u.status, u.rating, u.episodes_watched "
        "FROM user_anime u JOIN anime a ON a.id=u.anime_id ORDER BY a.title COLLATE NOCASE, a.id"
    ):
        ids = _provider_ids(db, row["anime_id"])
        if f"{provider}_id" not in ids:
            continue
        status = row["status"] or "plan_to_watch"
        score = row["rating"] or 0
        progress = row["episodes_watched"] or 0
        if provider == "mal":
            rows.append({
                "mal_id": ids["mal_id"], "title": row["title"], "status": status,
                "score": round(score), "episodes_watched": progress,
            })
        else:
            rows.append({
                "anilist_id": ids["anilist_id"], "mal_id": ids.get("mal_id"), "title": row["title"],
                "status": _ANILIST_STATUS[status], "score": score, "progress": progress,
            })
    return rows


def _export_rows(app: App, what: str, run_id: int | None, plan_id: int | None) -> list[Row]:
    match what:
        case "library":
            return _library_rows(app)
        case "recommendations":
            return _recommendation_rows(app, run_id)
        case "plan":
            return _plan_rows(app.db, plan_id)
        case "operations":
            if plan_id is None:
                return [dict(row) for row in app.db.query("SELECT * FROM op_journal ORDER BY id")]
            return [dict(row) for row in app.db.query(
                "SELECT * FROM op_journal WHERE plan_id=? ORDER BY id", (plan_id,),
            )]
        case "duplicates":
            return [
                {
                    "title": group.title, "anime_id": group.anime_id, "release": release["name"],
                    "path": release["path"], "resolution": release["resolution"],
                    "codec": release["video_codec"], "source": release["source"],
                    "size": release["size"], "episodes": release["episodes"],
                }
                for group in Duplicates(app.db).logical()
                for release in group.releases
            ]
        case "missing":
            return _missing_rows(app.db)
        case "collections":
            return [
                {**row, "definition": jload(row["definition"])}
                for row in SmartCollections(app.db).list()
            ]
        case "mal" | "anilist":
            return _user_list(app.db, what)
        case _:
            raise ValueError(f"Unknown export target: {what}")


def _backup(app: App, output: Path, now: datetime) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".backup-", dir=output.parent) as tmp:
        work = Path(tmp)
        database = app.db.backup(work / app.paths.db_file.name)
        manifest = work / "manifest.json"
        manifest.write_text(
            jdump({"version": version("animehound"), "created_at": now.astimezone(UTC).isoformat()}),
            encoding="utf-8",
        )
        archive = work / "backup.tar.gz"
        with tarfile.open(archive, "w:gz", dereference=True) as tar:
            tar.add(database, arcname=database.name)
            config = app.paths.config_file
            secrets = app.paths.secrets_file
            if config.is_file() and (not secrets.exists() or not config.samefile(secrets)):
                tar.add(config, arcname="config.toml", recursive=False)
            tar.add(manifest, arcname=manifest.name)
        archive.chmod(0o600)
        os.replace(archive, output)


def export(
    app: App,
    what: str,
    fmt: str,
    output: str | Path | None = None,
    *,
    run_id: int | None = None,
    plan_id: int | None = None,
) -> Path:
    """Export the requested data to an explicit path or a timestamped default."""
    if fmt not in {"csv", "json", "md", "txt", "html", "xml"}:
        raise ValueError(f"Unsupported export format: {fmt}")
    fmt = _FORCED_FORMATS.get(what, fmt)
    if fmt == "xml" and what != "mal":
        raise ValueError("XML export is only available for MyAnimeList")
    now = datetime.now().astimezone()
    directory = app.paths.backup_dir if what == "backup" else app.paths.data_dir / "exports"
    path = Path(output).expanduser() if output is not None else directory / f"{what}-{now:%Y%m%d-%H%M%S}.{fmt}"
    if what == "backup":
        _backup(app, path, now)
        return path

    rows = _export_rows(app, what, run_id, plan_id)
    if fmt == "xml":
        content = to_mal_xml(rows)
    elif fmt == "json":
        content = to_json(rows)
    else:
        fields = list(dict.fromkeys(field for row in rows for field in row))
        cells = [
            {key: jdump(value) if isinstance(value, (dict, list)) else value for key, value in row.items()}
            for row in rows
        ]
        if fmt == "html":
            content = to_html(cells, fields, f"Animehound {what}")
        else:
            content = _TABLE_FORMATS[fmt](cells, fields)
    atomic_write_text(path, content, mode=0o600)
    return path


def import_list(app: App, path: str | Path, fmt: str) -> int:
    """Import watch status, progress and nonzero scores for known provider IDs."""
    if fmt not in {"mal", "anilist"}:
        raise ValueError(f"Unsupported list format: {fmt}")
    content = Path(path).expanduser().read_text(encoding="utf-8-sig")
    rows = parse_mal_xml(content) if fmt == "mal" else parse_anilist_json(jload(content))
    imported = skipped = 0
    with app.db.tx():
        for row in rows:
            anime_id = app.db.scalar(
                "SELECT anime_id FROM anime_ids WHERE provider=? AND provider_id=?",
                (fmt, str(row[f"{fmt}_id"])),
            )
            if anime_id is None:
                skipped += 1
                continue

            app.library.set_status([anime_id], row["status"])
            score = row["score"]
            if score:
                app.library.set_rating([anime_id], score / 10 if fmt == "anilist" and score > 10 else score)
            app.db.execute("UPDATE user_anime SET episodes_watched=? WHERE anime_id=?",
                           (row["episodes_watched"], anime_id))
            imported += 1
    if skipped:
        _LOG.warning("Skipped %d %s list entries with unknown IDs", skipped, fmt)
    return imported
