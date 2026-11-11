import html
import json
import re
from pathlib import Path
from datetime import datetime

import pandas as pd
import streamlit as st

# Streamlit page configuration must be the first Streamlit command.
st.set_page_config(
    page_title="ContentForge",
    page_icon="◈",
    layout="wide",
    initial_sidebar_state="expanded",
)

from database import (
    initialize, add_asset, get_assets, get_stats,
    get_queued_assets, get_failed_assets, update_asset_status,
    delete_asset, delete_creator_assets, delete_queued_assets, update_asset_identity
)
from discovery import discover_url, DiscoveryError
from downloader import download_asset
from instagram_bridge import start_bridge, read_inbox, clear_inbox

ROOT = Path(__file__).resolve().parent
DOWNLOAD_ROOT = ROOT / "downloads"
initialize()
bridge_ok = start_bridge()
delete_notice = st.session_state.pop("contentforge_delete_notice", None)

# ---------- Data helpers ----------
def parse_json(value):
    try:
        return json.loads(value) if value else {}
    except Exception:
        return {}


def shortcode_from_asset(asset):
    meta = parse_json(asset.get("metadata_json"))
    return str(meta.get("shortcode") or meta.get("post_shortcode") or asset.get("extractor_id") or "")


def sidecar_for(asset):
    path = Path(asset.get("file_path") or "")
    shortcode = shortcode_from_asset(asset)
    candidates = []
    if path.is_file():
        candidates.extend([path.with_suffix(path.suffix + ".json"), path.with_suffix(".json")])
    creator_dir = DOWNLOAD_ROOT / (asset.get("platform") or "Unknown") / (asset.get("creator") or "Unknown Creator")
    if creator_dir.exists() and shortcode:
        candidates.extend(creator_dir.glob(f"{shortcode}*.json"))
        candidates.extend(creator_dir.glob(f"*{shortcode}*.json"))
    for candidate in candidates:
        if candidate.is_file():
            try:
                return json.loads(candidate.read_text(encoding="utf-8"))
            except Exception:
                pass
    return {}


def metadata_for(asset):
    meta = parse_json(asset.get("metadata_json"))
    sidecar = sidecar_for(asset)
    merged = dict(meta)
    merged.update({k: v for k, v in sidecar.items() if v not in (None, "", [], {})})
    return merged


def fmt_duration(value):
    try:
        seconds = int(float(value))
        return f"{seconds // 60}:{seconds % 60:02d}" if seconds >= 60 else f"0:{seconds:02d}"
    except Exception:
        return "—"


def fmt_date(value):
    if not value:
        return "Date unavailable"
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value).strftime("%d %b %Y")
        raw = str(value).replace("-", "")
        if len(raw) >= 8 and raw[:8].isdigit():
            return datetime.strptime(raw[:8], "%Y%m%d").strftime("%d %b %Y")
        return str(value)[:16]
    except Exception:
        return str(value)[:16]


def local_thumbnail(asset, meta):
    path = Path(asset.get("file_path") or "")
    shortcode = shortcode_from_asset(asset)
    candidates = []
    if path.is_file():
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            candidates.extend([path.with_suffix(ext), path.parent / f"{path.stem}{ext}"])
    creator_dir = DOWNLOAD_ROOT / (asset.get("platform") or "Unknown") / (asset.get("creator") or "Unknown Creator")
    if creator_dir.exists() and shortcode:
        for ext in ("jpg", "jpeg", "png", "webp"):
            candidates.extend(creator_dir.glob(f"{shortcode}*.{ext}"))
    for item in candidates:
        if item.is_file():
            return str(item)
    return meta.get("display_url") or asset.get("thumbnail")


def remove_local_asset_files(asset):
    """Delete only files belonging to this asset and only inside downloads/."""
    raw = asset.get("file_path")
    if not raw:
        return
    try:
        media = Path(raw).resolve()
        base = DOWNLOAD_ROOT.resolve()
        if base not in media.parents or not media.is_file():
            return
        candidates = {media, media.with_suffix(media.suffix + ".json"), media.with_suffix(".info.json")}
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            candidates.add(media.with_suffix(ext))
        for candidate in candidates:
            try:
                resolved = candidate.resolve()
                if base in resolved.parents and resolved.is_file():
                    resolved.unlink()
            except (OSError, ValueError):
                pass
    except (OSError, ValueError):
        pass


def clean_text(value, limit=100):
    return html.escape(re.sub(r"\s+", " ", str(value or "")).strip()[:limit])


