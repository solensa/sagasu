#!/usr/bin/env bash
# One-time setup on your Mac: installs Sagasu and schedules it for 07:30 every day.
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="$(pwd)"
# macOS blocks background jobs from reading Documents, Desktop and Downloads, so the 07:30 run would fail there
case "$(echo "$REPO" | tr '[:upper:]' '[:lower:]')" in
  "$(echo "$HOME" | tr '[:upper:]' '[:lower:]')"/documents/*|"$(echo "$HOME" | tr '[:upper:]' '[:lower:]')"/desktop/*|"$(echo "$HOME" | tr '[:upper:]' '[:lower:]')"/downloads/*)
    echo "Sagasu is in $REPO, which macOS won't let the 07:30 schedule open."
    echo "Move it to your home folder and run the installer again:"
    echo "  mv \"$REPO\" ~/sagasu && cd ~/sagasu && bash scripts/install_mac.sh"
    exit 1;;
esac

# Find the newest Python 3.11+ (macOS's own python3 is 3.9, which is too old)
PY=""
for v in 3.14 3.13 3.12 3.11; do
  for c in "python$v" "/opt/homebrew/bin/python$v" "/usr/local/bin/python$v" \
           "/Library/Frameworks/Python.framework/Versions/$v/bin/python$v"; do
    if command -v "$c" >/dev/null 2>&1; then PY="$(command -v "$c")"; break 2; fi
  done
done
if [ -z "$PY" ] && command -v python3 >/dev/null 2>&1 && python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
  PY="$(command -v python3)"
fi
if [ -z "$PY" ]; then
  echo "Sagasu needs Python 3.11 or newer, and this Mac only has $(python3 --version 2>&1 || echo 'no Python')."
  echo "Install Python 3.12 from https://www.python.org/downloads/macos/ (or: brew install python@3.12),"
  echo "then run this script again."
  exit 1
fi
echo "Using $PY ($("$PY" --version))"

# Rebuild the environment if an earlier attempt made it with an older Python
# Start fresh if the .venv is old, broken, or was made in another folder (venvs can't be moved)
if [ -d .venv ] && { ! .venv/bin/python -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null \
     || ! grep -q "$REPO/.venv" .venv/bin/pip 2>/dev/null; }; then
  echo "Removing the old .venv"
  rm -rf .venv
fi
"$PY" -m venv .venv
.venv/bin/python -m pip install -q --upgrade pip
# A normal (non-editable) install, for the libraries. ./sagasu runs the code from src/,
# so updates from `git pull` need no reinstall. (Editable installs can break on macOS,
# which hides the .pth file they rely on.)
.venv/bin/python -m pip install -q .
# Sagasu uses your installed Google Chrome if there is one; this is the fallback browser.
.venv/bin/playwright install chromium

[ -f .env ] || { cp .env.example .env; echo "Created .env: fill it in before the first run."; }

PLIST="$HOME/Library/LaunchAgents/com.sagasu.morning.plist"
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/.sagasu"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.sagasu.morning</string>
  <key>ProgramArguments</key>
  <array>
    <string>$REPO/sagasu</string>
    <string>run</string>
    <string>--config</string><string>$REPO/config.yaml</string>
  </array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>7</integer><key>Minute</key><integer>30</integer></dict>
  <key>StandardOutPath</key><string>$HOME/.sagasu/launchd.log</string>
  <key>StandardErrorPath</key><string>$HOME/.sagasu/launchd.log</string>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin</string></dict>
</dict>
</plist>
PL
launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Scheduled for 07:30 daily (macOS uses the Mac's own time zone)."
echo
echo "So the Mac is awake at 07:30, run this once (asks for your password):"
echo "  sudo pmset repeat wakeorpoweron MTWRFSU 07:25:00"
echo "If the Mac is asleep or off at 07:30 anyway, the run starts as soon as it wakes."
echo
echo "Try it now with:  ./sagasu run --show-browser --now"
