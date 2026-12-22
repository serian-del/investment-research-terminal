"""Install the schedule outside the app, so jobs run without the browser open.

macOS: launchd agents in ~/Library/LaunchAgents (run when the Mac is awake; a
missed run fires at next wake). Linux: a crontab snippet to paste.
Times are local to the computer.
"""
from __future__ import annotations

import os
import platform
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

LABEL = "com.invterm.{job}"
# (job, launchd calendar spec, cron spec, description)
_INTRADAY = [{"Weekday": d, "Hour": h, "Minute": mi} for d in range(1, 6) for h in range(8, 22) for mi in (0, 30)
             if (h, mi) not in ((9, 0), (21, 30))]  # the morning brief and the evening wrap run the same checks
SCHEDULE = [
    ("daily", [{"Weekday": d, "Hour": 21, "Minute": 30} for d in range(1, 6)], "30 21 * * 1-5",
     "weekdays 21:30 (after US close)"),
    ("weekly", [{"Weekday": 6, "Hour": 9, "Minute": 0}], "0 9 * * 6", "Saturdays 09:00"),
    ("monthly", [{"Day": 1, "Hour": 8, "Minute": 0}], "0 8 1 * *", "1st of the month 08:00"),
    ("morning", [{"Weekday": d, "Hour": 9, "Minute": 0} for d in range(1, 6)], "0 9 * * 1-5",
     "weekdays 09:00 (morning brief)"),
    ("intraday", _INTRADAY, "0,30 8-20 * * 1-5\n0 21 * * 1-5", "every 30 min, weekdays 08:00-21:00, except 09:00 (alerts)"),
]


def _cli() -> list[str]:
    exe = shutil.which("invterm")
    return [exe] if exe else [sys.executable, "-m", "invterm.cli"]


def _env() -> dict:
    keep = {k: v for k, v in os.environ.items() if k.startswith("INVTERM_") and "KEY" not in k}
    keep["PATH"] = os.environ.get("PATH", "/usr/bin:/bin")
    return keep  # API keys are read from the .env file, never written into the plist


def launchd_plist(job: str, cal: list[dict], workdir: Path, logdir: Path) -> bytes:
    return plistlib.dumps({
        "Label": LABEL.format(job=job),
        "ProgramArguments": [*_cli(), "run", job, "--scheduled"],
        "WorkingDirectory": str(workdir),
        "EnvironmentVariables": _env(),
        "StartCalendarInterval": cal,
        "StandardOutPath": str(logdir / f"{job}.log"),
        "StandardErrorPath": str(logdir / f"{job}.err.log"),
        "ProcessType": "Background",
    })


def cron_lines(workdir: Path, logdir: Path) -> str:
    cli = " ".join(_cli())
    return "\n".join(f"{spec} cd {workdir} && {cli} run {job} --scheduled >> {logdir}/{job}.log 2>&1"
                     for job, _, cron, _ in SCHEDULE for spec in cron.split("\n"))


def install(workdir: Path, logdir: Path, dry_run: bool = False) -> list[str]:
    """Install launchd agents on macOS; elsewhere return the crontab lines to add."""
    logdir.mkdir(parents=True, exist_ok=True)
    msgs = []
    if platform.system() != "Darwin":
        return ["Not macOS. Add these lines with `crontab -e`:", cron_lines(workdir, logdir)]
    agents = Path.home() / "Library" / "LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    for job, cal, _, desc in SCHEDULE:
        p = agents / f"{LABEL.format(job=job)}.plist"
        data = launchd_plist(job, cal, workdir, logdir)
        if dry_run:
            msgs.append(f"would write {p} ({desc})")
            continue
        subprocess.run(["launchctl", "unload", str(p)], capture_output=True)
        p.write_bytes(data)
        r = subprocess.run(["launchctl", "load", str(p)], capture_output=True, text=True)
        msgs.append(f"{job}: {desc} -> {p}" + (f" (launchctl: {r.stderr.strip()})" if r.returncode else ""))
    return msgs


def uninstall() -> list[str]:
    if platform.system() != "Darwin":
        return ["Remove the invterm lines with `crontab -e`."]
    out = []
    for job, *_ in SCHEDULE:
        p = Path.home() / "Library" / "LaunchAgents" / f"{LABEL.format(job=job)}.plist"
        if p.exists():
            subprocess.run(["launchctl", "unload", str(p)], capture_output=True)
            p.unlink()
            out.append(f"removed {p.name}")
    return out or ["nothing installed"]