# ---------- Visual system ----------
def inject_css():
    st.markdown(r"""
    <style>
    :root {
      --paper:#F4F0E6; --paper2:#FFFCF4; --ink:#191919; --muted:#6D6A62;
      --blue:#3155D9; --blue-dark:#203CA8; --lime:#D9F34A; --coral:#EF684B;
      --line:#252525; --soft-line:#D8D1C2; --white:#FFFDF7;
    }
    html, body, [class*="css"] { font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
    .stApp { background:var(--paper); color:var(--ink); }
    [data-testid="stHeader"] { background:rgba(244,240,230,.94); }
    [data-testid="stSidebar"] { background:var(--blue); border-right:3px solid var(--ink); }
    [data-testid="stSidebar"] * { color:#fffdf7; }
    [data-testid="stSidebar"] [data-testid="stRadio"] label { padding:9px 12px; border:1px solid rgba(255,255,255,.22); border-radius:9px; margin:3px 0; font-weight:700; }
    [data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked) { background:var(--lime); color:var(--ink)!important; border:2px solid var(--ink); box-shadow:3px 3px 0 var(--ink); }
    [data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked) * { color:var(--ink)!important; }
    [data-testid="stSidebar"] hr { border-color:rgba(255,255,255,.3); }
    .block-container { max-width:1540px; padding-top:1.6rem; padding-bottom:3.5rem; }
    h1,h2,h3 { color:var(--ink)!important; letter-spacing:-.055em!important; font-weight:850!important; }
    h1 { font-size:clamp(2.4rem,4vw,4.2rem)!important; line-height:.98!important; }
    h2 { font-size:1.8rem!important; }
    h3 { font-size:1.25rem!important; }
    p, label, .stMarkdown, [data-testid="stCaptionContainer"] { color:var(--ink); }
    .brand-lockup { font-size:1.45rem; font-weight:950; letter-spacing:-.07em; line-height:1; }
    .brand-mark { display:inline-grid; place-items:center; width:31px; height:31px; background:var(--lime); color:var(--ink); border:2px solid var(--ink); border-radius:8px; margin-right:7px; font-size:1.1rem; }
    .side-kicker { color:#DCE4FF; font-size:.65rem; font-weight:800; letter-spacing:.18em; text-transform:uppercase; margin:12px 0 8px; }
    .eyebrow { display:inline-block; font-size:.68rem; font-weight:900; letter-spacing:.17em; text-transform:uppercase; color:var(--blue); margin-bottom:9px; }
    .hero { position:relative; overflow:hidden; background:var(--blue); color:white; border:3px solid var(--ink); border-radius:4px; padding:30px 32px; box-shadow:8px 8px 0 var(--ink); margin:3px 8px 28px 0; }
    .hero:after { content:"◈"; position:absolute; right:24px; top:-43px; color:var(--lime); font-size:12rem; line-height:1; transform:rotate(12deg); opacity:.95; }
    .hero .eyebrow { color:var(--lime); }
    .hero-title { position:relative; z-index:1; font-size:clamp(2.1rem,4vw,3.7rem); line-height:.98; letter-spacing:-.07em; font-weight:950; max-width:760px; color:white; }
    .hero-sub { position:relative; z-index:1; margin-top:13px; color:#E5E9FF; max-width:650px; font-size:.98rem; }
    .section-kicker { font-size:.68rem; letter-spacing:.15em; text-transform:uppercase; font-weight:900; color:var(--muted); }
    .metric-card { background:var(--paper2); border:2px solid var(--ink); padding:16px 17px; min-height:116px; box-shadow:4px 4px 0 var(--ink); }
    .metric-label { font-size:.68rem; letter-spacing:.12em; text-transform:uppercase; font-weight:900; color:var(--muted); }
    .metric-value { font-size:2.35rem; font-weight:950; letter-spacing:-.07em; line-height:1.1; margin-top:8px; }
    .metric-card.lime { background:var(--lime); }
    .metric-card.blue { background:#DCE4FF; }
    .metric-card.coral { background:#FFE0D7; }
    .metric-card.ink { background:#242424; color:white; }
    .metric-card.ink .metric-label,.metric-card.ink .metric-value { color:white; }
    .panel { background:var(--paper2); border:2px solid var(--ink); padding:18px; box-shadow:4px 4px 0 var(--ink); }
    .panel-blue { background:#DCE4FF; }
    .panel-lime { background:var(--lime); }
    .asset-card { background:var(--paper2); border:2px solid var(--ink); padding:10px; height:100%; box-shadow:3px 3px 0 var(--ink); }
    .asset-title { font-size:.91rem; font-weight:850; line-height:1.25; margin:.55rem 0 .25rem; color:var(--ink); overflow-wrap:anywhere; }
    .asset-meta { font-size:.73rem; line-height:1.45; color:var(--muted); }
    .pill { display:inline-block; padding:3px 8px; border:1.5px solid var(--ink); border-radius:3px; font-size:.64rem; font-weight:900; text-transform:uppercase; margin:5px 4px 0 0; background:#E9E5DA; color:var(--ink); }
    .pill-ok { background:var(--lime); }
    .pill-warn { background:#FFE4A8; }
    .pill-bad { background:#FFD0C5; }
    .stButton>button, .stDownloadButton>button { border:2px solid var(--ink)!important; border-radius:4px!important; font-weight:850!important; box-shadow:3px 3px 0 var(--ink); transition:transform .12s ease,box-shadow .12s ease; min-height:2.65rem; }
    .stButton>button:hover, .stDownloadButton>button:hover { transform:translate(2px,2px); box-shadow:1px 1px 0 var(--ink); border-color:var(--ink)!important; }
    .stButton>button[kind="primary"] { background:var(--lime)!important; color:var(--ink)!important; }
    .stButton>button[kind="secondary"] { background:var(--paper2)!important; color:var(--ink)!important; }
    div[data-baseweb="input"]>div, div[data-baseweb="select"]>div, .stTextArea textarea { background:var(--paper2)!important; border:1.5px solid var(--ink)!important; border-radius:3px!important; color:var(--ink)!important; }
    [data-testid="stDataEditor"] { border:2px solid var(--ink); }
    [data-testid="stTabs"] button { font-weight:850!important; color:var(--ink)!important; }
    [data-testid="stTabs"] button[aria-selected="true"] { border-bottom:4px solid var(--blue)!important; }
    [data-testid="stExpander"] { border:1.5px solid var(--ink)!important; border-radius:3px!important; background:var(--paper2)!important; }
    [data-testid="stAlert"] { border:1.5px solid var(--ink); border-radius:3px; }
    [data-testid="stProgressBar"] > div > div { background:var(--blue)!important; }
    [data-testid="stMetric"] { background:var(--paper2); border:2px solid var(--ink); padding:12px; box-shadow:3px 3px 0 var(--ink); }
    [data-testid="stMetricValue"] { font-weight:950; letter-spacing:-.06em; }
    .tiny-note { color:var(--muted); font-size:.75rem; }
    .stCheckbox label { font-weight:650; }
    /* DARK PAPER: charcoal stock, cobalt ink, acid-lime signal */
    :root {
      --paper:#11141B; --paper2:#1C212B; --ink:#F3F0E8; --muted:#A7A9B2;
      --blue:#3155D9; --blue-dark:#203CA8; --lime:#D9F34A; --coral:#FF8066;
      --line:#080A0F; --soft-line:#343B49; --white:#F3F0E8;
    }
    .stApp { background:var(--paper)!important; color:var(--ink)!important; }
    [data-testid="stHeader"] { background:rgba(17,20,27,.96)!important; }
    [data-testid="stSidebar"] { background:#202B55!important; border-right:3px solid #080A0F!important; }
    h1,h2,h3,p,label,.stMarkdown,[data-testid="stCaptionContainer"],.stText,
    [data-testid="stMarkdownContainer"] { color:var(--ink); }
    .brand-mark { border-color:#080A0F; }
    .hero { border-color:#080A0F; box-shadow:8px 8px 0 #080A0F; }
    .metric-card,.panel,.asset-card,[data-testid="stMetric"] { background:var(--paper2)!important; color:var(--ink)!important; border-color:#080A0F!important; box-shadow:4px 4px 0 #080A0F!important; }
    .metric-card.lime,.panel-lime { background:#D9F34A!important; color:#171A20!important; }
    .metric-card.lime *, .panel-lime * { color:#171A20!important; }
    .metric-card.blue,.panel-blue { background:#26345F!important; color:#F3F0E8!important; }
    .metric-card.coral { background:#482B2A!important; color:#FFF0E9!important; }
    .metric-card.ink { background:#090B10!important; }
    .asset-title { color:#F3F0E8!important; }
    .asset-meta,.metric-label,.section-kicker,.tiny-note { color:#A7A9B2!important; }
    .pill { border-color:#586071; background:#303746; color:#F3F0E8; }
    .pill-ok { background:#D9F34A; color:#171A20; border-color:#171A20; }
    .pill-warn { background:#604A24; color:#FFE4A8; }
    .pill-bad { background:#5B302D; color:#FFD0C5; }
    .stButton>button[kind="secondary"],.stDownloadButton>button { background:#252B37!important; color:#F3F0E8!important; }
    div[data-baseweb="input"]>div, div[data-baseweb="select"]>div, .stTextArea textarea,
    [data-baseweb="popover"], [data-baseweb="menu"] { background:#202632!important; border-color:#586071!important; color:#F3F0E8!important; }
    input,textarea,[data-baseweb="select"] * { color:#F3F0E8!important; }
    [data-testid="stDataEditor"], [data-testid="stExpander"] { background:#1C212B!important; border-color:#586071!important; color:#F3F0E8!important; }
    [data-testid="stTabs"] button { color:#D6D8DF!important; }
    [data-testid="stTabs"] button[aria-selected="true"] { border-bottom-color:var(--lime)!important; color:var(--lime)!important; }
    [data-testid="stAlert"] { background:#202632!important; border-color:#586071!important; color:#F3F0E8!important; }
    [data-testid="stMetricLabel"],[data-testid="stMetricValue"] { color:#F3F0E8!important; }
    [data-testid="stProgressBar"] > div { background:#343B49!important; }
    [data-testid="stCheckbox"] label, [data-testid="stRadio"] label { color:#F3F0E8!important; }
    [data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked) { color:#171A20!important; }
    a { color:#AFC0FF!important; }
    @media (max-width: 800px) { .hero { padding:22px; } .hero:after { right:-12px; opacity:.35; } .block-container { padding-left:1rem; padding-right:1rem; } }
    </style>
    """, unsafe_allow_html=True)


