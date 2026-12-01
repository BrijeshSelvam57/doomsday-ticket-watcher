"""Desktop GUI for standalone Avengers: Doomsday (Dec 17, Chennai English 3D) ticket watcher."""

from __future__ import annotations

import ctypes
from datetime import datetime, timedelta
import queue
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk

import checker

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def set_system_awake(keep_awake: bool) -> None:
    """Keep Windows CPU/network awake while monitoring without forcing display on."""
    try:
        flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED if keep_awake else ES_CONTINUOUS
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass


def next_aligned_time(interval_minutes: int, now: datetime | None = None) -> datetime:
    """Return the next wall-clock timestamp aligned to interval_minutes (e.g. 1:00, 1:05, 1:10)."""
    now = now or datetime.now()
    period = max(1, interval_minutes) * 60
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elapsed = int((now - midnight).total_seconds())
    next_slot_seconds = ((elapsed // period) + 1) * period
    return midnight + timedelta(seconds=next_slot_seconds)


class WatcherApp:
    """Tkinter application wrapping checker.run_once on a configurable timer."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Doomsday Dec 17 — Ticket Watcher")
        self.root.geometry("780x640")
        self.root.minsize(700, 560)

        self.config = checker.load_config()
        self.running = False
        self.checking = False
        self.next_run_at: datetime | None = None
        self.ui_queue: queue.Queue[tuple[str, object]] = queue.Queue()

        self.status_var = tk.StringVar(value="Idle")
        self.countdown_var = tk.StringVar(value="Next check: --:--")
        self.last_check_var = tk.StringVar(value=f"Last checked: {self.config.get('last_checked') or 'Never'}")
        self.site_vars = {
            "district": tk.StringVar(value="District.in: --"),
            "pvr": tk.StringVar(value="PVR Cinemas: --"),
            "bookmyshow": tk.StringVar(value="BookMyShow: --"),
        }

        self.interval_var = tk.StringVar(value=str(self.config.get("interval_minutes", 5)))
        self.recipients_var = tk.StringVar(value=", ".join(checker.get_recipients(self.config)))
        self.password_var = tk.StringVar(value=checker.load_gmail_password())
        self.keep_awake_var = tk.BooleanVar(value=bool(self.config.get("keep_pc_awake", True)))
        self.check_bms_var = tk.BooleanVar(value=bool(self.config.get("check_bookmyshow", False)))

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(200, self._poll_queue)
        self.root.after(1000, self._tick_timer)

    def _build_ui(self) -> None:
        pad = {"padx": 12, "pady": 6}
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill=tk.BOTH, expand=True)

        header = ttk.Frame(main)
        header.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(
            header,
            text="Avengers: Doomsday (Dec 17, Chennai — English 3D)",
            font=("Segoe UI", 13, "bold"),
        ).pack(side=tk.LEFT)
        ttk.Label(header, textvariable=self.status_var, font=("Segoe UI", 10, "bold")).pack(side=tk.RIGHT)

        status_bar = ttk.Frame(main)
        status_bar.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(status_bar, textvariable=self.countdown_var).pack(side=tk.LEFT)
        ttk.Label(status_bar, textvariable=self.last_check_var).pack(side=tk.RIGHT)

        sites_frame = ttk.LabelFrame(main, text="Live Site Status", padding=8)
        sites_frame.pack(fill=tk.X, pady=(0, 8))
        for idx, key in enumerate(("district", "pvr", "bookmyshow")):
            ttk.Label(sites_frame, textvariable=self.site_vars[key]).grid(row=0, column=idx, sticky="w", padx=12)

        cfg_frame = ttk.LabelFrame(main, text="Alert & Schedule Settings", padding=10)
        cfg_frame.pack(fill=tk.X, pady=(0, 8))
        cfg_frame.columnconfigure(1, weight=1)

        ttk.Label(cfg_frame, text="Recipients (comma-separated):").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(cfg_frame, textvariable=self.recipients_var).grid(row=0, column=1, columnspan=3, sticky="ew", **pad)

        ttk.Label(cfg_frame, text="Gmail App Password (.env):").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(cfg_frame, textvariable=self.password_var, show="*").grid(row=1, column=1, sticky="ew", **pad)
        ttk.Label(cfg_frame, text="Interval (min):").grid(row=1, column=2, sticky="e", **pad)
        ttk.Entry(cfg_frame, textvariable=self.interval_var, width=6).grid(row=1, column=3, sticky="w", **pad)

        opts_row = ttk.Frame(cfg_frame)
        opts_row.grid(row=2, column=0, columnspan=4, sticky="w", padx=8, pady=(2, 0))
        ttk.Checkbutton(opts_row, text="Keep PC awake while watching", variable=self.keep_awake_var).pack(side=tk.LEFT, padx=(0, 14))
        ttk.Checkbutton(
            opts_row,
            text="Check BookMyShow (opens browser; uncheck for silent Office Mode)",
            variable=self.check_bms_var,
        ).pack(side=tk.LEFT)

        controls = ttk.Frame(main)
        controls.pack(fill=tk.X, pady=(0, 8))
        self.toggle_btn = ttk.Button(controls, text="Start Watching", command=self.toggle_watching)
        self.toggle_btn.pack(side=tk.LEFT, padx=(0, 8))
        self.check_now_btn = ttk.Button(controls, text="Check Now", command=self.trigger_check_now)
        self.check_now_btn.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(controls, text="Save Settings", command=self.save_settings).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(controls, text="Test Email & Popup", command=self.test_alert).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(controls, text="Clear Alert History", command=self.clear_alerted).pack(side=tk.RIGHT)

        log_frame = ttk.LabelFrame(main, text="Activity Log", padding=6)
        log_frame.pack(fill=tk.BOTH, expand=True)
        self.log_box = scrolledtext.ScrolledText(log_frame, height=14, state=tk.DISABLED, font=("Consolas", 9))
        self.log_box.pack(fill=tk.BOTH, expand=True)
        self.log("Ready. Add your Google App Password, verify recipients, and click 'Start Watching'.")

    def log(self, message: str) -> None:
        """Append a timestamped entry to the activity log."""
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_box.configure(state=tk.NORMAL)
        self.log_box.insert(tk.END, f"[{ts}] {message}\n")
        self.log_box.see(tk.END)
        self.log_box.configure(state=tk.DISABLED)

    def save_settings(self, silent: bool = False) -> bool:
        """Validate and persist GUI settings to config.json and .env."""
        try:
            interval = max(1, int(self.interval_var.get().strip()))
        except ValueError:
            messagebox.showerror("Invalid Interval", "Interval must be a positive whole number of minutes.")
            return False

        recipients = [r.strip() for r in self.recipients_var.get().split(",") if r.strip()]
        if not recipients:
            messagebox.showerror("Missing Recipients", "Enter at least one recipient email address.")
            return False

        check_bms = bool(self.check_bms_var.get())
        self.config = checker.load_config()
        sender_email = checker.get_sender_email(self.config)
        self.config["interval_minutes"] = interval
        self.config["sender_email"] = ""
        self.config["recipients"] = []
        self.config["keep_pc_awake"] = bool(self.keep_awake_var.get())
        self.config["check_bookmyshow"] = check_bms
        self.config["headless"] = not check_bms
        checker.save_config(self.config)

        env_updates = {"RECIPIENT_EMAILS": ", ".join(recipients)}
        if sender_email:
            env_updates["SENDER_EMAIL"] = sender_email
        if self.password_var.get().strip():
            env_updates["GMAIL_APP_PASSWORD"] = self.password_var.get().replace(" ", "").strip()
        checker.save_env_vars(env_updates)

        if not silent:
            mode = "Full 3-site mode" if check_bms else "Silent Office Mode (District + PVR)"
            self.log(f"Settings saved ({mode}, interval={interval}m, recipients={', '.join(recipients)}).")
        return True

    def _schedule_next_aligned(self) -> None:
        """Align the next scheduled check to a wall-clock boundary (e.g., :00, :05, :10)."""
        interval = int(self.config.get("interval_minutes", 5))
        self.next_run_at = next_aligned_time(interval)
        self._update_countdown_label()

    def _update_countdown_label(self) -> None:
        if not self.running or self.next_run_at is None:
            self.countdown_var.set("Next check: --:--")
            return
        remaining = max(0, int((self.next_run_at - datetime.now()).total_seconds()))
        mins, secs = divmod(remaining, 60)
        at_str = self.next_run_at.strftime("%I:%M %p").lstrip("0")
        self.countdown_var.set(f"Next check: {mins:02d}:{secs:02d} (at {at_str})")

    def toggle_watching(self) -> None:
        """Start or stop the recurring monitor loop."""
        if self.running:
            self.running = False
            self.next_run_at = None
            set_system_awake(False)
            self.toggle_btn.configure(text="Start Watching")
            self.status_var.set("Stopped")
            self._update_countdown_label()
            self.log("Monitoring stopped.")
            return

        if not self.save_settings(silent=True):
            return
        self.running = True
        set_system_awake(self.keep_awake_var.get())
        self.toggle_btn.configure(text="Stop Watching")
        self.status_var.set("Watching")
        self._schedule_next_aligned()
        at_str = self.next_run_at.strftime("%I:%M %p").lstrip("0") if self.next_run_at else ""
        self.log(f"Monitoring started. First aligned check at {at_str} (or click 'Check Now').")

    def trigger_check_now(self) -> None:
        """Run checker.run_once in a background worker thread."""
        if self.checking:
            self.log("A check is already in progress; skipping duplicate trigger.")
            return
        if not self.save_settings(silent=True):
            return

        self.checking = True
        self.status_var.set("Checking...")
        self.check_now_btn.configure(state=tk.DISABLED)
        sites_label = "District.in, PVR Cinemas, and BookMyShow" if self.check_bms_var.get() else "District.in and PVR Cinemas (silent Office Mode)"
        self.log(f"Checking {sites_label}...")
        threading.Thread(target=self._run_check_worker, daemon=True).start()

    def _run_check_worker(self) -> None:
        try:
            results, new_openings, email_err = checker.run_once()
            self.ui_queue.put(("check_done", (results, new_openings, email_err)))
        except Exception as exc:
            self.ui_queue.put(("check_error", str(exc)))

    def test_alert(self) -> None:
        """Send a test alert email and Windows popup."""
        if not self.save_settings(silent=True):
            return
        self.log("Sending test email and Windows alert...")
        def _worker() -> None:
            err = checker.send_test_alert()
            self.ui_queue.put(("test_done", err))
        threading.Thread(target=_worker, daemon=True).start()

    def clear_alerted(self) -> None:
        """Clear already_alerted history in config.json."""
        self.config = checker.load_config()
        self.config["already_alerted"] = {"district": [], "pvr": [], "bookmyshow": []}
        checker.save_config(self.config)
        self.log("Cleared already-alerted venue history.")

    def _poll_queue(self) -> None:
        while not self.ui_queue.empty():
            kind, payload = self.ui_queue.get_nowait()
            if kind == "check_done":
                results, new_openings, email_err = payload  # type: ignore[misc]
                self._handle_check_done(results, new_openings, email_err)
            elif kind == "check_error":
                self.checking = False
                self.check_now_btn.configure(state=tk.NORMAL)
                if self.running:
                    self.status_var.set("Watching")
                    self._schedule_next_aligned()
                else:
                    self.status_var.set("Idle")
                self.log(f"Check error: {payload}")
            elif kind == "test_done":
                if payload:
                    self.log(f"Test alert email failed: {payload}")
                    messagebox.showwarning("Test Email Failed", f"Popup worked, but email failed:\n\n{payload}")
                else:
                    self.log("Test alert email and Windows popup succeeded!")
                    messagebox.showinfo("Test Succeeded", "Test alert email sent and Windows popup triggered.")
        self.root.after(250, self._poll_queue)

    def _handle_check_done(
        self,
        results: list[checker.SiteCheckResult],
        new_openings: list[checker.VenueShowing],
        email_err: str | None,
    ) -> None:
        self.checking = False
        self.check_now_btn.configure(state=tk.NORMAL)
        self.config = checker.load_config()
        self.last_check_var.set(f"Last checked: {self.config.get('last_checked', '')}")

        if not self.config.get("check_bookmyshow", True):
            self.site_vars["bookmyshow"].set("BookMyShow: Skipped (Office Mode)")
        for res in results:
            if res.ok:
                self.site_vars[res.site].set(f"{res.site.title()}: {len(res.venues)} open")
                self.log(f"[{res.site.upper()}] OK — {len(res.venues)} English 3D venues")
            else:
                self.site_vars[res.site].set(f"{res.site.title()}: Error")
                self.log(f"[{res.site.upper()}] ERROR — {res.error}")

        if new_openings:
            for v in new_openings:
                tags = f" [{'/'.join(v.tags)}]" if v.tags else ""
                self.log(f"NEW OPENING: [{v.site.upper()}] {v.name}{tags} ({', '.join(v.showtimes)})")
            if email_err:
                self.log(f"Email alert error: {email_err}")
            else:
                self.log("Email alert sent to configured recipients!")
        else:
            self.log("No new Chennai English 3D openings yet.")

        if self.running:
            self.status_var.set("Watching")
            self._schedule_next_aligned()
        else:
            self.status_var.set("Idle")

    def _tick_timer(self) -> None:
        if self.running and not self.checking and self.next_run_at is not None:
            if datetime.now() >= self.next_run_at:
                self.trigger_check_now()
            else:
                self._update_countdown_label()
        self.root.after(1000, self._tick_timer)

    def on_close(self) -> None:
        self.running = False
        set_system_awake(False)
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    WatcherApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
