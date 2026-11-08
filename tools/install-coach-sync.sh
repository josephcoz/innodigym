#!/bin/zsh
# Installs the nightly Coach log resend (9:05pm) as a launchd agent for this user.
set -e
repo=${0:A:h:h}
target=~/Library/LaunchAgents/net.josephcoz.innodigym.coach-sync.plist
sed "s#REPO#$repo#g" "$repo/tools/coach-sync.plist" > "$target"
launchctl bootout gui/$(id -u) "$target" 2>/dev/null || true
launchctl bootstrap gui/$(id -u) "$target"
echo "Installed: $target"
