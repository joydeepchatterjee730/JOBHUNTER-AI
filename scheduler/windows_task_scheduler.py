from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape


def build_task_xml(
    *,
    task_name: str,
    project_root: Path,
    python_exe: str | None = None,
    interval_hours: int = 12,
    on_logon: bool = False,
    command_args: str = "run-scheduled",
    description: str = "JOBHUNTER AI incremental job discovery and application workflow",
) -> str:
    exe = python_exe or sys.executable
    script = str((project_root / "main.py").resolve())
    workdir = str(project_root.resolve())
    logon_trigger = """    <LogonTrigger>
      <Enabled>true</Enabled>
    </LogonTrigger>
""" if on_logon else ""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{escape(description)}</Description>
  </RegistrationInfo>
  <Triggers>
{logon_trigger}    <TimeTrigger>
      <Repetition>
        <Interval>PT{max(1, int(interval_hours))}H</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>2026-01-01T09:00:00</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <WakeToRun>false</WakeToRun>
    <RestartOnFailure>
      <Interval>PT10M</Interval>
      <Count>3</Count>
    </RestartOnFailure>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(exe)}</Command>
      <Arguments>"{escape(script)}" {escape(command_args)}</Arguments>
      <WorkingDirectory>{escape(workdir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def write_monitor_task_xml(
    *,
    out_path: Path,
    project_root: Path,
    interval_hours: int = 6,
) -> Path:
    """Write the dedicated 6-hour JOBHUNTER_AI_MONITOR Windows Task Scheduler XML."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    xml_text = build_task_xml(
        task_name="JOBHUNTER_AI_MONITOR",
        project_root=project_root,
        interval_hours=interval_hours,
        on_logon=False,
        command_args="monitor-applications",
        description="JOBHUNTER AI 6-hour inbox and employer portal application monitoring",
    )
    out_path.write_text(xml_text, encoding="utf-16")
    return out_path


def write_task_xml(
    *,
    out_path: Path,
    task_name: str,
    project_root: Path,
    interval_hours: int = 12,
    on_logon: bool = False,
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    xml_text = build_task_xml(
        task_name=task_name,
        project_root=project_root,
        interval_hours=interval_hours,
        on_logon=on_logon,
    )
    out_path.write_text(xml_text, encoding="utf-16")
    return out_path


def write_report_task_xml(
    *,
    out_path: Path,
    project_root: Path,
    interval_hours: int = 6,
) -> Path:
    """Write the dedicated 6-hour JOBHUNTER_AI_REPORT Windows Task Scheduler XML."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    xml_text = build_task_xml(
        task_name="JOBHUNTER_AI_REPORT",
        project_root=project_root,
        interval_hours=interval_hours,
        on_logon=False,
        command_args="send-report",
        description="JOBHUNTER AI 6-hour Excel tracker email report (Asia/Kolkata)",
    )
    out_path.write_text(xml_text, encoding="utf-16")
    return out_path


def write_all_schedule_xmls(reports_dir: Path, project_root: Path) -> dict[str, Path]:
    """Generate PT2H discovery, PT2H Gmail/portal monitor, and PT6H Excel report task XMLs."""
    reports_dir.mkdir(parents=True, exist_ok=True)
    disc_xml = reports_dir / "JOBHUNTER_AI_task.xml"
    mon_xml = reports_dir / "JOBHUNTER_AI_MONITOR_task.xml"
    rpt_xml = reports_dir / "JOBHUNTER_AI_REPORT_task.xml"
    write_task_xml(out_path=disc_xml, task_name="JOBHUNTER_AI", project_root=project_root, interval_hours=2, on_logon=False)
    write_monitor_task_xml(out_path=mon_xml, project_root=project_root, interval_hours=2)
    write_report_task_xml(out_path=rpt_xml, project_root=project_root, interval_hours=6)
    return {"JOBHUNTER_AI": disc_xml, "JOBHUNTER_AI_MONITOR": mon_xml, "JOBHUNTER_AI_REPORT": rpt_xml}


def register_windows_task(task_name: str, xml_path: Path) -> dict[str, object]:
    cmd = ["schtasks", "/Create", "/TN", task_name, "/XML", str(xml_path), "/F"]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "command": " ".join(cmd),
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }
