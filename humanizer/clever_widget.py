from __future__ import annotations

from pathlib import Path


def generate_widget_host_html(snippet_html: str, out_path: Path) -> Path:
    """Wrap a user's legitimately obtained Clever embeddable widget snippet in a local review page.

    Keeps Clever branding intact; does NOT scrape or intercept widget internals.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>JOBHUNTER AI — Official Clever Widget Workbench</title>
  <style>
    body {{ font-family: system-ui, sans-serif; max-width: 960px; margin: 24px auto; padding: 0 16px; }}
    .note {{ background: #f4f6f8; border-left: 4px solid #2563eb; padding: 12px; margin-bottom: 16px; }}
  </style>
</head>
<body>
  <h1>JOBHUNTER AI — Clever AI Humanizer Widget</h1>
  <div class="note">
    This page hosts your official embeddable Clever AI Humanizer widget as provided in your Clever account.
    Copy pending items from <code>output/clever_queue/</code>, process them inside the widget, then import the
    actual returned text via <code>py -3.13 main.py humanize import &lt;file.json&gt;</code>.
  </div>
  <div id="clever-widget-container">
    {snippet_html}
  </div>
</body>
</html>
"""
    out_path.write_text(html, encoding="utf-8")
    return out_path
