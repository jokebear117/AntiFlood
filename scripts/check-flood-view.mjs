/** Check the actual UI grouping and notice functions against the Extreme summaries. No browser or API. */
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {join} from "node:path";
import {fileURLToPath} from "node:url";

import {areaParts, domainChange, groupDongs} from "../web/flood-change.js";
import {notifications} from "../web/notifications.js";
import {changeColors, rainColors, displayPalette} from "../web/map-palette.js";

// Exercise the colors in already saved frames, including alpha rounding
// after decoding a PNG into a browser canvas.
for (const [source, targets] of [
  [[[207, 75, 12], [30, 111, 153]], changeColors],
  [[[183, 224, 140], [52, 153, 84], [233, 199, 53], [238, 138, 37], [196, 55, 44]], rainColors],
]) {
  const bins = source.map((rgb, i) => [i, rgb]);
  const palette = displayPalette(bins, targets);
  const pixels = new Uint8ClampedArray([0, 0, 0, 0, ...source.flatMap(([r, g, b]) =>
    [r, g, b, 238, r + 1, g, b - 1, 242])]);
  palette.apply(pixels);
  assert.deepEqual([...pixels], [0, 0, 0, 0, ...palette.legend.flatMap(([, rgb]) => [...rgb, 255, ...rgb, 255])]);
  assert.equal(new Set(palette.legend.map(([, rgb]) => rgb.join(","))).size, bins.length);
}

const root = fileURLToPath(new URL("../", import.meta.url));
const run = process.argv[2] || join(root, "outputs/runs/final_extreme");
const lines = file => readFileSync(file, "utf8").trim().split(/\r?\n/).map(s => JSON.parse(s));
const definitions = JSON.parse(readFileSync(join(run, "analysis-regions.json"), "utf8"));
const totals = {frames: 0, hits: 0, missed: 0, nonpositive: 0, nonpositiveShown: 0};
const before = {time: "2022-08-08T21:00:00+09:00", interval: 280, flooded_area_m2: 79647712.5};
const after = {time: "2022-08-08T21:10:00+09:00", interval: 281, flooded_area_m2: 79142787.5};
assert.equal(domainChange(after, before), -504925);
assert.equal(domainChange(after, null), null);
assert.equal(domainChange(after, {...before, interval: 279}), null);
assert.equal(domainChange(after, {...before, time: "2022-08-08T20:50:00+09:00"}), null);
assert.deepEqual(areaParts(192237.5), ["192,238", "m²"]);
assert.deepEqual(areaParts(-174193.75), ["174,194", "m²"]);
assert.deepEqual(areaParts(1662681.25), ["1.663", "km²"]);
assert.deepEqual(areaParts(-6.25, true), ["6", "m²"]);
assert.deepEqual(areaParts(0), ["0", "m²"]);
const oldAlert = {time: before.time, region: {code: "1150062000", name: "공항동"},
  type: "new_flooding", values: {change_m2: 25, flooded_m2: 20000}};
