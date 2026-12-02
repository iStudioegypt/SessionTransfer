#!/bin/bash
# Session Transfer — installer with auto-update from GitHub (iStudio Egypt)
# First time: right-click → Open.
REPO="iStudioegypt/SessionTransfer"
DEST="$HOME/Library/Application Support/SessionTransfer"
if [ -w /Applications ]; then APP="/Applications/Session Transfer.app"; else APP="$HOME/Applications/Session Transfer.app"; fi
rm -rf "$HOME/Applications/Session Transfer.app" 2>/dev/null

echo "== Session Transfer installer =="

# 1) Python 3 with Tk
PY=""
# newest STABLE Python 3.12+ with Tk (skip alpha/beta builds like 3.16.0a2)
CANDS=$(ls -d /Library/Frameworks/Python.framework/Versions/3.* 2>/dev/null | sort -t. -k2 -n -r | sed 's#$#/bin/python3#')
for c in $CANDS /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  if [ -x "$c" ] && "$c" -c "import sys, tkinter; v=sys.version_info; sys.exit(not (v >= (3, 12) and v.releaselevel == 'final'))" >/dev/null 2>&1; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "❌ No stable Python 3.12 or newer found (the Pro Tools library needs it)."
  echo "   Install a STABLE Python (e.g. 3.14) from https://www.python.org/downloads/macos/"
  echo "   — not a pre-release/alpha — then run this again."
  read -n 1 -s -r -p "Press any key to close…"; exit 1
fi
echo "Python: $PY"
mkdir -p "$DEST"

# 2) the launcher: checks GitHub for a newer version, then starts the app
cat > "$DEST/launch.sh" <<LAUNCH
#!/bin/bash
REPO="$REPO"
DEST="$DEST"
PY="$PY"
LOG="\$DEST/update.log"
cd "\$DEST" || exit 1
latest=\$(curl -fsS -m 6 -H "Accept: application/vnd.github.sha" \
  "https://api.github.com/repos/\$REPO/commits/main" 2>/dev/null)
current=\$(cat "\$DEST/.version" 2>/dev/null)
if [ -n "\$latest" ] && [ "\${#latest}" -ge 40 ] && [ "\$latest" != "\$current" ]; then
  echo "\$(date) updating \$current -> \$latest" >> "\$LOG"
  tmp=\$(mktemp -d)
  if curl -fsSL -m 60 "https://github.com/\$REPO/archive/\$latest.zip" -o "\$tmp/u.zip" \
     && unzip -q "\$tmp/u.zip" -d "\$tmp" ; then
    src=\$(find "\$tmp" -maxdepth 2 -name app.py -print -quit | xargs dirname)
    if [ -n "\$src" ] && "\$PY" -m py_compile "\$src/app.py" "\$src/ptcore.py" 2>>"\$LOG"; then
      if ! cmp -s "\$src/requirements.txt" "\$DEST/requirements.txt"; then
        "\$PY" -m pip install --user --upgrade -r "\$src/requirements.txt" >>"\$LOG" 2>&1 \
          || "\$PY" -m pip install --user --upgrade --break-system-packages -r "\$src/requirements.txt" >>"\$LOG" 2>&1
      fi
      cp "\$src"/*.py "\$src/requirements.txt" "\$DEST/" && echo "\$latest" > "\$DEST/.version"
      echo "\$(date) updated OK" >> "\$LOG"
    else
      echo "\$(date) update skipped (download or code check failed)" >> "\$LOG"
    fi
  fi
  rm -rf "\$tmp"
fi
exec "\$PY" "\$DEST/app.py"
LAUNCH
chmod +x "$DEST/launch.sh"

# 3) first download (forces update) + library install
rm -f "$DEST/.version" "$DEST/requirements.txt"
echo "Downloading latest version from GitHub…"
pipi() { "$PY" -m pip install --user --upgrade "$@" || "$PY" -m pip install --user --upgrade --break-system-packages "$@"; }
# py-ptsl pins an exact grpcio that has no ready-made build for the newest
# Python — then install a newer grpcio (prebuilt) and py-ptsl without deps.
pipi --only-binary=grpcio "py-ptsl>=602" \
  || { echo "Retrying with a newer grpcio…"; pipi --only-binary=grpcio "grpcio>=1.76" "protobuf>=7,<8" && pipi --no-deps "py-ptsl>=602"; }
if ! "$PY" -c "import ptsl" 2>/dev/null; then
  echo "❌ Could not install the Pro Tools library (py-ptsl). See the messages above."
  read -n 1 -s -r -p "Press any key to close…"; exit 1
fi
echo "Pro Tools library: OK"
# run only the update part: launch with a dummy python that exits
PY_REAL="$PY"
sed 's#^exec .*#exit 0#' "$DEST/launch.sh" > "$DEST/.update_only.sh"
bash "$DEST/.update_only.sh"; rm -f "$DEST/.update_only.sh"
if [ ! -f "$DEST/app.py" ]; then
  echo "❌ Could not download from GitHub. Check the internet connection and try again."
  read -n 1 -s -r -p "Press any key to close…"; exit 1
fi
echo "Version: $(cut -c1-7 "$DEST/.version")"

# 4) clickable app
mkdir -p "$APP/Contents/MacOS"
cat > "$APP/Contents/Info.plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>Session Transfer</string>
<key>CFBundleIdentifier</key><string>eg.istudio.sessiontransfer</string>
<key>CFBundleExecutable</key><string>run</string>
<key>CFBundlePackageType</key><string>APPL</string>
</dict></plist>
PL
printf '#!/bin/bash\nexec "%s"\n' "$DEST/launch.sh" > "$APP/Contents/MacOS/run"
chmod +x "$APP/Contents/MacOS/run"
xattr -dr com.apple.quarantine "$APP" 2>/dev/null || true

echo
echo "✅ Installed: $APP"
open -R "$APP" 2>/dev/null
echo "   It updates itself from GitHub every time it opens."
read -n 1 -s -r -p "Press any key to close…"
