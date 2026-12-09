"""Serialize library rows and translate MyAnimeList and AniList list exports."""

import csv
import json
import re
from html import escape
from io import StringIO
from typing import Any
from xml.etree import ElementTree

type Row = dict[str, Any]

_MAL_STATUSES = {
    "watching": "Watching",
    "completed": "Completed",
    "on_hold": "On-Hold",
    "dropped": "Dropped",
    "plan_to_watch": "Plan to Watch",
}
_MAL_IMPORT_STATUSES = {label: status for status, label in _MAL_STATUSES.items()}
_ANILIST_STATUSES = {
    "CURRENT": "watching",
    "COMPLETED": "completed",
    "PAUSED": "on_hold",
    "DROPPED": "dropped",
    "PLANNING": "plan_to_watch",
    "REPEATING": "watching",
}
_XML_FORBIDDEN_CHARS = re.compile(r"[^\t\n\r\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]")


def _cells(row: Row, fields: list[str]) -> list[str]:
    return [str(value) if (value := row.get(field)) is not None else "" for field in fields]


def to_csv(rows: list[Row], fields: list[str]) -> str:
    """Write a CSV header and the selected fields in the supplied order."""
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(fields)
    writer.writerows(_cells(row, fields) for row in rows)
    return output.getvalue()


def to_json(rows: list[Row]) -> str:
    """Serialize complete rows as indented JSON with literal Unicode."""
    return json.dumps(rows, ensure_ascii=False, indent=2)


def to_markdown_table(rows: list[Row], fields: list[str]) -> str:
    """Render selected fields as a Markdown table."""
    if not fields:
        return ""

    def line(cells: list[str]) -> str:
        escaped = [
            escape(cell, quote=False)
            .replace("\\", "\\\\")
            .replace("|", "\\|")
            .replace("\r\n", "\n")
            .replace("\r", "\n")
            .replace("\n", "<br>")
            for cell in cells
        ]
        return "| " + " | ".join(escaped) + " |"

    return "\n".join(
        [line(fields), line(["---"] * len(fields)), *(line(_cells(row, fields)) for row in rows)]
    )


def to_text(rows: list[Row], fields: list[str]) -> str:
    """Render a plain-text header and one tab-separated line per row."""
    if not fields:
        return ""

    def line(cells: list[str]) -> str:
        return "\t".join(
            cell.replace("\\", "\\\\")
            .replace("\t", "\\t")
            .replace("\r", "\\r")
            .replace("\n", "\\n")
            for cell in cells
        )

    return "\n".join([line(fields), *(line(_cells(row, fields)) for row in rows)])