inject_css()
if delete_notice:
    st.success(delete_notice)

# ---------- Sidebar navigation ----------
nav_items = ["Overview", "Library", "Downloads", "Add content", "Settings"]
if "nav_target" in st.session_state:
    st.session_state["active_page"] = st.session_state.pop("nav_target")
if st.session_state.get("active_page") not in nav_items:
    st.session_state["active_page"] = "Overview"

with st.sidebar:
    st.markdown('<div class="brand-lockup"><span class="brand-mark">◈</span>CONTENT<br>FORGE</div>', unsafe_allow_html=True)
    st.markdown('<div class="side-kicker">THE CREATIVE CONTROL ROOM</div>', unsafe_allow_html=True)
    page = st.radio("Workspace", nav_items, key="active_page", label_visibility="collapsed")
    st.divider()
    stats = get_stats()
    st.markdown(f"**{stats['total']}** assets collected")
    st.caption("LOCAL-FIRST WORKSPACE")
    st.caption("● Windows · SQLite · Private")


def page_header(kicker, title, subtitle=None):
    st.markdown(f'<div class="eyebrow">{kicker}</div>', unsafe_allow_html=True)
    st.title(title)
    if subtitle:
        st.caption(subtitle)


def metric_card(label, value, style=""):
    st.markdown(
        f'<div class="metric-card {style}"><div class="metric-label">{label}</div><div class="metric-value">{value}</div></div>',
        unsafe_allow_html=True,
    )


