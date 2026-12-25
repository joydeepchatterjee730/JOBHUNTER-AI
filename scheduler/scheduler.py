from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from core.config import AppConfig
from scheduler.windows_task_scheduler import register_windows_task, write_task_xml


class SchedulerManager:
    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def configure_schedule(
        self,
        interval_hours: int = 12,
        generate_only: bool = True,
        on_logon: bool = False,
    ) -> dict[str, Any]:
        task_name = str((self.config.preferences.get("scheduler") or {}).get("task_name", "JOBHUNTER_AI"))
        xml_path = self.config.reports_dir / f"{task_name}_task.xml"
        write_task_xml(
            out_path=xml_path,
            task_name=task_name,
            project_root=self.config.root,
            interval_hours=interval_hours,
            on_logon=on_logon,
        )
        next_run = (datetime.now(timezone.utc) + timedelta(hours=interval_hours)).replace(microsecond=0).isoformat()
        info: dict[str, Any] = {
            "task_name": task_name,
            "interval_hours": interval_hours,
            "on_logon": on_logon,
            "xml_path": str(xml_path),
            "next_expected_run": next_run,
            "schtasks_command": f'schtasks /Create /TN "{task_name}" /XML "{xml_path}" /F',
            "schtasks_query_command": f'schtasks /Query /TN "{task_name}" /V /FO LIST',
        }
        if not generate_only:
            info["registration"] = register_windows_task(task_name, xml_path)
        return info
