#!/usr/bin/env bash
set -euo pipefail

if ! command -v uv >/dev/null 2>&1; then
    printf '%s\n' 'AnimeHound requires uv. On Arch Linux, run: sudo pacman -S uv' >&2
    exit 1
fi

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
uv tool install --force .

applications_dir="$HOME/.local/share/applications"
icons_dir="$HOME/.local/share/icons/hicolor/scalable/apps"
units_dir="$HOME/.config/systemd/user"

install -d -- "$applications_dir" "$icons_dir" "$units_dir"
install -m 644 -- packaging/animehound.desktop packaging/animehound-tui.desktop "$applications_dir/"
install -m 644 -- assets/icon.svg "$icons_dir/animehound.svg"
install -m 644 -- packaging/systemd/animehound-scan.service \
    packaging/systemd/animehound-scan.timer packaging/systemd/animehound-watch.service "$units_dir/"

cat <<'INSTRUCTIONS'
AnimeHound is installed. To load the user units and optionally start a daily scan or watcher, run:

  systemctl --user daemon-reload
  systemctl --user enable --now animehound-scan.timer
  systemctl --user enable --now animehound-watch.service
INSTRUCTIONS
