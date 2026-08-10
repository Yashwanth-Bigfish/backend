#!/usr/bin/env python3
r"""
Jira Issue Graph Visualizer (OFFLINE / NO-CDN EDITION)
=======================================================
Parses one or more Jira "Issue" PDF exports and builds an interactive,
cyberpunk-themed dependency graph as a self-contained HTML file.

This version does NOT load anything from the internet. vis-network,
vis-timeline, and jsPDF are read from the local "vendor" folder that
ships next to this script and are embedded directly inside the
generated graph.html, so the final HTML file has zero external
requests and works fully offline (double-click it, no wifi needed).

Font Awesome has been removed entirely (that was the other CDN call).
Issue types are now drawn with vis-network's built-in native shapes
(diamond / dot / square / triangle / star) instead of icon glyphs, so
no icon font is required either.

Folder layout expected (keep these together):
    jira_graph_visualizer.py
    vendor/
        vis-network.min.js
        vis-timeline-graph2d.min.js
        vis-timeline-graph2d.min.css
        jspdf.umd.min.js

Usage:
    python jira_graph_visualizer.py "Issue.pdf" "Issue2.pdf"
    python jira_graph_visualizer.py --glob "C:\path\to\*.pdf"
    python jira_graph_visualizer.py                     # uses PDF_PATHS below

Outputs (next to the script, or --outdir):
    graph.html      interactive cyberpunk dashboard (fully offline)
    graph.json      nodes/edges (portable JSON)
    graph.graphml   GraphML (Gephi / yEd / Cytoscape compatible)
"""

import re
import os
import sys
import glob
import json
import argparse
from datetime import datetime

import pdfplumber
import networkx as nx

# ====================================================
# CONFIG - edit these defaults if you just hit "Run"
# ====================================================

PDF_PATHS = [
    r"C:\Users\MYa763\Documents\Work\poly\jir\Issue_3000.pdf",
]

OUTPUT_DIR = "."

# Folder that ships alongside this script containing the offline JS/CSS libs
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
VENDOR_DIR = os.path.join(SCRIPT_DIR, "vendor")

VENDOR_FILES = {
    "vis_network_js": "vis-network.min.js",
    "vis_timeline_js": "vis-timeline-graph2d.min.js",
    "vis_timeline_css": "vis-timeline-graph2d.min.css",
    "jspdf_js": "jspdf.umd.min.js",
}


def load_vendor_assets():
    """Read the local JS/CSS libraries so they can be embedded inline.
    Raises a clear error if the vendor folder / files are missing."""
    assets = {}
    missing = []
    for key, filename in VENDOR_FILES.items():
        path = os.path.join(VENDOR_DIR, filename)
        if not os.path.exists(path):
            missing.append(path)
            continue
        with open(path, "r", encoding="utf-8") as f:
            assets[key] = f.read()
    if missing:
        msg = (
            "Missing offline library file(s):\n  "
            + "\n  ".join(missing)
            + "\n\nMake sure the 'vendor' folder ships next to this script "
              "with vis-network.min.js, vis-timeline-graph2d.min.js, "
              "vis-timeline-graph2d.min.css, and jspdf.umd.min.js inside it."
        )
        raise FileNotFoundError(msg)
    return assets


# ====================================================
# ISSUE TYPE -> VISUAL STYLE (native vis-network shapes, no icon font needed)
# ====================================================

TYPE_STYLE = {
    "epic":    {"color": "#b967ff", "glow": "#b967ff", "shape": "dot", "label": "Epic"},
    "story":   {"color": "#39ff8f", "glow": "#39ff8f", "shape": "dot", "label": "Story"},
    "task":    {"color": "#00e5ff", "glow": "#00e5ff", "shape": "dot", "label": "Task"},
    "sub-task":{"color": "#00b8d9", "glow": "#00b8d9", "shape": "dot", "label": "Sub-task"},
    "bug":     {"color": "#ff3860", "glow": "#ff3860", "shape": "dot", "label": "Bug"},
    "default": {"color": "#9aa5b1", "glow": "#9aa5b1", "shape": "dot", "label": "Issue"},
}

RELATION_STYLE = {
    "blocks":      {"color": "#ff3860", "dashes": False, "label": "Blocks"},
    "blocked by":  {"color": "#ff3860", "dashes": True,  "label": "Blocked by"},
    "parent":      {"color": "#ffb400", "dashes": False, "label": "Parent"},
    "child of":    {"color": "#ffb400", "dashes": True,  "label": "Child of"},
    "sub-task of": {"color": "#ffb400", "dashes": True,  "label": "Sub-task of"},
    "related":     {"color": "#00e5ff", "dashes": True,  "label": "Related"},
    "duplicates":  {"color": "#b967ff", "dashes": False, "label": "Duplicates"},
    "duplicated by": {"color": "#b967ff", "dashes": True, "label": "Duplicated by"},
    "clones":      {"color": "#b967ff", "dashes": False, "label": "Clones"},
    "cloned by":   {"color": "#b967ff", "dashes": True, "label": "Cloned by"},
    "tests":       {"color": "#39ff8f", "dashes": False, "label": "Tests"},
    "tested by":   {"color": "#39ff8f", "dashes": True,  "label": "Tested by"},
    "default":     {"color": "#7a8699", "dashes": False, "label": "Relates to"},
}

