#!/usr/bin/env bash
set -euo pipefail

tool_status=0
uv tool uninstall animehound || tool_status=$?

rm -f -- \
    "$HOME/.local/share/applications/animehound.desktop" \
    "$HOME/.local/share/applications/animehound-tui.desktop" \
    "$HOME/.local/share/icons/hicolor/scalable/apps/animehound.svg" \
    "$HOME/.config/systemd/user/animehound-scan.service" \
    "$HOME/.config/systemd/user/animehound-scan.timer" \
    "$HOME/.config/systemd/user/animehound-watch.service"

printf '%s\n' 'AnimeHound desktop entries, icon, and systemd unit files removed.' \
    'Your AnimeHound configuration, data, and cache are preserved at:' \
    "  ${XDG_CONFIG_HOME:-$HOME/.config}/animehound" \
    "  ${XDG_DATA_HOME:-$HOME/.local/share}/animehound" \
    "  ${XDG_CACHE_HOME:-$HOME/.cache}/animehound"
if (( tool_status != 0 )); then
    printf '%s\n' 'uv could not uninstall the AnimeHound tool.' >&2
fi
exit "$tool_status"