assert.equal(notifications({events: [oldAlert]}, before.time).length, 1);
assert.deepEqual(notifications({events: [oldAlert]}, after.time), []);
for (const row of lines(join(run, "analysis.ndjson"))) {
  if (row.spinup) continue;
  const {groups, threshold} = groupDongs({...row, region_list: definitions.regions, definitions});
  const all = groups.flat();
  assert.equal(new Set(all.map(r => r.code)).size, 426);
  assert.equal(all.reduce((v, r) => v + r.fresh, 0), row.city.new_m2);
  assert.equal(all.reduce((v, r) => v + r.receded, 0), row.city.receded_m2);
  assert.equal(all.reduce((v, r) => v + r.flooded, 0), row.city.flooded_m2);
  assert(all.every(r => Number.isFinite(r.mean) && r.mean >= 0));
  assert(all.every(r => r.net === r.fresh - r.receded));
  assert(groups[0].every(r => r.fresh >= threshold && r.net < threshold));
  assert(groups[1].every(r => r.net >= threshold));
  assert(groups[2].every(r => r.fresh < threshold));
  totals.frames++;
  totals.hits += groups[0].length + groups[1].length;
  totals.missed += groups[0].length;
  totals.nonpositive += groups[0].filter(r => r.net <= 0).length;
  if (groups[0][0]?.net <= 0) totals.nonpositiveShown++;
  if (row.time === "2022-08-08T13:10:00+09:00") {
    const example = groups[0][0];
    assert.equal(example.code, "1150062000");
    assert.deepEqual([example.fresh, example.receded, example.net], [90000, 145775, -55775]);
  }
  if (row.time === "2022-08-08T18:00:00+09:00") {
    assert.deepEqual(groups.map(group => group.length), [11, 110, 305]);
    const example = groups[0].find(d => d.code === "1150062000");
    assert.deepEqual([example.fresh, example.receded, example.net], [192237.5, 174193.75, 18043.75]);
  }
  if (row.time === after.time) assert.equal(row.city.new_m2 - row.city.receded_m2, 450450);
  if (row.time === "2022-08-08T21:30:00+09:00") {
    const samsung = groups[0].find(d => d.code === "1168058000");
    assert.deepEqual([samsung.fresh, samsung.receded, samsung.net], [21018.75, 20618.75, 400]);
  }
  if (row.time === "2022-08-08T22:10:00+09:00") {
    const daechi = groups[1].find(d => d.code === "1168061000");
    assert.deepEqual([daechi.fresh, daechi.receded, daechi.net], [109531.25, 600, 108931.25]);
  }
}
assert.deepEqual(totals, {frames: 150, hits: 1656, missed: 116, nonpositive: 17, nonpositiveShown: 11});
console.log(totals);

for (const name of ["solar-live", "solar-review", "solar-review-online", "solar-linked-live"]) {
  let selected = 0;
  for (const notices of lines(join(root, "docs/results/sfincs-v2", name + ".ndjson"))) {
    if (notices.kind !== "notices") continue;
    const cards = notifications({notices}, notices.time);
    const solar = cards.filter(c => c.title.startsWith("Solar 선택"));
    assert.equal(solar.length, Number(!!notices.selection && notices.source === "solar"));
    if (solar.length) {
      assert.equal(cards[0].key, notices.selection.row.key);
      assert.match(solar[0].caption, /^Solar 선택 · .+/);
      if (notices.selection.basis?.kind === "new") {
        assert.equal(solar[0].caption, "Solar 선택 · 10분간 새로 잠긴 면적");
      }
      if (solar[0].minutes > 10) {
        assert.match(solar[0].caption, /10분/);
        assert.match(solar[0].caption, new RegExp(solar[0].minutes + "분"));
      }
      if (notices.selection.basis?.kind === "local") {
        assert.match(solar[0].body, /1\.319\skm².*줄었습니다.*\n.*49,850\sm².*늘었습니다/);
        assert(!cards.some(card => card.key === "city"));
      }
      const since = Date.parse(notices.selection.since);
      const stamp = new Date(since).toLocaleTimeString("en-GB", {hour: "2-digit", minute: "2-digit", timeZone: "Asia/Seoul"});
      assert.equal(solar[0].since, since < Date.parse(notices.time) ? stamp : undefined);
    }
    assert(!/undefined|NaN/.test(JSON.stringify(cards)));
    selected += solar.length;
    const earlier = new Date(Date.parse(notices.time) - 600000).toISOString();
    assert.deepEqual(notifications({notices}, earlier), []);
  }
  assert(selected > 0);
  console.log(name, "intervals with a Solar selection", selected);
}

for (const entry of lines(join(root, "docs/results/sfincs-v2/solar-linked.ndjson"))) {
  const {time, decision} = entry;
  const selection = {...decision, intent: decision.status, since: time, key: decision.row.key};
  const [card] = notifications({notices: {time, source: "solar", selection}}, time);
  assert.equal(card.key, decision.row.key);
  assert(card.solar && card.caption && !/undefined|NaN/.test(card.body));
  const value = new Intl.NumberFormat("ko-KR", {maximumFractionDigits: 2});
  const magnitude = Math.abs(decision.basis.change_m2);
  const label = magnitude >= 1e6
    ? (magnitude / 1e6).toLocaleString("ko-KR", {maximumFractionDigits: 3}) + "\u00a0km²"
    : value.format(Math.round(magnitude)) + "\u00a0m²";
  assert(card.body.includes(label));
  if (decision.basis.kind === "easing") assert(card.body.includes(value.format(decision.basis.previous_mm) + "mm"));
}
