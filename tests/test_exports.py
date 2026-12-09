"""Test portable table exports and watch-list imports."""

import csv
import json
from io import StringIO
from xml.etree import ElementTree

import pytest

from animehound.exports.formats import (
    parse_anilist_json,
    parse_mal_xml,
    to_csv,
    to_html,
    to_json,
    to_mal_xml,
    to_markdown_table,
    to_text,
)


def test_table_exports() -> None:
    rows = [{"Title": '日本語 | "A", <b>\n次', "Episodes": 0, "Extra": True}, {"Title": ""}]
    fields = ["Title", "Episodes"]
    assert list(csv.reader(StringIO(to_csv(rows, fields)))) == [
        fields, ['日本語 | "A", <b>\n次', "0"], ["", ""],
    ]
    assert json.loads(to_json(rows)) == rows
    assert '\n  {\n    "Title": "日本語' in to_json(rows)
    assert to_markdown_table(rows, fields).splitlines() == [
        "| Title | Episodes |",
        "| --- | --- |",
        '| 日本語 \\| "A", &lt;b&gt;<br>次 | 0 |',
        "|  |  |",
    ]
    assert to_text(rows, fields) == 'Title\tEpisodes\n日本語 | "A", <b>\\n次\t0\n\t'


def test_html_escapes_title_and_table_values() -> None:
    title = '<script>alert("title")</script>'
    document = to_html([{"<Title>": "<em>& data"}], ["<Title>"], title)
    assert '<meta charset="utf-8">' in document
    assert "<style>" in document
    assert "&lt;script&gt;alert(&quot;title&quot;)&lt;/script&gt;" in document
    assert '<th scope="col">&lt;Title&gt;</th>' in document
    assert "<td>&lt;em&gt;&amp; data</td>" in document
    assert "<script>" not in document
    assert "<em>" not in document


def test_mal_xml_round_trip() -> None:
    statuses = {
        "completed": "Completed",
        "watching": "Watching",
        "on_hold": "On-Hold",
        "dropped": "Dropped",
        "plan_to_watch": "Plan to Watch",
    }
    entries = [
        {
            "mal_id": index,
            "title": f'作品 {index}: <& " ]]>\r\n<!DOCTYPE',
            "status": status,
            "score": index + 5,
            "episodes_watched": index - 1,
        }
        for index, status in enumerate(statuses, 1)
    ]
    xml = to_mal_xml(entries)
    root = ElementTree.fromstring(xml)
    assert root.findtext("./myinfo/user_export_type") == "1"
    assert [node.text for node in root.findall("./anime/my_status")] == list(statuses.values())
    assert [node.text for node in root.findall("./anime/update_on_import")] == ["1"] * len(entries)
    assert '><![CDATA[作品 1: <& " ]]]]><![CDATA[>' in xml
    assert parse_mal_xml(xml) == entries
    assert parse_mal_xml(to_mal_xml([])) == []


@pytest.mark.parametrize(
    "xml",
    [
        '<!DOCTYPE myanimelist [<!ENTITY foo "text">]><myanimelist>&foo;</myanimelist>',
        '<!DOCTYPE myanimelist SYSTEM "file:///no-such-file"><myanimelist/>',
        '<!DOCTYPE myanimelist [<!ENTITY foo SYSTEM "file:///no-such-file">]><myanimelist/>',
        "<!DOCTYPE myanimelist><myanimelist/>",
        "<myanimelist>",
        "<other/>",
    ],
)
def test_mal_xml_rejects_doctypes_and_invalid_documents(xml: str) -> None:
    with pytest.raises(ValueError, match="DOCTYPE" if "<!DOCTYPE" in xml else None):
        parse_mal_xml(xml)


def test_parse_anilist_collection() -> None:
    statuses = {
        "CURRENT": "watching",
        "COMPLETED": "completed",
        "PAUSED": "on_hold",
        "DROPPED": "dropped",
        "PLANNING": "plan_to_watch",
        "REPEATING": "watching",
    }
    entries = [
        {
            "media": {
                "id": index,
                "idMal": None if index == 1 else index + 100,
                "title": {"romaji": None if index == 1 else "Romaji", "english": "English"},
            },
            "status": status,
            "score": 0 if index == 1 else 7.5,
            "progress": index - 1,
        }
        for index, status in enumerate(statuses, 1)
    ]
    collection = {"lists": [{"entries": entries[:2]}, {"entries": entries[2:]}]}
    expected = [
        {
            "anilist_id": index,
            "mal_id": None if index == 1 else index + 100,
            "title": "English" if index == 1 else "Romaji",
            "status": status,
            "score": 0 if index == 1 else 7.5,
            "episodes_watched": index - 1,
        }
        for index, status in enumerate(statuses.values(), 1)
    ]
    assert parse_anilist_json({"data": {"MediaListCollection": collection}}) == expected
    assert parse_anilist_json(collection) == expected
