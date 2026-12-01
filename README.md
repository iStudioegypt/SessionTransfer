# Session Transfer — iStudio Egypt

Copies plug-ins and track settings from one Pro Tools session to another (PTSL).
macOS · Pro Tools 2023.3+ · Python 3 from python.org.

## Install on a machine
1. Install Python 3 from https://www.python.org/downloads/macos/
2. Open Terminal and paste:
   ```
   bash <(curl -fsSL https://raw.githubusercontent.com/iStudioegypt/SessionTransfer/main/install.command)
   ```
3. Open **Session Transfer** from Applications (Finder opens it for you when install finishes).

## Updates
Every time the app opens it checks this repo. Any change committed to `main`
is installed automatically (if the code fails a syntax check it is skipped).
Log: `~/Library/Application Support/SessionTransfer/update.log`

## Use
Connect → choose Source & Target → **Analyze source**. With
"Save target as …_mix & apply automatically" on (default), the app then loads the target,
auto-matches tracks by name, saves the target as `<name>_mix` (original untouched),
applies and saves. Turn the option off to review and press **Apply** yourself.
