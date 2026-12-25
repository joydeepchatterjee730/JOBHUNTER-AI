"""Streamlit Operational Dashboard for JOBHUNTER AI.

Run (if streamlit is installed):
    py -3.13 -m streamlit run dashboard/app.py
Otherwise use the zero-install built-in FastAPI dashboard:
    py -3.13 dashboard/local_server.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st

from ai_engine.provider_manager import ProviderManager
from application_engine.batch_review import BatchReviewManager
from core.config import load_config
from database.db import Database
from humanizer.clever_workbench import CleverWorkbench
from humanizer.humanization_status import detect_clever_integration_status
from profile_engine.profile_manager import ProfileManager

st.set_page_config(page_title="JOBHUNTER AI", layout="wide")
cfg = load_config(ROOT)
db = Database(cfg.db_path)
an = db.get_analytics()
clever = detect_clever_integration_status()
ai_statuses = ProviderManager(cfg).get_all_statuses()
prof = ProfileManager(cfg.profile_path, db).load()

st.title("JOBHUNTER AI — Autonomous Job Application Dashboard")
st.warning(f"Clever AI Humanizer Status: **{clever['status']}** — {clever['message']}")

tabs = st.tabs([
    "Overview",
    "Application Review Centre",
    "Clever AI Humanization Workbench",
    "Job Discovery",
    "Application Queue",
    "Profile",
    "Resumes",
    "Settings",
])

with tabs[0]:
    cols = st.columns(4)
    cols[0].metric("Jobs Discovered", an["total_jobs_discovered"])
    cols[1].metric("Eligible", an["eligible_jobs"])
    cols[2].metric("Verified Applied", an["apps_verified"])
    cols[3].metric("Pending User / Failed", f"{an['apps_pending_user']} / {an['apps_failed']}")
    st.json(an)

with tabs[1]:
    st.subheader("Application Review Centre")
    rc = BatchReviewManager(db, cfg.confirmations_dir, ROOT / "config" / "answer_templates.yaml").build_review_centre()
    st.json(rc["summary"])
    group_name = st.selectbox("Group", list(rc["groups"].keys()))
    st.dataframe(rc["groups"][group_name], use_container_width=True)

with tabs[2]:
    st.subheader("Clever AI Humanization Workbench")
    wb = CleverWorkbench(db)
    wcfg = wb.get_widget_config()
    st.info(wcfg["privacy_notice"])
    groups = wb.list_pending_grouped(prof)
    for g in groups:
        with st.expander(f"{g['company']} — {g['title']} ({g['app_humanization_status']})"):
            for it in g["items"]:
                st.write(f"**{it['content_type']}** — `{it['status']}`")
                st.text_area("PII-Redacted Copy for Clever", it["pii_redacted_text"], key=f"orig_{it['record_id']}")
                pasted = st.text_area("Paste Actual Clever Result", it["humanized_text"], key=f"hum_{it['record_id']}")
                confirmed = st.checkbox("I confirm Clever AI genuinely processed this text", key=f"chk_{it['record_id']}")
                if st.button("Validate & Approve", key=f"btn_{it['record_id']}"):
                    st.json(wb.submit_user_confirmed_output(record_id=it["record_id"], humanized_text=pasted, user_confirmed_clever_processed=confirmed, profile=prof))

with tabs[3]:
    st.dataframe(db.list_jobs(limit=500), use_container_width=True)

with tabs[4]:
    st.dataframe(db.list_applications(), use_container_width=True)

with tabs[5]:
    st.json(prof.model_dump())

with tabs[6]:
    st.dataframe(db.list_resume_versions(), use_container_width=True)

with tabs[7]:
    st.subheader("AI Providers")
    st.json(ai_statuses)
    st.subheader("Authorization Policy")
    st.json(cfg.application_policy)
    st.subheader("Sources")
    st.dataframe(db.get_all_source_sync_states(), use_container_width=True)
