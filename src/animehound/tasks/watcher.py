"""Incoming-media watcher and rule-based automatic organization.

Detection uses periodic reconciliation scans (cheap thanks to incremental
scanning). A release is *stable* once its content signature is unchanged
across two consecutive ticks, it has no partial files and -- when a torrent
client knows it -- the torrent is complete.

Automation is OFF by default (``automation_mode = "manual"``). Even when
enabled it only ever performs the non-destructive operation named by an
explicitly enabled rule, only for releases classified ``anime`` (or
``probable`` when the rule allows it) and only for conflict-free items.
Relocation and moves are never automatic: such plans are prepared and left
for manual approval.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Callable

from ..config import AutomationRule
from ..db import jload
from ..fsops import path_is_within

log_ = logging.getLogger("animehound.watcher")
AUTO_OPS = {"hardlink", "reflink", "copy", "symlink"}


class Watcher:
    def __init__(self, app, stop: threading.Event | None = None):
        self.app = app
        self.stop = stop or threading.Event()
        self._last_sig: dict[int, str] = {}
        self._stable_since: dict[int, float] = {}

    def _rule_for(self, root_path: str) -> AutomationRule | None:
        for r in self.app.settings.automation_rules:
            if r.enabled and (path_is_within(root_path, r.source) or path_is_within(r.source, root_path)):
                return r
        return None

    def tick(self, log: Callable[[str], None] = print) -> dict:
        app = self.app
        sc = app.scanner()
        roots = [r for r in sc.roots() if r["enabled"] and r["kind"] in ("torrent", "incoming")]
        if not roots:
            return {"roots": 0}
        if app.settings.torrent_clients:
            try:
                app.torrents().sync()
            except Exception as e:  # never stop watching because a client is down
                log(f"torrent sync failed: {e}")
        _, stats = sc.scan([r["id"] for r in roots])
        if app.settings.torrent_clients:
            app.torrents().link_releases()
        result = {"roots": len(roots), "new": stats.releases_new, "changed": stats.releases_changed,
                  "stable_new": 0, "auto_applied": 0, "queued_for_review": 0}
        now = time.time()
        newly_stable: list[dict] = []
        for r in app.db.query("SELECT r.*, coalesce(r.user_class, r.auto_class) eff_class, lr.path root_path "
                              "FROM releases r JOIN library_roots lr ON lr.id=r.root_id "
                              "WHERE lr.kind IN ('torrent','incoming') AND r.status='present'"):
            prev = self._last_sig.get(r["id"])
            self._last_sig[r["id"]] = r["content_sig"]
            if prev is None:
                # first sighting in this watcher session: count as stable only if old
                if now - r["first_seen"] > 600:
                    self._stable_since.setdefault(r["id"], r["first_seen"])
                continue
            if prev != r["content_sig"] or r["incomplete"]:
                self._stable_since.pop(r["id"], None)
                continue
            if r["id"] not in self._stable_since:
                self._stable_since[r["id"]] = now
                newly_stable.append(dict(r))
        result["stable_new"] = len(newly_stable)
        mode = app.settings.automation_mode
        if mode in ("manual", "scan_only") or not newly_stable:
            for r in newly_stable:
                if r["eff_class"] in ("probable", "uncertain"):
                    result["queued_for_review"] += 1
            return result
        by_rule: dict[int, list[dict]] = {}
        rules: list[AutomationRule] = []
        for r in newly_stable:
            rule = self._rule_for(r["root_path"])
            if rule is None:
                continue
            allowed = {"anime"} | ({"probable"} if rule.min_confidence == "probable" else set())
            if r["eff_class"] not in allowed:
                if r["eff_class"] in ("probable", "uncertain"):
                    result["queued_for_review"] += 1
                continue
            if mode == "auto_hardlink" and rule.operation != "hardlink":
                continue
            if rule not in rules:
                rules.append(rule)
            by_rule.setdefault(rules.index(rule), []).append(r)
        from ..organize.planner import PlanOptions
        org = app.organizer()
        for k, rels in by_rule.items():
            rule = rules[k]
            if rule.operation not in AUTO_OPS:
                continue
            classes = ["anime"] + (["probable"] if rule.min_confidence == "probable" else [])
            pid = org.create_plan(PlanOptions(
                destination=rule.destination, template=app.settings.organization.template,
                strategy=rule.operation, include_classes=classes, release_ids=[r["id"] for r in rels],
                rename_files=app.settings.organization.rename_files,
                naming_convention=app.settings.organization.naming_convention))
            # approve only items performing exactly the rule's operation, conflict-free, complete
            ids = [i["id"] for i in org.items(pid)
                   if i["status"] == "pending" and i["operation"] == rule.operation and not i["conflict"]
                   and (not rule.require_completed or jload(i["torrent"], {}).get("complete") is not False)]
            if not ids:
                continue
            org.approve(pid, ids)
            try:
                res = org.apply(pid, log=log)
            except ValueError as e:      # e.g. the user is applying a plan right now
                log(f"automation rule {rule.source}: {e}; will retry next time")
                continue
            result["auto_applied"] += res["done"]
            log(f"automation rule {rule.source} -> {rule.destination}: plan {pid} applied {res['done']} "
                f"({res['failed']} failed)")
        return result

    def run_forever(self, interval: int = 300, once: bool = False, log: Callable[[str], None] = print) -> None:
        while not self.stop.is_set():
            try:
                res = self.tick(log)
                log(f"[{time.strftime('%H:%M:%S')}] {res}")
            except Exception as e:  # keep the watcher alive; log and retry next tick
                log_.exception("watcher tick failed")
                log(f"watcher error: {e}")
            if once:
                return
            self.stop.wait(interval)
