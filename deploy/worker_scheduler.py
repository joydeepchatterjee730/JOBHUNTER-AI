from __future__ import annotations

import json
import random
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEARTBEAT_FILE = ROOT / "logs" / "worker_heartbeat.txt"

try:
    from zoneinfo import ZoneInfo

    IST = ZoneInfo("Asia/Kolkata")
except Exception:
    IST = timezone(timedelta(hours=5, minutes=30), name="IST")

_RUNNING = True


def _handle_stop(signum: int, frame: object) -> None:
    global _RUNNING
    _RUNNING = False


def _run_cmd_with_backoff(args: list[str], *, max_retries: int = 3, base_delay: float = 15.0) -> dict[str, object]:
    """Run a JOBHUNTER CLI command with bounded exponential backoff + jitter (no infinite loops)."""
    attempt = 0
    while attempt < max_retries and _RUNNING:
        attempt += 1
        cmd = [sys.executable, str(ROOT / "main.py"), *args]
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            return {"ok": True, "cmd": args, "attempt": attempt, "rc": 0}
        if attempt < max_retries:
            wait = base_delay * (2 ** (attempt - 1)) + random.uniform(0.5, 4.0)
            time.sleep(wait)
    return {
        "ok": False,
        "cmd": args,
        "attempt": attempt,
        "rc": proc.returncode if "proc" in locals() else -1,
        "stderr_tail": (proc.stderr[-300:] if "proc" in locals() and proc.stderr else ""),
    }


def _touch_heartbeat(state: dict[str, object]) -> None:
    HEARTBEAT_FILE.parent.mkdir(parents=True, exist_ok=True)
    HEARTBEAT_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def main() -> int:
    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    # Intervals (seconds): discovery 2h, monitoring 2h, Excel email report 6h
    schedules = {
        "discovery": {"interval": 2 * 3600, "next_ts": 0.0, "args": ["run-scheduled", "--max-prepare", "0", "--max-eval", "20"]},
        "monitor": {"interval": 2 * 3600, "next_ts": 0.0, "args": ["monitor-applications"]},
        "report": {"interval": 6 * 3600, "next_ts": 0.0, "args": ["send-report"]},
    }
    last_results: dict[str, object] = {}

    while _RUNNING:
        now = time.time()
        for name, cfg in schedules.items():
            if now >= float(cfg["next_ts"]):
                res = _run_cmd_with_backoff(list(cfg["args"]))  # type: ignore[arg-type]
                last_results[name] = {
                    **res,
                    "finished_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
                }
                cfg["next_ts"] = time.time() + int(cfg["interval"])
        _touch_heartbeat({
            "pid": __import__("os").getpid(),
            "ts_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
            "last_results": last_results,
            "next_runs_in_s": {k: max(0, int(float(v["next_ts"]) - time.time())) for k, v in schedules.items()},
        })
        time.sleep(30)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