def to_html(rows: list[Row], fields: list[str], title: str) -> str:
    """Render an HTML document containing an escaped table and inline styles."""
    heading = escape(title)
    headers = "".join(f'<th scope="col">{escape(field)}</th>' for field in fields)
    body = "\n".join(
        "<tr>" + "".join(f"<td>{escape(cell)}</td>" for cell in _cells(row, fields)) + "</tr>"
        for row in rows
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{heading}</title>
<style>
:root {{ color-scheme: dark; }}
body {{ background: #15171b; color: #ecedf0; font: 1rem system-ui, sans-serif; margin: 2rem; }}
table {{ border-collapse: collapse; width: 100%; }}
th, td {{ border-bottom: 1px solid #40444d; padding: .6rem .8rem; text-align: left; }}
th {{ background: #25282f; }}
td {{ white-space: pre-wrap; }}
</style>
</head>
<body>
<h1>{heading}</h1>
<table>
<thead><tr>{headers}</tr></thead>
<tbody>
{body}
</tbody>
</table>
</body>
</html>
"""


def _cdata(text: str) -> str:
    if _XML_FORBIDDEN_CHARS.search(text):
        raise ValueError("Title contains characters forbidden in XML 1.0")
    escaped = text.replace("]]>", "]]]]><![CDATA[>").replace("\r", "]]>&#13;<![CDATA[")
    return f"<![CDATA[{escaped}]]>"


def _mal_number(value: Any, field: str, *, maximum: int | None = None) -> int:
    if type(value) is int:
        number = value
    elif isinstance(value, str) and (token := value.strip()).isascii() and token.isdecimal():
        number = int(token)
    else:
        raise ValueError(f"Invalid {field}: expected an integer")
    if number < 0 or (maximum is not None and number > maximum):
        raise ValueError(f"{field} is out of range")
    return number


def to_mal_xml(entries: list[Row]) -> str:
    """Export titles, progress, scores and statuses in MyAnimeList's XML format."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<myanimelist>",
        "  <myinfo><user_export_type>1</user_export_type></myinfo>",
    ]
    for entry in entries:
        mal_id = _mal_number(entry["mal_id"], "MAL ID")
        progress = _mal_number(entry["episodes_watched"], "watched episodes")
        score = _mal_number(entry["score"], "score", maximum=10)
        try:
            status = _MAL_STATUSES[entry["status"]]
        except KeyError as exc:
            raise ValueError("Unknown MyAnimeList status") from exc
        lines.extend(
            [
                "  <anime>",
                f"    <series_animedb_id>{mal_id}</series_animedb_id>",
                f"    <series_title>{_cdata(entry['title'])}</series_title>",
                f"    <my_watched_episodes>{progress}</my_watched_episodes>",
                f"    <my_score>{score}</my_score>",
                f"    <my_status>{status}</my_status>",
                "    <update_on_import>1</update_on_import>",
                "  </anime>",
            ]
        )
    lines.append("</myanimelist>")
    return "\n".join(lines) + "\n"


class _MALTreeBuilder(ElementTree.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise ValueError("MyAnimeList XML cannot contain a DOCTYPE")


def parse_mal_xml(text: str) -> list[Row]:
    """Parse MyAnimeList XML without DTDs or entity declarations."""
    parser = ElementTree.XMLParser(target=_MALTreeBuilder())
    try:
        root = ElementTree.fromstring(text, parser=parser)
    except ElementTree.ParseError as exc:
        raise ValueError("Invalid MyAnimeList XML") from exc
    if root.tag != "myanimelist":
        raise ValueError("Expected a myanimelist root element")

    rows: list[Row] = []
    for entry in root.findall("anime"):
        status = entry.findtext("my_status", default="").strip()
        if status not in _MAL_IMPORT_STATUSES:
            raise ValueError(f"Unknown MyAnimeList status: {status!r}")
        rows.append(
            {
                "mal_id": _mal_number(entry.findtext("series_animedb_id"), "MAL ID"),
                "title": entry.findtext("series_title", default=""),
                "status": _MAL_IMPORT_STATUSES[status],
                "score": _mal_number(entry.findtext("my_score"), "score", maximum=10),
                "episodes_watched": _mal_number(
                    entry.findtext("my_watched_episodes"), "watched episodes"
                ),
            }
        )
    return rows


def parse_anilist_json(obj: Row) -> list[Row]:
    """Read an AniList MediaListCollection, preserving its scores and list order.

    Repeating entries map to watching. Romaji titles are preferred when present.
    """
    data = obj.get("data", obj)
    collection = data.get("MediaListCollection", data)
    rows: list[Row] = []
    for media_list in collection["lists"]:
        for entry in media_list["entries"]:
            media = entry["media"]
            titles = media["title"]
            status = entry["status"]
            if status not in _ANILIST_STATUSES:
                raise ValueError(f"Unknown AniList status: {status!r}")
            rows.append(
                {
                    "anilist_id": media["id"],
                    "mal_id": media.get("idMal"),
                    "title": titles.get("romaji") or titles.get("english") or "",
                    "status": _ANILIST_STATUSES[status],
                    "score": entry.get("score") or 0,
                    "episodes_watched": entry.get("progress") or 0,
                }
            )
    return rows