RELATION_KEYWORDS = list(RELATION_STYLE.keys())
RELATION_KEYWORDS.remove("default")

FIELD_PATTERNS = {
    "Type":     re.compile(r"^(?:Issue\s*Type|Type)\s*:\s*(.*)$", re.I),
    "Summary":  re.compile(r"^Summary\s*:\s*(.*)$", re.I),
    "Priority": re.compile(r"^Priority\s*:\s*(.*)$", re.I),
    "Status":   re.compile(r"^Status\s*:\s*(.*)$", re.I),
    "Assignee": re.compile(r"^Assignee\s*:\s*(.*)$", re.I),
    "Reporter": re.compile(r"^Reporter\s*:\s*(.*)$", re.I),
    "Labels":   re.compile(r"^Labels?\s*:\s*(.*)$", re.I),
    "Sprint":   re.compile(r"^Sprint\s*:\s*(.*)$", re.I),
    "Created":  re.compile(r"^Created\s*:\s*(.*)$", re.I),
    "Due":      re.compile(r"^(?:Due\s*Date|Due)\s*:\s*(.*)$", re.I),
}

ISSUE_ID_RE = re.compile(r"[A-Z][A-Z0-9]+-\d+")
DATE_FORMATS = [
    "%d/%b/%y", "%d/%b/%Y", "%d-%b-%y", "%d-%b-%Y",
    "%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%b %d, %Y", "%d %b %Y",
]


def try_parse_date(value):
    value = (value or "").strip()
    if not value:
        return None
    value = re.split(r"\s+\d{1,2}:\d{2}", value)[0].strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def normalize_type(raw_type):
    if not raw_type:
        return "default"
    key = raw_type.strip().lower()
    if key in TYPE_STYLE:
        return key
    if "sub" in key and "task" in key:
        return "sub-task"
    for k in TYPE_STYLE:
        if k in key:
            return k
    return "default"


def normalize_relation(raw_relation):
    key = raw_relation.strip().lower().rstrip(":")
    return key if key in RELATION_STYLE else "default"


# ====================================================
# PARSE A SINGLE PDF INTO (nodes_dict, edges_list)
# ====================================================

def parse_pdf(path, issues, edges, source_files):
    with pdfplumber.open(path) as pdf:
        text = ""
        for page in pdf.pages:
            page_text = page.extract_text()
            if page_text:
                text += page_text + "\n"

    lines = text.splitlines()
    current_issue = None
    relation = None
    i = 0

    def ensure_issue(issue_id):
        if issue_id not in issues:
            issues[issue_id] = {
                "id": issue_id,
                "summary": "",
                "type": "default",
                "priority": "",
                "status": "",
                "assignee": "",
                "reporter": "",
                "labels": "",
                "sprint": "",
                "created": None,
                "due": None,
                "source": os.path.basename(path),
                "placeholder": True,
            }
        return issues[issue_id]

    while i < len(lines):
        line = lines[i].strip()

        if line.startswith("Issue:"):
            current_issue = line.replace("Issue:", "").strip()
            issue = ensure_issue(current_issue)
            issue["placeholder"] = False
            issue["source"] = os.path.basename(path)
            relation = None
            i += 1
            continue

        if current_issue is None:
            i += 1
            continue

        matched_field = False
        for field, pattern in FIELD_PATTERNS.items():
            m = pattern.match(line)
            if not m:
                continue
            matched_field = True
            value = m.group(m.lastindex).strip() if m.lastindex else ""
            if not value and i + 1 < len(lines):
                value = lines[i + 1].strip()
            issue = issues[current_issue]
            if field == "Type":
                issue["type"] = normalize_type(value)
            elif field == "Summary":
                issue["summary"] = value
            elif field == "Priority":
                issue["priority"] = value
            elif field == "Status":
                issue["status"] = value
            elif field == "Assignee":
                issue["assignee"] = value
            elif field == "Reporter":
                issue["reporter"] = value
            elif field == "Labels":
                issue["labels"] = value
            elif field == "Sprint":
                issue["sprint"] = value
            elif field == "Created":
                issue["created"] = try_parse_date(value)
            elif field == "Due":
                issue["due"] = try_parse_date(value)
            relation = None
            break

        if matched_field:
            i += 1
            continue

        lowered = line.lower().rstrip(":")
        if lowered in RELATION_KEYWORDS:
            relation = line.rstrip(":")
            i += 1
            continue

        if relation:
            ids = ISSUE_ID_RE.findall(line)
            if ids:
                rel_key = normalize_relation(relation)
                for target in ids:
                    ensure_issue(target)
                    edges.append((current_issue, target, rel_key))
            else:
                relation = None

        i += 1

    source_files.append(os.path.basename(path))


