import re
import difflib
import json
import requests
import streamlit as st
from dotenv import load_dotenv
from anthropic import Anthropic
import edgar_pull
from edgar_sections import get_clean_mdna
from edgar_diff import split_sentences, diff_sentences_filtered
from edgar_pull import calendar_label
from edgar_report import (
    get_cik_from_ticker, get_two_most_recent_filings,
    normalize_number, extract_numbers, verify_item, build_prompt,
    HEADERS
)

load_dotenv()
client = Anthropic()

st.set_page_config(page_title="Filing Narrative Drift", layout="centered")

st.markdown("""
<style>
    @import url('https://fonts.googleapis.com/css2?family=EB+Garamond:wght@400;500;600&display=swap');

    html, body, [class*="css"] {
        font-family: 'EB Garamond', Georgia, serif;
        color: #111111;
    }

    p, li, .stMarkdown, div[data-testid="stMarkdownContainer"] {
        font-family: 'EB Garamond', Georgia, serif !important;
        color: #111111 !important;
    }

    /* Explicitly protect Streamlit's icon fonts (expander arrows, etc.)
       from the serif override above, otherwise the arrow ligature renders
       as literal text instead of an icon glyph. */
    [class*="material-icons"], [class*="material-symbols"], span[data-testid="stIconMaterial"] {
        font-family: 'Material Symbols Rounded', 'Material Icons' !important;
    }

    .block-container {
        background-color: #FFFFFF;
        max-width: 780px;
        padding-top: 2.5rem;
    }

    h1, h2, h3, h4 {
        font-family: 'EB Garamond', Georgia, serif !important;
        color: #1E3A8A !important;
        font-weight: 600 !important;
    }

    h1 { font-size: 2.2rem !important; }

    label {
        font-family: 'EB Garamond', Georgia, serif !important;
        color: #1E3A8A !important;
        font-weight: 600 !important;
        font-size: 0.95rem !important;
    }

    .stTextInput input, .stTextArea textarea {
        font-family: 'EB Garamond', Georgia, serif !important;
        background-color: #FFFFFF !important;
        color: #111111 !important;
        border: 1px solid #C9CBD1 !important;
        border-radius: 4px !important;
    }

    .stButton>button {
        font-family: 'EB Garamond', Georgia, serif !important;
        background-color: #1E3A8A !important;
        color: #FFFFFF !important;
        border-radius: 4px;
        font-weight: 600;
        padding: 0.55rem 1.6rem;
        border: none;
    }
    .stButton>button:hover { background-color: #16296A !important; }

    div[data-testid="stVerticalBlockBorderWrapper"] {
        background-color: #FFFFFF !important;
        border: 1px solid #D8D9DE !important;
        border-radius: 6px !important;
    }

    div[data-testid="stExpander"] {
        background-color: #FFFFFF !important;
        border: 1px solid #D8D9DE !important;
        border-radius: 6px !important;
    }

    hr { border-color: #D8D9DE !important; }
</style>
""", unsafe_allow_html=True)

st.markdown("""
<div style="margin-bottom: 6px;">
    <span style="font-size:0.78rem; font-weight:600; letter-spacing:0.12em; text-transform:uppercase; color:#1E3A8A;">
        The Drift Desk
    </span>
</div>
""", unsafe_allow_html=True)

st.title("Filing Narrative Drift & Materiality Flagging")

st.markdown("""
<div style="font-size:1.05rem; color:#333333; margin: -8px 0 22px 0; line-height:1.5; border-left: 3px solid #1E3A8A; padding-left: 14px;">
    Turns quarter-over-quarter filing language into thesis-tested, numerically verified signals — in minutes, not hours.
</div>
""", unsafe_allow_html=True)

st.caption("Diffs a company's two most recent 10-K/10-Q filings, checks language changes against the numbers, and flags what's actually material to your thesis.")

