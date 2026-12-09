"""Local media inspection (ffprobe, read-only) and external player integration."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from typing import Callable

from ..config import Settings
from ..db import Database, jdump

FFPROBE_TIMEOUT = 30


def ffprobe_available() -> bool:
    return shutil.which("ffprobe") is not None


def probe(path: str) -> dict | None:
    """Inspect a media file without modifying it. Arguments are passed as a
    list (no shell), so hostile filenames cannot inject commands."""
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams",
                              "-show_chapters", "--", path], capture_output=True, timeout=FFPROBE_TIMEOUT,
                             check=False)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if out.returncode != 0:
        return None
    try:
        d = json.loads(out.stdout or b"{}")
    except json.JSONDecodeError:
        return None
    streams = d.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video" and
              not s.get("disposition", {}).get("attached_pic")), {})
    aud = [s for s in streams if s.get("codec_type") == "audio"]
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]
    lang = lambda s: (s.get("tags") or {}).get("language")  # noqa: E731
    fmt = d.get("format", {})
    h = v.get("height")
    return {
        "duration": float(fmt["duration"]) if fmt.get("duration") else None,
        "container": fmt.get("format_name"),
        "size": int(fmt["size"]) if fmt.get("size") else None,
        "width": v.get("width"), "height": h, "resolution": f"{h}p" if h else None,
        "video_codec": (v.get("codec_name") or "").upper() or None,
        "bit_depth": v.get("bits_per_raw_sample") or (10 if "10" in str(v.get("pix_fmt", "")) else None),
        "audio_tracks": [{"codec": a.get("codec_name"), "language": lang(a), "channels": a.get("channels"),
                          "title": (a.get("tags") or {}).get("title")} for a in aud],
        "audio_languages": sorted({lang(a) for a in aud if lang(a)}),
        "subtitle_tracks": [{"codec": s.get("codec_name"), "language": lang(s),
                             "title": (s.get("tags") or {}).get("title")} for s in subs],
        "subtitle_languages": sorted({lang(s) for s in subs if lang(s)}),
        "subtitle_codecs": sorted({s.get("codec_name") for s in subs if s.get("codec_name")}),
        "chapters": len(d.get("chapters", [])),
    }


def probe_files(db: Database, file_ids: list[int] | None = None, *, only_missing: bool = True,
                progress: Callable[[int, int], None] | None = None,
                cancel: Callable[[], bool] | None = None) -> int:
    q = "SELECT id, path FROM files WHERE kind='video' AND status='present' AND is_partial=0"
    if only_missing:
        q += " AND media_info IS NULL"
    rows = db.query(q)
    if file_ids is not None:
        s = set(file_ids)
        rows = [r for r in rows if r["id"] in s]
    n = 0
    for k, r in enumerate(rows):
        if cancel and cancel():
            break
        info = probe(r["path"])
        if info is not None:
            db.execute("UPDATE files SET media_info=? WHERE id=?", (jdump(info), r["id"]))
            n += 1
        if progress:
            progress(k + 1, len(rows))
    return n


# ---------------------------------------------------------------------------
# Playback
# ---------------------------------------------------------------------------

def episode_files(db: Database, anime_id: int) -> list[dict]:
    rows = db.query("SELECT f.id, f.path, f.episode, f.season, f.parsed FROM files f JOIN release_effective r "
                    "ON r.id=f.release_id WHERE r.eff_anime_id=? AND f.kind='video' AND f.status='present' "
                    "AND f.is_partial=0 ORDER BY coalesce(f.season, 1), f.episode, f.path", (anime_id,))
    seen_inodes, out = set(), []
    for r in rows:
        d = dict(r)
        # prefer a single path per physical file (hardlinks) and per episode
        key = (d["season"], d["episode"]) if d["episode"] is not None else d["path"]
        if key in seen_inodes:
            continue
        seen_inodes.add(key)
        out.append(d)
    return out


def next_unwatched(db: Database, anime_id: int) -> dict | None:
    watched = {r[0] for r in db.query("SELECT episode FROM watch_progress WHERE anime_id=?", (anime_id,))}
    for f in episode_files(db, anime_id):
        if f["episode"] is None or f["episode"] not in watched:
            return f
    return None


class PlayerSession:
    """Launches the configured player. For mpv, an IPC socket reports playback
    progress; an episode counts as watched only after >= 90% was played."""

    def __init__(self, settings: Settings, on_watched: Callable[[str], None] | None = None):
        self.settings = settings
        self.on_watched = on_watched
        self.proc: subprocess.Popen | None = None

    def play(self, paths: list[str]) -> subprocess.Popen:
        cmd = list(self.settings.player.command)
        if not cmd:
            raise ValueError("no player configured")
        exe = shutil.which(cmd[0])
        if not exe:
            raise FileNotFoundError(f"player not found: {cmd[0]}")
        sock = None
        is_mpv = os.path.basename(exe) == "mpv" and self.on_watched is not None
        if is_mpv:
            sock = os.path.join(tempfile.gettempdir(), f"animehound-mpv-{os.getpid()}-{time.time_ns()}.sock")
            cmd = [cmd[0], f"--input-ipc-server={sock}", *cmd[1:]]
        if "--" not in cmd:
            cmd.append("--")
        self.proc = subprocess.Popen([exe, *cmd[1:], *paths], stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        if is_mpv and sock:
            threading.Thread(target=self._watch_mpv, args=(sock,), daemon=True).start()
        return self.proc

    def _watch_mpv(self, sock_path: str) -> None:
        for _ in range(50):
            if os.path.exists(sock_path):
                break
            time.sleep(0.2)
        reported: set[str] = set()
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(sock_path)
            s.settimeout(1.0)
        except OSError:
            return
        buf = b""
        try:
            while self.proc and self.proc.poll() is None:
                for prop, rid in (("path", 1), ("percent-pos", 2)):
                    s.sendall(json.dumps({"command": ["get_property", prop], "request_id": rid}).encode() + b"\n")
                time.sleep(2)
                try:
                    buf += s.recv(65536)
                except (socket.timeout, OSError):
                    continue
                path, pct = None, None
                for line in buf.split(b"\n"):
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if msg.get("request_id") == 1:
                        path = msg.get("data")
                    elif msg.get("request_id") == 2:
                        pct = msg.get("data")
                buf = buf.rsplit(b"\n", 1)[-1]
                if path and pct is not None and pct >= 90 and path not in reported:
                    reported.add(path)
                    if self.on_watched:
                        self.on_watched(path)
        finally:
            s.close()


def mark_watched_by_path(db: Database, path: str) -> bool:
    r = db.one("SELECT f.episode, r.eff_anime_id AS anime_id FROM files f JOIN release_effective r ON r.id=f.release_id "
               "WHERE f.path=?", (path,))
    if not r or r["anime_id"] is None or r["episode"] is None:
        return False
    from . import Library
    Library(db).mark_episode(r["anime_id"], r["episode"])
    return True


def open_folder(path: str) -> None:
    exe = shutil.which("xdg-open")
    if exe:
        subprocess.Popen([exe, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
