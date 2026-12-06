# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

The researcher who built AntiFlood, and the reviewers and examiners who watch it presented or open it to check the results. They run a rainfall event over Seoul, watch flooding change on the map, compare the Reference and Optimized computation methods, inspect a district or neighborhood, and ask follow-up questions in plain language. Sessions happen on a desktop or a projected screen, usually at 1440 to 1920 CSS pixels wide.

## Product Purpose

AntiFlood is a research simulation tool. It replays the observed August 2022 Seoul rainfall over a 30 m terrain grid, computes water depth with the same physical model in two ways (Reference computes every cell; Optimized skips flow computation where the result is zero), and shows how much computation time the Optimized method saves while producing the same depths. Success means a viewer understands the flood state and the computation saving within seconds, and can verify both.

## Positioning

The same physical model computed two ways, with the saving measured and the results checked against each other on real Seoul rainfall. It is not a flood warning service and its depths are simulated, not observed.

## Operating Context

A local Python server (`python -m antiflood.api`) serves the dashboard in `web/` and the stored runs in `outputs/`. Saved runs, saved AI analyses and the observed rainfall stream are reopened from disk. The AI analysis uses the Upstage Solar API when a key is configured.

## Capabilities and Constraints

- Run a simulation for Seoul or a preset area, compare methods, step through stored times, inspect regions (25 districts and their neighborhoods), export CSV, GeoTIFF, GeoJSON and PNG, ask questions answered from stored results, reopen run history.
- Depth and rainfall numbers come from the server; the frontend never recomputes regional statistics or invents values.
- Agreement between the two methods (RMSE, IoU) is not flood prediction accuracy. Drainage capacity is an estimate from facility data.
- Interface copy is English. Source data, API schemas and stored records keep their original language.

## Brand Commitments

- Name: ANTIFLOOD wordmark.
- Typeface: Helvetica Neue LT Std (Roman, Medium, Bold) with the Extended cut (53, 63, 73) for the wordmark and the key figure only. The licensed files stay in the untracked `web/fonts/local/`.
- Monochrome interface; color belongs to data (depth, rainfall, method series) and to real error or warning states.
- The AI input shows its rainbow gradient only while the AI is working.

## Evidence on Hand

Stored runs in `outputs/` (Seoul-wide comparison runs of 8 August 2022), saved AI analyses, experiment records in `docs/results/` and `docs/RESEARCH.md`. No figure may be typed into the interface; every number is read from a stored run.

## Product Principles

1. Show the state, not an explanation of it.
2. Remove before restyling; detail lives one click away, never on the default screen.
3. Every number is real, scoped (which time, which method) and never a stand-in for missing data.
4. One instrument: the same type, spacing and controls on every view.