# ---------- Overview ----------
if page == "Overview":
    st.markdown("""
    <div class="hero">
      <div class="eyebrow">YOUR CONTENT. YOUR RULES.</div>
      <div class="hero-title">Collect boldly.<br>Organise beautifully.</div>
      <div class="hero-sub">A local-first command centre for discovering, acquiring and organising video content from Instagram and YouTube.</div>
    </div>
    """, unsafe_allow_html=True)
    stats = get_stats()
    cols = st.columns(4)
    metrics = [
        ("LIBRARY ASSETS", stats["total"], ""),
        ("DOWNLOADED", stats["downloaded"], "lime"),
        ("IN THE QUEUE", stats["queued"], "blue"),
        ("NEEDS ATTENTION", stats["failed"], "coral"),
    ]
    for col, (label, value, style) in zip(cols, metrics):
        with col:
            metric_card(label, value, style)
    st.write("")
    left, right = st.columns([1.35, .85], gap="large")
    with left:
        page_header("FRESH OFF THE PRESS", "Recently collected")
        recent = get_assets()[:7]
        if not recent:
            st.markdown('<div class="panel">Your library is a blank canvas. Add your first Instagram or YouTube source to get started.</div>', unsafe_allow_html=True)
        else:
            for asset in recent[:6]:
                meta = metadata_for(asset)
                title = clean_text(meta.get("description") or asset.get("title") or "Untitled", 145)
                status = asset.get("status") or "Queued"
                st.markdown(
                    f'<div class="panel" style="padding:12px 15px;margin-bottom:10px;box-shadow:2px 2px 0 #191919;">'
                    f'<div class="section-kicker">{clean_text(asset.get("platform") or "Unknown",24)} · {clean_text(asset.get("creator") or "Unknown creator",60)}</div>'
                    f'<div style="font-weight:850;margin:5px 0;">{title}</div>'
                    f'<div class="tiny-note">{status} · {fmt_date(meta.get("post_date") or asset.get("upload_date"))}</div></div>',
                    unsafe_allow_html=True,
                )
    with right:
        st.markdown('<div class="panel panel-lime"><div class="section-kicker">MAKE SOMETHING HAPPEN</div><h3>What are we collecting today?</h3><p>Jump straight into your workflow.</p></div>', unsafe_allow_html=True)
        if st.button("＋  Collect new content", type="primary", use_container_width=True):
            st.session_state["nav_target"] = "Add content"
            st.rerun()
        if st.button("▦  Explore the library", use_container_width=True):
            st.session_state["nav_target"] = "Library"
            st.rerun()
        if st.button("↓  Process download queue", use_container_width=True):
            st.session_state["nav_target"] = "Downloads"
            st.rerun()
        st.write("")
        st.markdown('<div class="panel panel-blue"><div class="section-kicker">LIBRARY PROGRESS</div><h3>' + str(stats["downloaded"]) + ' / ' + str(stats["total"]) + ' ready</h3></div>', unsafe_allow_html=True)
        st.progress(min(1.0, stats["downloaded"] / max(1, stats["total"])))
        st.caption("Downloaded assets compared with everything catalogued.")

