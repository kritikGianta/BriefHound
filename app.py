import os
from pathlib import Path

import streamlit as st

from briefhound import __version__

st.set_page_config(page_title="BriefHound", page_icon=":material/travel_explore:", layout="wide")

st.title("BriefHound")
st.caption(f"Evidence-backed talent market briefs from real job postings · v{__version__}")

KEYS = ["GOOGLE_API_KEY", "GROQ_API_KEY", "ADZUNA_APP_ID", "ADZUNA_APP_KEY", "JOOBLE_API_KEY"]

st.subheader("Environment check")
cols = st.columns(len(KEYS))
for col, key in zip(cols, KEYS, strict=True):
    col.metric(key, "set" if os.getenv(key) else "missing")

data_dir = Path(os.getenv("DATA_DIR", "data"))
try:
    data_dir.mkdir(parents=True, exist_ok=True)
    probe = data_dir / ".write_probe"
    probe.write_text("ok")
    probe.unlink()
    st.success(f"Data directory {data_dir} is writable.")
except OSError as exc:
    st.error(f"Data directory {data_dir} is not writable: {exc}")

st.info("Scaffold only. The agent is wired in from Phase 3 onwards.")