# ====================================================
# BUILD NETWORKX GRAPH
# ====================================================

def build_graph(pdf_paths):
    issues = {}
    edges = []
    source_files = []

    for path in pdf_paths:
        if not os.path.exists(path):
            print(f"  [!] Skipping missing file: {path}")
            continue
        print(f"  -> Parsing {path}")
        parse_pdf(path, issues, edges, source_files)

    G = nx.DiGraph()
    for issue_id, data in issues.items():
        G.add_node(issue_id, **data)
    for src, dst, rel in edges:
        G.add_edge(src, dst, relation=rel)

    return G, source_files


# ====================================================
# STATS
# ====================================================

def compute_stats(G):
    type_counts = {}
    status_counts = {}
    for _, data in G.nodes(data=True):
        t = TYPE_STYLE.get(data.get("type", "default"), TYPE_STYLE["default"])["label"]
        type_counts[t] = type_counts.get(t, 0) + 1
        s = data.get("status") or "Unknown"
        status_counts[s] = status_counts.get(s, 0) + 1

    relation_counts = {}
    for _, _, data in G.edges(data=True):
        r = RELATION_STYLE.get(data.get("relation", "default"), RELATION_STYLE["default"])["label"]
        relation_counts[r] = relation_counts.get(r, 0) + 1

    isolated = sum(1 for n in G.nodes() if G.degree(n) == 0)
    placeholders = sum(1 for _, d in G.nodes(data=True) if d.get("placeholder"))

    return {
        "total_nodes": G.number_of_nodes(),
        "total_edges": G.number_of_edges(),
        "isolated_nodes": isolated,
        "placeholder_nodes": placeholders,
        "type_counts": type_counts,
        "status_counts": status_counts,
        "relation_counts": relation_counts,
    }


# ====================================================
# CONVERT GRAPH -> VIS-NETWORK JSON
# ====================================================

def escape_html(value):
    if value is None:
        return ""
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def build_tooltip(data):
    rows = [
        ("Summary", data.get("summary")),
        ("Type", TYPE_STYLE.get(data.get("type", "default"), TYPE_STYLE["default"])["label"]),
        ("Priority", data.get("priority")),
        ("Status", data.get("status")),
        ("Assignee", data.get("assignee")),
        ("Reporter", data.get("reporter")),
        ("Labels", data.get("labels")),
        ("Sprint", data.get("sprint")),
        ("Created", data.get("created")),
        ("Due", data.get("due")),
    ]
    body = "".join(
        f'<div class="tt-row"><span class="tt-key">{k}</span>'
        f'<span class="tt-val">{escape_html(v) or "&mdash;"}</span></div>'
        for k, v in rows if v
    )
    return (
        f'<div class="tooltip-card">'
        f'<div class="tt-title">{escape_html(data.get("id"))}</div>'
        f'{body}</div>'
    )


def build_vis_payload(G):
    nodes = []
    for node_id, data in G.nodes(data=True):
        style = TYPE_STYLE.get(data.get("type", "default"), TYPE_STYLE["default"])
        degree = G.degree(node_id)
        size = 14 + min(degree, 10) * 2
        nodes.append({
            "id": node_id,
            "label": node_id,
            "title": build_tooltip(data),
            "shape": style["shape"],
            "color": {
                "background": style["color"],
                "border": style["color"],
                "highlight": {"background": style["color"], "border": "#ffffff"},
            },
            "size": size,
            "font": {"color": "#e8f6ff", "size": 13, "strokeWidth": 0, "vadjust": -18},
            "group": TYPE_STYLE_KEY(data.get("type", "default")),
            "issueType": style["label"],
            "status": data.get("status") or "Unknown",
            "placeholder": bool(data.get("placeholder")),
            "created": data.get("created"),
            "due": data.get("due"),
            "summary": data.get("summary") or "",
        })

    edges = []
    for src, dst, data in G.edges(data=True):
        rel_key = data.get("relation", "default")
        style = RELATION_STYLE.get(rel_key, RELATION_STYLE["default"])
        edges.append({
            "id": f"{src}__{dst}__{rel_key}",
            "from": src,
            "to": dst,
            "label": style["label"],
            "title": style["label"],
            "color": {"color": style["color"], "highlight": style["color"], "opacity": 0.85},
            "dashes": style["dashes"],
            "arrows": "to",
            "relation": style["label"],
            "font": {"size": 9, "color": "#9aa5b1", "strokeWidth": 0, "align": "middle"},
            "smooth": {"type": "dynamic"},
        })

    return nodes, edges