# ---------- Library ----------
elif page == "Library":
    page_header("THE COLLECTION", "A library with a point of view.", "Search, inspect, organise and remove the content you've collected.")
    assets = get_assets()
    if assets:
        creator_pairs = sorted({((a.get("platform") or "Unknown"), (a.get("creator") or "Unknown Creator")) for a in assets})
        with st.expander(f"CREATOR MANAGEMENT  ·  {len(creator_pairs)} creators", expanded=False):
            st.caption("Remove a creator and all of their catalogue entries and local media files.")
            for creator_platform, creator_name in creator_pairs:
                creator_rows = [a for a in assets if (a.get("platform") or "Unknown") == creator_platform and (a.get("creator") or "Unknown Creator") == creator_name]
                with st.container(border=True):
                    c1, c2, c3 = st.columns([2, 1, 1])
                    c1.markdown(f"**{creator_name}**  \n<small>{creator_platform} · {len(creator_rows)} assets</small>", unsafe_allow_html=True)
                    confirm_key = f"confirm_delete_creator_{creator_platform}_{creator_name}"
                    confirm = c2.checkbox("Confirm", key=confirm_key)
                    if c3.button("Delete creator", key=f"delete_creator_{creator_platform}_{creator_name}", disabled=not confirm, use_container_width=True):
                        for row in creator_rows:
                            remove_local_asset_files(row)
                        deleted_rows = delete_creator_assets(creator_platform, creator_name)
                        st.session_state["contentforge_delete_notice"] = f"Deleted {len(deleted_rows)} item(s) for {creator_name}."
                        st.rerun()

    if not assets:
        st.markdown('<div class="panel panel-lime"><h3>Nothing here. Yet.</h3><p>Your next favourite creator is one URL away.</p></div>', unsafe_allow_html=True)
        if st.button("＋ Add content", type="primary"):
            st.session_state["nav_target"] = "Add content"
            st.rerun()
    else:
        df = pd.DataFrame(assets)
        f1, f2, f3, f4 = st.columns([2, 1, 1, 1])
        with f1:
            query = st.text_input("SEARCH THE ARCHIVE", placeholder="Creator, caption, hashtag, shortcode…")
        with f2:
            platform = st.selectbox("PLATFORM", ["All"] + sorted(df["platform"].fillna("Unknown").unique().tolist()))
        with f3:
            status = st.selectbox("STATUS", ["All"] + sorted(df["status"].fillna("Unknown").unique().tolist()))
        with f4:
            creator_options = ["All"] + sorted(df["creator"].fillna("Unknown").unique().tolist())
            creator = st.selectbox("CREATOR", creator_options)
        filtered = []
        q = query.casefold().strip()
        for asset in assets:
            meta = metadata_for(asset)
            tags_value = meta.get("tags") or []
            if not isinstance(tags_value, (list, tuple)):
                tags_value = [str(tags_value)]
            haystack = " ".join(str(x or "") for x in [
                asset.get("title"), asset.get("creator"), asset.get("source_url"),
                meta.get("description"), " ".join(map(str, tags_value)),
                meta.get("shortcode"), meta.get("post_shortcode")
            ]).casefold()
            if q and q not in haystack:
                continue
            if platform != "All" and asset.get("platform") != platform:
                continue
            if status != "All" and asset.get("status") != status:
                continue
            if creator != "All" and (asset.get("creator") or "Unknown") != creator:
                continue
            filtered.append((asset, meta))
        st.markdown(f'<div class="section-kicker">SHOWING {len(filtered)} OF {len(assets)} ASSETS</div>', unsafe_allow_html=True)
        if filtered:
            cols = st.columns(4, gap="medium")
            for index, (asset, meta) in enumerate(filtered):
                with cols[index % 4]:
                    with st.container():
                        thumb = local_thumbnail(asset, meta)
                        if thumb:
                            try:
                                st.image(thumb, use_container_width=True)
                            except Exception:
                                st.markdown('<div class="asset-card" style="height:150px;display:grid;place-items:center;">PREVIEW UNAVAILABLE</div>', unsafe_allow_html=True)
                        else:
                            st.markdown('<div class="asset-card" style="height:150px;display:grid;place-items:center;background:#DCE4FF;">NO PREVIEW</div>', unsafe_allow_html=True)
                        title = clean_text(meta.get("description") or asset.get("title") or "Untitled", 95)
                        status_value = asset.get("status") or "Queued"
                        status_class = "pill-ok" if status_value == "Downloaded" else ("pill-bad" if status_value == "Failed" else "pill-warn")
                        st.markdown(
                            f'<div class="asset-title">{title}</div>'
                            f'<div class="asset-meta">{clean_text(asset.get("creator") or "Unknown creator",48)} · {fmt_date(meta.get("post_date") or asset.get("upload_date"))}</div>'
                            f'<div><span class="pill">{clean_text(asset.get("platform") or "Unknown",20)}</span><span class="pill {status_class}">{status_value}</span></div>',
                            unsafe_allow_html=True,
                        )
                        tags = meta.get("tags") or []
                        if not isinstance(tags, (list, tuple)):
                            tags = [str(tags)]
                        if tags:
                            st.caption(" · ".join(str(t) for t in tags[:3]))
                        delete_confirm_key = f"card_delete_confirm_{asset['id']}"
                        card_delete_confirm = st.checkbox("Confirm delete", key=delete_confirm_key, help="Deletes this library entry and its local media/sidecar files.")
                        if st.button("Delete video", key=f"card_delete_button_{asset['id']}", disabled=not card_delete_confirm, use_container_width=True):
                            remove_local_asset_files(asset)
                            delete_asset(asset["id"])
                            st.session_state["contentforge_delete_notice"] = f"Deleted '{asset.get('title') or 'video'}' from the library."
                            st.rerun()
                        with st.expander("DETAILS + SOURCE"):
                            st.write(str(meta.get("description") or asset.get("title") or "No caption")[:1500])
                            st.caption(f"Shortcode: {shortcode_from_asset(asset) or '—'}")
                            st.caption(f"Duration: {fmt_duration(meta.get('audio_duration') or asset.get('duration'))} · Likes: {meta.get('likes', '—')}")
                            st.caption(f"Published: {fmt_date(meta.get('post_date') or asset.get('upload_date'))}")
                            if asset.get("source_url"):
                                st.link_button("Open source ↗", asset["source_url"], use_container_width=True)
                            media_path = Path(asset.get("file_path") or "")
                            if media_path.is_file():
                                if media_path.suffix.lower() in {".mp4", ".mov", ".webm", ".m4v"}:
                                    st.video(str(media_path))
                                else:
                                    st.image(str(media_path), use_container_width=True)
                            if asset.get("error"):
                                st.error(asset["error"][:1000])
        else:
            st.warning("No assets match these filters. Try broadening your search.")

