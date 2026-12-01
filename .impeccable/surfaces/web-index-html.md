---
version: 1
slug: "web-index-html"
primary_target: "web/index.html"
related_targets: ["web/style.css","web/app.js"]
---

# AntiFlood dashboard (web/index.html)

Scope: the single-page research dashboard. Mode: Operate.
Audience: the researcher and reviewers (PRODUCT.md). Task: run an event, read flood state over time, compare methods, inspect a region, ask a question, reopen a run.
Constraints: English UI; all figures from stored runs; AGENTS.md data rules; AI rainbow only while the AI works.

## Direction contract

THESIS: One precision instrument, not a dashboard. The map is the dial, the bottom rainfall timeline is the control, the right panel reads one task at a time. Refuses the category default of KPI cards, tab-crowded side rails and chart grids.
OWN-WORLD: White canvas, #171717 ink, neutral greys only for UI; colour only in depth ramp, rainfall bars and the two method series. Helvetica Neue LT Std Roman/Medium/Bold for all UI at 14/16/18-20px; Helvetica Neue Extended only for the wordmark, panel titles and one key figure. 1px hairlines, 4px radius, no cards, no shadows except map floating controls.
STORY: The viewer sees Seoul flooding at a time, the time and rainfall under it, and a single panel answering the current task; detail opens on request.
FIRST VIEWPORT: 64px header (ANTIFLOOD wordmark, text nav Simulation Compare Regions Analysis History, run context right). Map fills left; 400px right panel. Full-width 144px timeline below: transport controls and current time on the left, rainfall bars with a draggable cursor across the rest. Primary action Run simulation in the Simulation panel.
FORM: pinned by the user's brief; seed: none (pinned) "Swiss Design, Apple Design, Analog Instrument Design ... Application Shell: header, map with contextual instrument panel, playback controls with interactive rainfall timeline".
Signature interaction: scrubbing the rainfall timeline moves the map and every readout together.
FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