def TYPE_STYLE_KEY(t):
    return t if t in TYPE_STYLE else "default"


# ====================================================
# HTML GENERATION
# ====================================================

def build_legend_html():
    rows = []
    for key, style in TYPE_STYLE.items():
        if key == "default":
            continue
        rows.append(
            f'<div class="legend-row"><span class="legend-dot" '
            f'style="background:{style["color"]};box-shadow:0 0 8px {style["glow"]}"></span>'
            f'{style["label"]}</div>'
        )
    node_legend = "".join(rows)

    edge_rows = []
    for key, style in RELATION_STYLE.items():
        if key == "default":
            continue
        dash = "dashed" if style["dashes"] else "solid"
        edge_rows.append(
            f'<div class="legend-row"><span class="legend-line" '
            f'style="border-top:3px {dash} {style["color"]}"></span>{style["label"]}</div>'
        )
    edge_legend = "".join(edge_rows)
    return node_legend, edge_legend


def build_html(nodes, edges, stats, source_files, timeline_items, out_path, vendor_assets):
    node_legend, edge_legend = build_legend_html()
    stats_cards = "".join(
        f'<div class="stat-card"><div class="stat-value">{v}</div><div class="stat-label">{k.replace("_"," ").title()}</div></div>'
        for k, v in [
            ("Total Nodes", stats["total_nodes"]),
            ("Total Edges", stats["total_edges"]),
            ("Isolated Nodes", stats["isolated_nodes"]),
            ("Referenced Only", stats["placeholder_nodes"]),
        ]
    )
    type_bars = "".join(
        f'<div class="bar-row"><span class="bar-label">{k}</span>'
        f'<div class="bar-track"><div class="bar-fill" style="width:{min(100, v / max(stats["total_nodes"],1) * 100):.1f}%"></div></div>'
        f'<span class="bar-count">{v}</span></div>'
        for k, v in stats["type_counts"].items()
    )
    source_list = "".join(f"<li>{escape_html(s)}</li>" for s in source_files)

    html = HTML_TEMPLATE
    html = html.replace("__NODES_JSON__", json.dumps(nodes))
    html = html.replace("__EDGES_JSON__", json.dumps(edges))
    html = html.replace("__TIMELINE_JSON__", json.dumps(timeline_items))
    html = html.replace("__STATS_CARDS__", stats_cards)
    html = html.replace("__TYPE_BARS__", type_bars)
    html = html.replace("__NODE_LEGEND__", node_legend)
    html = html.replace("__EDGE_LEGEND__", edge_legend)
    html = html.replace("__SOURCE_LIST__", source_list)
    html = html.replace("__GENERATED_AT__", datetime.now().strftime("%Y-%m-%d %H:%M"))
    html = html.replace("__HAS_TIMELINE__", "true" if timeline_items else "false")

    # Inline the offline libraries directly into the page (no <script src="..."> ever)
    html = html.replace("__VIS_TIMELINE_CSS__", vendor_assets["vis_timeline_css"])
    html = html.replace("__VIS_NETWORK_JS__", vendor_assets["vis_network_js"])
    html = html.replace("__VIS_TIMELINE_JS__", vendor_assets["vis_timeline_js"])
    html = html.replace("__JSPDF_JS__", vendor_assets["jspdf_js"])

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Jira Dependency Graph</title>
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<style>
__VIS_TIMELINE_CSS__
</style>
<script>
__VIS_NETWORK_JS__
</script>
<script>
__VIS_TIMELINE_JS__
</script>
<script>
__JSPDF_JS__
</script>
<style>
  :root{
    --bg-0:#05070d; --bg-1:#0a0f1a; --bg-2:#0f1622; --panel:#0d1420cc;
    --accent:#00e5ff; --accent-2:#b967ff; --danger:#ff3860; --ok:#39ff8f;
    --text:#e8f6ff; --text-dim:#7f92a8; --border:#1c2b3d;
  }
  *{box-sizing:border-box;}
  html, body{ height:100%; }
  body{
    margin:0; background:radial-gradient(circle at 20% 10%, #0d1a2b 0%, var(--bg-0) 55%);
    color:var(--text); font-family:'Segoe UI', Consolas, monospace; overflow:hidden;
  }
  #app{
    display:grid; grid-template-columns: 300px 1fr 280px; grid-template-rows: 60px 1fr;
    height:100vh; min-height:400px;
  }
  #graph-container{ min-height:300px; min-width:300px; }

  header{
    grid-column:1/4; display:flex; align-items:center; justify-content:space-between;
    padding:0 20px; background:linear-gradient(90deg, #0a0f1a, #101c2c);
    border-bottom:1px solid var(--border); box-shadow:0 0 20px #00e5ff22;
  }
  header h1{ font-size:16px; letter-spacing:2px; margin:0; color:var(--accent); text-shadow:0 0 10px #00e5ff88; }
  header h1 span{ color:var(--text-dim); font-weight:normal; margin-left:10px; font-size:11px; }

  #search-wrap{ position:relative; }
  #search{
    background:#0b1420; border:1px solid var(--border); color:var(--text);
    padding:8px 12px 8px 32px; border-radius:6px; width:260px; font-size:13px; outline:none;
  }
  #search:focus{ border-color:var(--accent); box-shadow:0 0 10px #00e5ff55; }
  #search-wrap i{ position:absolute; left:10px; top:9px; color:var(--text-dim); font-size:13px; font-style:normal; }
  #search-results{
    position:absolute; top:36px; left:0; width:260px; max-height:220px; overflow:auto;
    background:#0b1420; border:1px solid var(--border); border-radius:6px; z-index:50; display:none;
  }
  #search-results div{ padding:6px 10px; font-size:12px; cursor:pointer; border-bottom:1px solid #1c2b3d55; }
  #search-results div:hover{ background:#132234; color:var(--accent); }

  .toolbar-btn{
    background:#0b1420; border:1px solid var(--border); color:var(--text-dim);
    padding:7px 11px; border-radius:6px; font-size:12px; cursor:pointer; margin-left:8px;
    transition:all .15s;
  }
  .toolbar-btn:hover{ color:var(--accent); border-color:var(--accent); box-shadow:0 0 8px #00e5ff44; }
  .toolbar-btn.active{ color:var(--bg-0); background:var(--accent); }

  aside{ background:var(--panel); border-right:1px solid var(--border); padding:16px; overflow-y:auto; }
  aside.right{ border-right:none; border-left:1px solid var(--border); }
  aside h2{ font-size:11px; letter-spacing:1.5px; color:var(--text-dim); text-transform:uppercase; margin:18px 0 10px; }
  aside h2:first-child{ margin-top:0; }

  .stat-grid{ display:grid; grid-template-columns:1fr 1fr; gap:8px; }
  .stat-card{ background:#0b1420; border:1px solid var(--border); border-radius:8px; padding:10px; text-align:center; }
  .stat-value{ font-size:20px; color:var(--accent); font-weight:bold; text-shadow:0 0 8px #00e5ff66; }
  .stat-label{ font-size:9px; color:var(--text-dim); text-transform:uppercase; margin-top:2px; letter-spacing:1px; }

  .bar-row{ display:flex; align-items:center; gap:6px; margin-bottom:6px; font-size:11px; }
  .bar-label{ width:70px; color:var(--text-dim); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .bar-track{ flex:1; background:#0b1420; border-radius:4px; height:8px; overflow:hidden; }
  .bar-fill{ height:100%; background:linear-gradient(90deg, var(--accent), var(--accent-2)); box-shadow:0 0 6px #00e5ff88; }
  .bar-count{ width:26px; text-align:right; color:var(--text-dim); }

  .legend-row{ display:flex; align-items:center; gap:8px; font-size:12px; margin-bottom:8px; color:var(--text); }
  .legend-dot{ width:12px; height:12px; border-radius:50%; display:inline-block; }
  .legend-line{ width:22px; height:0; display:inline-block; }

  #graph-container{ position:relative; background:radial-gradient(circle at 50% 50%, #0b1626 0%, #05070d 100%); }
  #network, #timeline{ width:100%; height:100%; }
  #timeline{ display:none; background:#0b1420; }

  #hint{
    position:absolute; bottom:12px; left:12px; font-size:11px; color:var(--text-dim);
    background:#0b1420cc; padding:6px 10px; border-radius:6px; border:1px solid var(--border);
  }
  #node-detail{
    position:absolute; top:12px; right:12px; width:260px; background:#0b1420ee;
    border:1px solid var(--accent); border-radius:8px; padding:12px; display:none;
    box-shadow:0 0 20px #00e5ff33; max-height:70%; overflow-y:auto;
  }
  #node-detail h3{ margin:0 0 8px; color:var(--accent); font-size:14px; }
  #node-detail .close{ position:absolute; top:8px; right:10px; cursor:pointer; color:var(--text-dim); }

  .tooltip-card{ font-family:'Segoe UI', sans-serif; font-size:12px; color:#e8f6ff; background:#0d1420;
    border:1px solid #00e5ff55; border-radius:6px; padding:8px 10px; max-width:260px; }
  .tt-title{ font-weight:bold; color:#00e5ff; margin-bottom:4px; font-size:13px; }
  .tt-row{ display:flex; justify-content:space-between; gap:10px; padding:1px 0; }
  .tt-key{ color:#7f92a8; }
  .tt-val{ text-align:right; }

  ::-webkit-scrollbar{ width:6px; } ::-webkit-scrollbar-thumb{ background:#1c2b3d; border-radius:3px; }
</style>
</head>
<body>
<script>
  // Suppress the harmless "ResizeObserver loop completed with undelivered
  // notifications" browser warning. This is a known benign quirk triggered
  // by vis-network's internal ResizeObserver and does not affect rendering.
  window.addEventListener('error', function (e) {
    if (e.message && e.message.includes('ResizeObserver loop')) {
      e.stopImmediatePropagation();
      e.preventDefault();
    }
  });
</script>
<div id="app">

  <header>
    <h1>&#9711; JIRA DEPENDENCY GRAPH <span>generated __GENERATED_AT__</span></h1>
    <div style="display:flex; align-items:center;">
      <div id="search-wrap">
        <i>&#128269;</i>
        <input id="search" placeholder="Search issue ID or text... ( / )" autocomplete="off">
        <div id="search-results"></div>
      </div>
      <button class="toolbar-btn" id="btn-fit" title="Fit graph (F)">&#8862; Fit</button>
      <button class="toolbar-btn" id="btn-timeline" title="Toggle timeline (T)">&#128197; Timeline</button>
      <button class="toolbar-btn" id="btn-png">&#128247; PNG</button>
      <button class="toolbar-btn" id="btn-pdf">&#128196; PDF</button>
      <button class="toolbar-btn" id="btn-json">&#60;/&#62; JSON</button>
    </div>
  </header>

  <aside>
    <h2>Dashboard</h2>
    <div class="stat-grid">__STATS_CARDS__</div>
    <h2>Issue Types</h2>
    __TYPE_BARS__
    <h2>Source Files</h2>
    <ul style="font-size:11px; color:var(--text-dim); padding-left:16px;">__SOURCE_LIST__</ul>
  </aside>

  <div id="graph-container">
    <div id="network"></div>
    <div id="timeline"></div>
    <div id="hint">Click node = highlight dependencies &nbsp;|&nbsp; Esc = clear &nbsp;|&nbsp; / = search &nbsp;|&nbsp; +/- = zoom &nbsp;|&nbsp; F = fit</div>
    <div id="node-detail"><span class="close" onclick="closeDetail()">&times;</span><div id="node-detail-body"></div></div>
  </div>

  <aside class="right">
    <h2>Issue Types</h2>
    __NODE_LEGEND__
    <h2>Relationships</h2>
    __EDGE_LEGEND__
  </aside>

</div>

<script>
const rawNodes = __NODES_JSON__;
const rawEdges = __EDGES_JSON__;
const timelineItems = __TIMELINE_JSON__;
const HAS_TIMELINE = __HAS_TIMELINE__;

const nodesDS = new vis.DataSet(rawNodes);
const edgesDS = new vis.DataSet(rawEdges);

const container = document.getElementById('network');
const data = { nodes: nodesDS, edges: edgesDS };
const options = {
  interaction: { hover: true, tooltipDelay: 80, navigationButtons: true, keyboard: true },
  physics: {
    solver: 'forceAtlas2Based',
    forceAtlas2Based: { gravitationalConstant: -80, springLength: 120, springConstant: 0.06, avoidOverlap: 0.6 },
    stabilization: { iterations: 250 },
    maxVelocity: 30,
  },
  edges: { smooth: { type: 'dynamic' }, arrows: { to: { enabled: true, scaleFactor: 0.6 } } },
  nodes: { borderWidth: 2, shadow: { enabled: true, color: 'rgba(0,229,255,0.25)', size: 12 } },
  layout: { improvedLayout: rawNodes.length < 3000 },
};
const network = new vis.Network(container, data, options);

// ---- guard against embedded/iframe viewers reporting an unstable or
// zero container size: force explicit re-sizes on window resize, and
// once shortly after load once the surrounding layout has settled.
function forceResize() {
  network.setSize('100%', '100%');
  network.redraw();
  network.fit();
}
window.addEventListener('resize', forceResize);
setTimeout(forceResize, 300);
setTimeout(forceResize, 1200);

// ---- click to highlight dependencies ----
let highlightActive = false;
network.on('click', function (params) {
  if (params.nodes.length > 0) {
    highlightNode(params.nodes[0]);
    showDetail(params.nodes[0]);
  } else if (!params.edges.length) {
    clearHighlight();
    closeDetail();
  }
});

function connectedSet(nodeId) {
  const connected = new Set([nodeId]);
  const connectedEdges = new Set();
  edgesDS.forEach(e => {
    if (e.from === nodeId || e.to === nodeId) {
      connected.add(e.from); connected.add(e.to);
      connectedEdges.add(e.id);
    }
  });
  return { connected, connectedEdges };
}

function highlightNode(nodeId) {
  const { connected, connectedEdges } = connectedSet(nodeId);
  const nodeUpdates = nodesDS.get().map(n => ({
    id: n.id,
    opacity: connected.has(n.id) ? 1 : 0.12,
  }));
  const edgeUpdates = edgesDS.get().map(e => ({
    id: e.id,
    color: connectedEdges.has(e.id)
      ? Object.assign({}, e.color, { opacity: 1 })
      : Object.assign({}, e.color, { opacity: 0.05 }),
  }));
  nodesDS.update(nodeUpdates);
  edgesDS.update(edgeUpdates);
  highlightActive = true;
}

function clearHighlight() {
  nodesDS.update(nodesDS.get().map(n => ({ id: n.id, opacity: 1 })));
  edgesDS.update(edgesDS.get().map(e => ({ id: e.id, color: Object.assign({}, e.color, { opacity: 0.85 }) })));
  highlightActive = false;
}

function showDetail(nodeId) {
  const n = nodesDS.get(nodeId);
  const box = document.getElementById('node-detail');
  const body = document.getElementById('node-detail-body');
  body.innerHTML = `<h3>${n.id}</h3>${n.title}`;
  box.style.display = 'block';
}
function closeDetail() { document.getElementById('node-detail').style.display = 'none'; }

// ---- search ----
const searchInput = document.getElementById('search');
const resultsBox = document.getElementById('search-results');
searchInput.addEventListener('input', () => {
  const q = searchInput.value.trim().toLowerCase();
  if (!q) { resultsBox.style.display = 'none'; return; }
  const matches = nodesDS.get().filter(n =>
    n.id.toLowerCase().includes(q) || (n.summary || '').toLowerCase().includes(q)
  ).slice(0, 30);
  if (!matches.length) { resultsBox.innerHTML = '<div>No matches</div>'; resultsBox.style.display = 'block'; return; }
  resultsBox.innerHTML = matches.map(m => `<div data-id="${m.id}"><b>${m.id}</b> — ${(m.summary||'').slice(0,40)}</div>`).join('');
  resultsBox.style.display = 'block';
});
resultsBox.addEventListener('click', (e) => {
  const row = e.target.closest('div[data-id]');
  if (!row) return;
  const id = row.getAttribute('data-id');
  focusNode(id);
  resultsBox.style.display = 'none';
  searchInput.value = id;
});
function focusNode(id) {
  network.focus(id, { scale: 1.4, animation: { duration: 500, easingFunction: 'easeInOutQuad' } });
  network.selectNodes([id]);
  highlightNode(id);
  showDetail(id);
}
searchInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') {
    const q = searchInput.value.trim();
    if (nodesDS.get(q)) focusNode(q);
  }
});

// ---- keyboard shortcuts ----
document.addEventListener('keydown', (e) => {
  if (e.key === '/' && document.activeElement !== searchInput) {
    e.preventDefault(); searchInput.focus();
  } else if (e.key === 'Escape') {
    clearHighlight(); closeDetail(); resultsBox.style.display = 'none'; searchInput.blur();
  } else if (e.key === 'f' || e.key === 'F') {
    network.fit({ animation: true });
  } else if (e.key === '+' || e.key === '=') {
    network.moveTo({ scale: network.getScale() * 1.2 });
  } else if (e.key === '-') {
    network.moveTo({ scale: network.getScale() * 0.8 });
  } else if (e.key === 't' || e.key === 'T') {
    toggleTimeline();
  }
});
document.getElementById('btn-fit').onclick = () => network.fit({ animation: true });

// ---- timeline ----
let timelineBuilt = false;
let timelineObj = null;
function toggleTimeline() {
  if (!HAS_TIMELINE) { alert('No dated issues (Created/Due) found for a timeline view.'); return; }
  const net = document.getElementById('network');
  const tl = document.getElementById('timeline');
  const showingTimeline = tl.style.display === 'block';
  tl.style.display = showingTimeline ? 'none' : 'block';
  net.style.display = showingTimeline ? 'block' : 'none';
  document.getElementById('btn-timeline').classList.toggle('active', !showingTimeline);
  if (!showingTimeline && !timelineBuilt) {
    const items = new vis.DataSet(timelineItems);
    timelineObj = new vis.Timeline(tl, items, {
      stack: true, orientation: 'top',
      tooltip: { followMouse: true },
    });
    timelineBuilt = true;
  }
}
document.getElementById('btn-timeline').onclick = toggleTimeline;

// ---- export PNG ----
document.getElementById('btn-png').onclick = () => {
  const canvas = network.canvas.frame.canvas;
  const link = document.createElement('a');
  link.download = 'jira_graph.png';
  link.href = canvas.toDataURL('image/png');
  link.click();
};

// ---- export PDF ----
document.getElementById('btn-pdf').onclick = () => {
  const canvas = network.canvas.frame.canvas;
  const { jsPDF } = window.jspdf;
  const pdf = new jsPDF({ orientation: 'landscape', unit: 'px', format: [canvas.width, canvas.height] });
  pdf.addImage(canvas.toDataURL('image/png'), 'PNG', 0, 0, canvas.width, canvas.height);
  pdf.save('jira_graph.pdf');
};

// ---- export JSON / GraphML-ready JSON ----
document.getElementById('btn-json').onclick = () => {
  const payload = { nodes: nodesDS.get(), edges: edgesDS.get() };
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
  const link = document.createElement('a');
  link.download = 'jira_graph_export.json';
  link.href = URL.createObjectURL(blob);
  link.click();
};

network.once('stabilizationIterationsDone', () => network.fit());
</script>
</body>
</html>
"""


# ====================================================
# TIMELINE ITEMS
# ====================================================

def build_timeline_items(G):
    items = []
    for node_id, data in G.nodes(data=True):
        start = data.get("created")
        end = data.get("due")
        if not start and not end:
            continue
        items.append({
            "id": node_id,
            "content": f'{node_id}: {(data.get("summary") or "")[:40]}',
            "start": start or end,
            "end": end if (end and start and end != start) else None,
            "title": build_tooltip(data),
        })
    return items


# ====================================================
# MAIN
# ====================================================

def main():
    parser = argparse.ArgumentParser(description="Jira PDF -> interactive dependency graph (offline)")
    parser.add_argument("pdfs", nargs="*", help="One or more PDF paths")
    parser.add_argument("--glob", dest="glob_pattern", help="Glob pattern for multiple PDFs, e.g. 'exports/*.pdf'")
    parser.add_argument("--outdir", default=OUTPUT_DIR, help="Output directory")
    args = parser.parse_args()

    if args.glob_pattern:
        pdf_paths = sorted(glob.glob(args.glob_pattern))
    elif args.pdfs:
        pdf_paths = args.pdfs
    else:
        pdf_paths = PDF_PATHS

    if not pdf_paths:
        print("No PDF paths provided. Edit PDF_PATHS at the top of this script, "
              "or pass paths / --glob on the command line.")
        sys.exit(1)

    print("========== LOADING OFFLINE LIBRARIES ==========")
    try:
        vendor_assets = load_vendor_assets()
        print(f"  -> Loaded vis-network, vis-timeline, jsPDF from {VENDOR_DIR}")
    except FileNotFoundError as e:
        print(f"ERROR: {e}")
        sys.exit(1)

    os.makedirs(args.outdir, exist_ok=True)

    print()
    print("========== PARSING PDFS ==========")
    G, source_files = build_graph(pdf_paths)
    print(f"Parsed {len(source_files)} file(s): {', '.join(source_files)}")

    print()
    print("Nodes")
    print("----------------")
    for node in G.nodes():
        print(node)

    print()
    print("Edges")
    print("----------------")
    for edge in G.edges(data=True):
        print(edge)

    stats = compute_stats(G)
    print()
    print("========== STATS ==========")
    print(json.dumps(stats, indent=2))

    nodes, edges = build_vis_payload(G)
    timeline_items = build_timeline_items(G)

    html_path = os.path.join(args.outdir, "graph.html")
    json_path = os.path.join(args.outdir, "graph.json")
    graphml_path = os.path.join(args.outdir, "graph.graphml")

    build_html(nodes, edges, stats, source_files, timeline_items, html_path, vendor_assets)

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump({"nodes": nodes, "edges": edges, "stats": stats}, f, indent=2)

    # GraphML needs plain/serializable attributes only
    G_export = nx.DiGraph()
    for n, d in G.nodes(data=True):
        clean = {k: ("" if v is None else v) for k, v in d.items()}
        G_export.add_node(n, **clean)
    for u, v, d in G.edges(data=True):
        G_export.add_edge(u, v, relation=d.get("relation", "default"))
    nx.write_graphml(G_export, graphml_path)

    print()
    print(f"graph.html generated     -> {html_path}  (fully offline, no CDN)")
    print(f"graph.json generated     -> {json_path}")
    print(f"graph.graphml generated  -> {graphml_path}")


if __name__ == "__main__":
    main()