# ---------- Downloads ----------
elif page == "Downloads":
    page_header("THE ACQUISITION STATION", "Queue it. Batch it. Own it.", "Downloads run locally and sequentially. Each batch finishes before you start the next.")
    queued = get_queued_assets()
    failed = get_failed_assets()
    c1, c2, c3 = st.columns(3)
    with c1: metric_card("WAITING IN QUEUE", len(queued), "blue")
    with c2: metric_card("FAILED / RETRY", len(failed), "coral")
    with c3: metric_card("BATCH SIZE", st.session_state.get("batch_size", 10), "lime")
    st.write("")
    batch_size = st.number_input("ITEMS PER BATCH", min_value=1, max_value=50, value=10, step=1, key="batch_size")
    qtab, ftab = st.tabs([f"QUEUE · {len(queued)}", f"FAILED · {len(failed)}"])
    with qtab:
        queue_widget_version = st.session_state.get("queue_widget_version", 0)
        select_all_key = f"queue_select_all_{queue_widget_version}"
        editor_key = f"queue_editor_{queue_widget_version}"
        remove_confirm_key = f"confirm_remove_queue_items_{queue_widget_version}"
        if queued:
            queue_df = pd.DataFrame([{
                "Select": False, "id": item["id"], "platform": item.get("platform"),
                "creator": item.get("creator"), "title": item.get("title"),
                "source_url": item.get("source_url")
            } for item in queued])
            select_all = st.checkbox("SELECT ALL QUEUED VIDEOS", key=select_all_key)
            if select_all:
                queue_df["Select"] = True
            edited_queue = st.data_editor(
                queue_df, hide_index=True, use_container_width=True,
                disabled=["id", "platform", "creator", "title", "source_url"],
                column_config={
                    "Select": st.column_config.CheckboxColumn("Select"),
                    "id": st.column_config.NumberColumn("ID", width="small"),
                    "source_url": st.column_config.LinkColumn("Source URL")
                }, key=editor_key
            )
            selected_ids = edited_queue.loc[edited_queue["Select"], "id"].astype(int).tolist()
            st.caption(f"{len(selected_ids)} selected · {len(queued) - len(selected_ids)} unselected · Batch cap {int(batch_size)}")
            remove_confirm = st.checkbox("I confirm I want to remove the selected items from the queue", key=remove_confirm_key, disabled=not selected_ids)
            if st.button(f"✕  Remove selected from queue ({len(selected_ids)})", disabled=not selected_ids or not remove_confirm, use_container_width=True):
                removed = delete_queued_assets(selected_ids)
                st.session_state["queue_widget_version"] = queue_widget_version + 1
                st.session_state["queue_notice"] = f"Removed {removed} queued item(s). Downloaded media files were not touched."
                st.rerun()
        else:
            selected_ids = []
            st.markdown('<div class="panel panel-lime"><h3>Queue is clear.</h3><p>Find something worth collecting and send it here.</p></div>', unsafe_allow_html=True)
        queue_notice = st.session_state.pop("queue_notice", None)
        if queue_notice:
            st.success(queue_notice)
    with ftab:
        if failed:
            for item in failed:
                with st.expander(f"#{item['id']} · {item.get('title') or 'Untitled'}"):
                    st.write(item.get("source_url"))
                    st.code(item.get("error") or "No error recorded.")
        else:
            st.markdown('<div class="panel panel-lime">No failed downloads. Nothing to retry.</div>', unsafe_allow_html=True)

    a, b = st.columns(2)
    with a:
        start = st.button("↓  Download selected batch", type="primary", disabled=not selected_ids, use_container_width=True)
    with b:
        retry = st.button("↻  Retry failed batch", disabled=not failed, use_container_width=True)
    if start or retry:
        if retry:
            retry_ids = st.multiselect("Select failed items to retry (empty = none)", [x["id"] for x in failed], default=[x["id"] for x in failed], format_func=lambda x: next((f"#{x} · {a.get('title') or 'Untitled'}" for a in failed if a["id"] == x), str(x)))
            items = [x for x in failed if x["id"] in retry_ids][:int(batch_size)]
        else:
            items = [x for x in queued if x["id"] in selected_ids][:int(batch_size)]
        if not items:
            st.warning("No items selected for this batch.")
        else:
            progress = st.progress(0, text="Starting batch…")
            for i, asset in enumerate(items, 1):
                if (asset.get("platform") or "").lower() == "unknown" and ("youtube.com" in (asset.get("source_url") or "") or "youtu.be" in (asset.get("source_url") or "")):
                    asset["platform"] = "YouTube"
                    if not asset.get("creator") or asset.get("creator") == "Unknown Creator":
                        asset_meta = parse_json(asset.get("metadata_json"))
                        asset["creator"] = asset_meta.get("channel") or asset_meta.get("uploader") or "Unknown Creator"
                    update_asset_identity(asset["id"], platform="YouTube", creator=asset.get("creator"))
                update_asset_status(asset["id"], "In Progress", error=None)
                try:
                    path = download_asset(asset, instagram_browser_cookies=False, instagram_cookies_file=None)
                    update_asset_status(asset["id"], "Downloaded", file_path=path, error=None)
                    st.success(f"Downloaded · {asset.get('title') or asset['id']}")
                except Exception as exc:
                    update_asset_status(asset["id"], "Failed", error=str(exc)[:3000])
                    st.error(f"Failed · {asset.get('title') or asset['id']}: {exc}")
                progress.progress(i / len(items), text=f"Processed {i}/{len(items)}")
            st.success(f"Batch complete: {len(items)} processed.")
            st.rerun()