ticker = st.text_input("Company ticker", placeholder="e.g. ADBE, AAPL")
thesis = st.text_area(
    "Your thesis (optional)",
    placeholder="e.g. Adobe, Long. Core assumptions: (1) pricing power holds, (2) AI monetizes, ...",
    height=100
)

run = st.button("Run analysis", type="primary")

if run:
    if not ticker.strip():
        st.error("Enter a ticker first.")
        st.stop()

    with st.spinner("Looking up company..."):
        cik, company_name = get_cik_from_ticker(ticker)
    if not cik:
        st.error("Ticker not found.")
        st.stop()
    st.success(f"Found: {company_name} (CIK {cik})")

    with st.spinner("Finding two most recent filings..."):
        filings = get_two_most_recent_filings(cik)
    if len(filings) < 2:
        st.error("Could not find two filings to compare.")
        st.stop()
    newer, older = filings[0], filings[1]
    st.write(f"**Newer:** {newer['form']} filed {newer['date']}  |  **Older:** {older['form']} filed {older['date']}")

    with st.spinner("Pulling revenue and margin data..."):
        facts_url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
        facts_response = requests.get(facts_url, headers=HEADERS)
        facts_response.raise_for_status()
        facts_data = facts_response.json()

        revenue_series = edgar_pull.clean_series_revenue(facts_data)
        margin_series = edgar_pull.clean_series(facts_data, "GrossProfit")
        margin_by_end = {e["end"]: e["val"] for e in margin_series}

        numeric_lines = []
        for entry in revenue_series[-6:]:
            label = calendar_label(entry)
            rev_val = entry["val"]
            gp_val = margin_by_end.get(entry["end"])
            if gp_val:
                margin_pct = gp_val / rev_val * 100
                numeric_lines.append(f"{label}: Revenue ${rev_val:,}, Gross Margin {margin_pct:.1f}%")
        numeric_context = "Revenue and gross margin trend (most recent quarters):\n" + "\n".join(numeric_lines)

    with st.expander("Numeric data pulled", expanded=False):
        import pandas as pd
        chart_rows = []
        for entry in revenue_series[-6:]:
            label = calendar_label(entry)
            rev_val = entry["val"]
            gp_val = margin_by_end.get(entry["end"])
            if gp_val:
                chart_rows.append({"Quarter": label, "Revenue ($B)": rev_val / 1e9, "Gross Margin (%)": round(gp_val / rev_val * 100, 1)})
        if chart_rows:
            df = pd.DataFrame(chart_rows).set_index("Quarter")
            c1, c2 = st.columns(2)
            with c1:
                st.caption("Revenue ($B)")
                st.bar_chart(df["Revenue ($B)"], color="#1E3A8A")
            with c2:
                st.caption("Gross Margin (%)")
                st.line_chart(df["Gross Margin (%)"], color="#1E3A8A")
        st.text(numeric_context)

    with st.spinner("Fetching and cleaning filing text..."):
        mdna_new = get_clean_mdna(cik, newer["accession"], newer["primary_doc"])
        mdna_old = get_clean_mdna(cik, older["accession"], older["primary_doc"])
    if not mdna_new or not mdna_old:
        st.error("Could not extract MD&A from one or both filings.")
        st.stop()

    with st.spinner("Diffing filings..."):
        old_sentences = split_sentences(mdna_old)
        new_sentences = split_sentences(mdna_new)
        added, removed, cosmetic_count = diff_sentences_filtered(old_sentences, new_sentences)
    st.write(f"**Diff:** {len(added)} new sentences, {len(removed)} removed, ~{cosmetic_count} cosmetic-only (filtered out)")

    def render_word_diff(old_s, new_s):
        old_words = old_s.split()
        new_words = new_s.split()
        matcher = difflib.SequenceMatcher(None, old_words, new_words)
        html_parts = []
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                html_parts.append(" ".join(new_words[j1:j2]))
            elif tag == "delete":
                html_parts.append(f'<span style="color:#B03A2E;text-decoration:line-through;">{" ".join(old_words[i1:i2])}</span>')
            elif tag == "insert":
                html_parts.append(f'<span style="background:#DCEBDD;color:#1E5631;font-weight:600;">{" ".join(new_words[j1:j2])}</span>')
            elif tag == "replace":
                html_parts.append(f'<span style="color:#B03A2E;text-decoration:line-through;">{" ".join(old_words[i1:i2])}</span>')
                html_parts.append(f'<span style="background:#DCEBDD;color:#1E5631;font-weight:600;">{" ".join(new_words[j1:j2])}</span>')
        return " ".join(html_parts)

    with st.expander(f"See the raw diff ({len(added)} added, {len(removed)} removed sentences)"):
        st.caption("Best-matched sentence pairs, word-level changes highlighted")
        matcher = difflib.SequenceMatcher(None, [s.lower() for s in removed], [s.lower() for s in added])
        shown = 0
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag in ("replace",) and shown < 8:
                pairs = min(i2 - i1, j2 - j1)
                for k in range(pairs):
                    st.markdown(render_word_diff(removed[i1 + k], added[j1 + k]), unsafe_allow_html=True)
                    st.markdown("---")
                    shown += 1
        if shown == 0:
            st.caption("No directly paired sentences to visualize (changes were structural, not line-level rewrites).")

    final_thesis = thesis.strip() if thesis.strip() else f"{company_name}: no specific thesis provided, flag any material business changes generally."

    with st.spinner("Running materiality analysis..."):
        prompt = build_prompt(added, removed, numeric_context, final_thesis)
        response = client.messages.create(
            model="claude-sonnet-4-5",
            max_tokens=4096,
            messages=[{"role": "user", "content": prompt}]
        )
        raw_output = response.content[0].text
        clean = raw_output.strip().removeprefix("```json").removesuffix("```").strip()
        try:
            parsed = json.loads(clean)
            if isinstance(parsed, dict):
                pm_headline = parsed.get("pm_headline", "")
                items = parsed.get("items", [])
            elif isinstance(parsed, list):
                pm_headline = ""
                items = parsed
            else:
                pm_headline = ""
                items = []
        except Exception as e:
            st.error(f"Could not parse model output: {e}")
            st.text(raw_output)
            st.stop()

    full_source_text = mdna_new + " " + mdna_old
    for item in items:
        item["verification"] = verify_item(item, numeric_context, full_source_text)

    st.divider()
    st.subheader(f"{company_name} — Filing Narrative Drift Report")
    st.caption(f"Comparing {newer['form']} filed {newer['date']} vs {older['form']} filed {older['date']}")

    if pm_headline:
        st.markdown(f"""
        <div style="background:#F0F3FA;border-left:3px solid #1E3A8A;border-radius:4px;padding:14px 20px;margin:18px 0;">
            <div style="font-weight:600;color:#1E3A8A;font-size:0.8rem;letter-spacing:0.05em;text-transform:uppercase;margin-bottom:4px;">PM Headline</div>
            <div style="font-size:1.1rem;color:#111111;">{pm_headline}</div>
        </div>
        """, unsafe_allow_html=True)

    def esc(text):
        return str(text).replace("$", "\\$")

    for item in items:
        with st.container(border=True):
            st.markdown(f"#### {esc(item['theme'])}")
            st.markdown(f"**What changed:** {esc(item['what_changed'])}")
            st.markdown(f"**Ties to thesis:** {esc(item['ties_to_thesis'])}")
            st.markdown(f"**Numeric check:** {esc(item['numeric_check'])}")
            st.markdown(f"**Stated vs. inferred:** {esc(item['stated_vs_inferred'])}")
            if item["verification"].startswith("CHECK MANUALLY"):
                st.markdown(f"**Verification:** :red[{esc(item['verification'])}]")
            else:
                st.markdown(f"**Verification:** {esc(item['verification'])}")
            st.markdown(f"**Action item:** {esc(item['action_item'])}")
