# Design decisions — Lineage Copilot web UI

Read this before changing the UI. It records what was decided, so later edits don't drift.

## Brief
- User: analytics engineer about to merge a dbt change. Main job per screen:
  - **Impact**: "what breaks, and who do I tell?" for one column/table (or "where does it come from").
  - **PR check**: paste a diff → risk + per-column breakage + PR comment.
  - **Ask**: question in plain English → answer that cites graph paths.
- Judges run it locally (`lineage-copilot ui`, 127.0.0.1:8501). No build step, no login.

## Chosen
- **Stack**: FastAPI JSON API (`src/lineage_copilot/web_app.py`) + static page (`src/lineage_copilot/web/`), plain CSS + ES modules. Replaced Streamlit (couldn't reach this layout).
- **Layout**: wireframe option **A** — sidebar 240px, 56px header with search + direction toggle, result head, 4 stat cards, graph card with detail strip below it (selected node's hops + Cypher), "Who to notify" card.
- **Face**: Clean (white sidebar, flat cards with 1px hairline, no card shadow, Inter, radius 12).
- **Accent**: Chàm / indigo `#4f46e5` — the only brand colour, set once as `--primary` in `web/tokens.css`.
- **Colour mode**: basic colour on (user asked "có màu cơ bản"): one hue per node kind — column = indigo, table `#7c3aed`, dashboard `#c2410c`, owner `#0f766e`, raw source gray. Stat tiles tinted with the same hues; "Dashboards break" number red when > 0; risk badges red/amber/green.
- **Graph**: hand-drawn SVG, lanes by hop (changed → 1 hop → 2 hops → dashboards → owners; root cause reversed, sources left). Node = rounded box + 3px colour bar, lines: name / table / transform. Skip-lane edges route through free gaps (never across a node). Canvas-style **pan (drag) + zoom (⌘/Ctrl + wheel, pinch, +/−/Fit)**; view kept when selecting a node; first draw fits the card.
- No dark mode. Inputs without left icons.

## Rules kept
- Every untrusted string (ids, SQL, agent answer, diff, errors) is escaped (`esc`) or set via `textContent`; markdown is a small escape-first subset.
- Each screen has loading (skeleton), empty and error states.
- JS modules stay under 200 lines.

## Not done (on purpose)
- No hosted deploy (not required by the contest rules).
- No node dragging (only canvas pan) — layout is computed, positions carry meaning (hop lanes).
