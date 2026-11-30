# Session Transfer — iStudio Egypt

Copies plug-ins and track settings from one Pro Tools session to another (PTSL).
macOS · Pro Tools 2023.3+ · Python 3 from python.org.

## Install on a machine
1. Install Python 3 from https://www.python.org/downloads/macos/
2. Download `install.command` from this repo, right-click → Open.
3. Open **Session Transfer** from `~/Applications`.

## Updates
Every time the app opens it checks this repo. Any change committed to `main`
is installed automatically (if the code fails a syntax check it is skipped).
Log: `~/Library/Application Support/SessionTransfer/update.log`

## Use
Connect → choose Source & Target → **Analyze source** (target loads automatically) → **Apply**.
Work on a copy of the target session.
