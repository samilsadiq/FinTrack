#!/bin/zsh
# Creates "Finance Dashboard.command" on your Desktop. Double-click it to: fetch the latest bank
# transactions, open the dashboard in your browser, and shut everything down (closing the Terminal
# window) about 15 seconds after you close the dashboard tab.
set -e
PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
TARGET="$HOME/Desktop/Finance Dashboard.command"
cat > "$TARGET" <<SCRIPT
#!/bin/zsh
export PATH="\$HOME/.local/bin:/opt/homebrew/bin:\$PATH"
cd "$PROJECT" || exit 1
IDLE_LIMIT=15   # seconds with no dashboard tab open before shutting down (a page reload takes ~2)

OLD=\$(lsof -nP -iTCP:8501 -sTCP:LISTEN -t 2>/dev/null)
if [ -n "\$OLD" ]; then
  echo "Restarting the dashboard..."
  kill \$OLD; sleep 1
fi
echo "Fetching the latest transactions from your banks (about 10-30 seconds)..."
if uv run fintrack sync; then
  echo "Up to date."
else
  echo "Sync didn't fully work; showing what's already saved. Details: data/logs/sync.log"
fi

uv run streamlit run app/dashboard.py &
APP=\$!
trap 'kill \$APP 2>/dev/null; exit 0' INT TERM HUP
echo "Dashboard running. Close its browser tab and this window closes too (or press Ctrl+C)."

seen=0; idle=0
while kill -0 \$APP 2>/dev/null; do
  sleep 3
  SRV=\$(lsof -nP -iTCP:8501 -sTCP:LISTEN -t 2>/dev/null | head -1)
  [ -z "\$SRV" ] && continue
  conns=\$(lsof -nP -a -p "\$SRV" -iTCP -sTCP:ESTABLISHED 2>/dev/null | tail -n +2 | wc -l | tr -d ' ')
  if [ "\$conns" -gt 0 ]; then
    seen=1; idle=0
  elif [ "\$seen" -eq 1 ]; then
    idle=\$((idle + 3))
    [ "\$idle" -ge "\$IDLE_LIMIT" ] && break
  fi
done

echo "Browser tab closed: stopping the dashboard."
kill \$APP 2>/dev/null; wait \$APP 2>/dev/null
TTY=\$(tty 2>/dev/null)
if [ -n "\$TTY" ] && [ "\$TTY" != "not a tty" ]; then
  nohup osascript -e 'on run argv' -e 'delay 1' -e 'tell application "Terminal"' \\
    -e 'repeat with w in windows' -e 'if tty of selected tab of w is item 1 of argv then close w' \\
    -e 'end repeat' -e 'end tell' -e 'end run' "\$TTY" >/dev/null 2>&1 &!
fi
exit 0
SCRIPT
chmod +x "$TARGET"
echo "Created: $TARGET"