# ---------- Add content ----------
elif page == "Add content":
    page_header("THE COLLECTION DESK", "Find it. Bring it in.", "Collect through your normal browser session or discover public YouTube sources.")
    left, right = st.columns([1.05, .95], gap="large")
    with left:
        st.markdown('<div class="panel panel-blue"><div class="section-kicker">01 / INSTAGRAM</div><h3>Bring your browser along.</h3><p>Use your existing Chrome login. ContentForge imports links collected by its local extension.</p></div>', unsafe_allow_html=True)
        if bridge_ok:
            st.success("Chrome bridge connected · 127.0.0.1:8765")
        else:
            st.error("Chrome bridge unavailable. Restart ContentForge and check port 8765.")
        st.markdown("**Collect in Chrome**")
        st.markdown("1. Open Instagram in your normal Chrome profile.\n2. Visit a creator profile and scroll to load posts/Reels.\n3. Click the ContentForge extension → **Collect visible Instagram links**.")
        pending = read_inbox()
        st.markdown(f'<div class="metric-card lime"><div class="metric-label">LINKS WAITING TO IMPORT</div><div class="metric-value">{len(pending)}</div></div>', unsafe_allow_html=True)
        if st.button("Import Chrome links  ↗", type="primary", disabled=not pending, use_container_width=True):
            added = skipped = 0
            for item in pending:
                if add_asset(item):
                    added += 1
                else:
                    skipped += 1
            clear_inbox()
            st.success(f"Imported {added} new items · {skipped} duplicates skipped.")
            st.rerun()
        with st.expander("Chrome extension setup + privacy"):
            st.markdown("1. Open `chrome://extensions`.\n2. Enable Developer mode.\n3. Choose **Load unpacked** and select the `chrome_extension` folder.\n4. Pin ContentForge Instagram Collector.")
            st.warning("Instagram session cookies are transferred to the local-only bridge and stored in data/instagram_session_cookies.txt. Treat this file like a password. Never share it.")
    with right:
        st.markdown('<div class="panel panel-lime"><div class="section-kicker">02 / YOUTUBE</div><h3>Drop a source. Build a queue.</h3><p>Paste a channel, playlist or individual video URL to catalogue accessible items.</p></div>', unsafe_allow_html=True)
        url = st.text_input("YOUTUBE SOURCE URL", placeholder="https://www.youtube.com/@creator/shorts")
        limit = st.number_input("MAXIMUM ITEMS TO CATALOGUE", 1, 500, 50, 10)
        if st.button("Discover YouTube content", type="primary", disabled=not url.strip(), use_container_width=True):
            with st.spinner("Discovering accessible content…"):
                try:
                    found = discover_url(url.strip(), int(limit), False, None)
                    added = sum(1 for item in found if add_asset(item))
                    st.success(f"Discovered {len(found)} entries · {added} new items added.")
                except DiscoveryError as exc:
                    st.error(str(exc))
                except Exception as exc:
                    st.exception(exc)
        st.caption("Discovery limits apply to the current scan. Re-running a source may return already catalogued items.")

# ---------- Settings ----------
elif page == "Settings":
    page_header("UNDER THE HOOD", "Your setup. Your machine.", "ContentForge keeps its catalogue and downloaded media on this PC.")
    st.markdown('<div class="panel panel-blue"><div class="section-kicker">LOCAL STORAGE</div><h3>Where everything lives</h3></div>', unsafe_allow_html=True)
    st.code(f"Database: {ROOT / 'data' / 'contentforge.db'}\nDownloads: {DOWNLOAD_ROOT}\nLogs: {ROOT / 'logs'}")
    st.markdown('<div class="panel"><div class="section-kicker">ENGINE ROOM</div><p><b>Instagram</b> · Chrome extension collects visible links; gallery-dl handles media downloads.</p><p><b>YouTube</b> · yt-dlp discovers and downloads accessible videos.</p><p><b>Catalogue</b> · SQLite stores asset metadata, queue status and local file paths.</p></div>', unsafe_allow_html=True)
    st.info("Only download and republish content you are authorised to use. Access to a public post does not automatically grant reuse rights.")
    st.caption("ContentForge · Local-first content workspace")
