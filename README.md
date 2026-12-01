# Doomsday Dec 17 — Standalone Ticket Watcher

Standalone Windows desktop app and CLI checker (no Antigravity required) that monitors **District.in**, **PVR Cinemas**, and **BookMyShow** every **5 minutes** for **Avengers: Doomsday (Dec 17, 2026 — Chennai, English 3D)** across **all Chennai theatres** (highlighting `PVR XB Mall`, `PVR Heritage`, `Varadharaja`, and `Vettri`).

## Quick Start

1. **Create a Google App Password** (so the standalone app can send Gmail alerts):
   - Go to [Google Account App Passwords](https://myaccount.google.com/apppasswords) (requires 2-Step Verification enabled on your Gmail account).
   - Create an App Password (e.g. named `Doomsday Watcher`) and copy the 16-character code.
2. **Launch the Desktop App:**
   - Double-click **`Start-DoomsdayWatcher.bat`**.
3. **Configure & Test:**
   - Paste your 16-character **Gmail App Password** (it saves locally to `.env`).
   - Add your email addresses to **Recipients** (comma-separated, e.g., `your-email@gmail.com, friend@gmail.com`).
   - Click **Save Settings**, then **Test Email & Popup** (note: the email uses the subject `Avengers Doomsday Dec 17 English 3D Tickets Open`, matching your iPhone Shortcut filter).
   - Click **Start Watching**.

## Files
- `Start-DoomsdayWatcher.bat` — Launches the GUI silently (`pythonw watcher_gui.py`).
- `Run-SingleCheck-Console.bat` — Runs one check in the console (`python checker.py --once`).
- `watcher_gui.py` — Desktop GUI with Start/Stop, countdown, live log, keep-PC-awake toggle, and settings.
- `checker.py` — Playwright checker for District.in, PVR Cinemas, and BookMyShow + Gmail SMTP & Windows alert dispatcher.
- `config.json` — Baselines, watch list, and already-alerted venue history (no personal emails or secrets).
- `.env` — Stores your local `GMAIL_APP_PASSWORD`, `SENDER_EMAIL`, and `RECIPIENT_EMAILS` (excluded from git via `.gitignore`).

## GitHub Actions (Cloud 24/7 Mode — No PC Required)

1. Push this `doomsday-ticket-watcher` folder to a **personal** GitHub repository (use a **Public** repo for unlimited free minutes; **Private** repos on GitHub Free share ~2,000 Linux minutes/month). `config.json` contains **no** email addresses or passwords—those stay in GitHub Secrets.
2. In your GitHub repo go to **Settings → Secrets and variables → Actions → New repository secret** and add:
   - `GMAIL_APP_PASSWORD`: your 16-character Google App Password
   - `SENDER_EMAIL`: `your-email@gmail.com`
   - `RECIPIENT_EMAILS`: `your-email@gmail.com, friend@gmail.com`
3. Under **Settings → Actions → General → Workflow permissions**, ensure **Read and write permissions** is enabled (so the workflow can save newly alerted venues to `config.json`).
4. Trigger **Doomsday Dec 17 Ticket Watcher** manually once under the **Actions** tab to verify it passes.

## Notes
- **Silent Office Mode (default):** **Check BookMyShow** is unchecked by default so checks run 100% invisibly (headless) across **District.in** and **PVR Cinemas** with zero browser windows popping up. Check **Check BookMyShow** whenever you're away from the office and want BookMyShow included (which opens a minimized Chrome/Edge window so Cloudflare doesn't block headless mode).
- If any site shows a CAPTCHA/Cloudflare gate, the watcher logs the block and skips that site rather than attempting to bypass security checks.
