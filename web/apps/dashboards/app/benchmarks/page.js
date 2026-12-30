// web/apps/dashboards/app/benchmarks/page.js
// ---------------------------------------------------------------------------
// Benchmarks · Panel: one composite index at a time - its level series over
// a window, in level or base 100, next to the house fund it is assigned to
// (SPP_BENCH_F2 -> PROFUTURO Fund 2), or as the fund's cumulative alpha
// over the index in basis points, wide on the left; a narrow column
// with the returns over the standard windows, the realized risk over the
// chart's window (volatility, tracking error, information ratio) and the
// composition in force; under both, the constituents behind the index -
// each one's line next to it over the same window, and the dates each
// series went without a quote, which the index alone does not show; then
// the return windows of the SPP
// tablero for the index, its fund and the fund's excess, with the tracking
// error, information ratio and beta of each window; and last, the rolling
// tracking error and the rolling beta of every AFP's fund of that type
// against the index, each over a window of daily returns the operator
// types or with exponential weights (EWMA, lambda 0.94), and the rolling alpha of the house fund against the index and
// any of the other AFPs - one line and one distribution per reference
// picked, laid over each other - with where the last figure stands.
//
// Everything comes from /api/benchmarks (levels, versions, constituents,
// windows, risk, rolling-te, rolling-beta, rolling-alpha)
// and, for the overlay, /api/spp/series. Nothing here is written.
// ---------------------------------------------------------------------------
'use client';

import { useEffect, useMemo, useState } from 'react';
import dynamic from 'next/dynamic';
import { apiGet } from '../../lib/api';
import {
  WINDOWS, alphaOf, benchmarkInk, colorOf, shortAfp, shortBenchmark, periodWindow, fDate, fTime, fmtReturn, grayLine, nInt, sign,
  shownValue,
} from '../../lib/spp';
import DataDownload from '../../components/DataDownload';
import SppSeg from '../../components/SppSeg';
import { useDashboard } from '../../components/DashboardProvider';
import { useModule } from '../../components/ModuleContext';
import { chartTheme } from '../../lib/theme';
import { endLabels, labelValue } from '../../lib/endLabels';
import { sharedBins } from '../../lib/histogram';

const PlotlyChart = dynamic(() => import('../../components/PlotlyChart'), { ssr: false });

const METHODS = {
  buy_and_hold: 'Manual rebalancing', fixed_weights: 'Fixed weights (periodic rebalancing)', heuristic: 'Heuristic',
};
// Daily returns in each window of the rolling charts.
const ROLLING_DEFAULT = 60;
const ROLLING_MIN = 5;
const ROLLING_MAX = 2520;
// The weights of those returns in the rolling tracking error and beta: the
// same for all, or exponential (RiskMetrics), which uses no window.
const WEIGHTS = [['Equal weights', 'equal'], ['EWMA 0.94', 'ewma']];
const EWMA_TEXT = 'Each day weighs 0.94 times the next one (a half-life of 11.2 days), so the last weeks '
  + 'count the most and there is no window to choose. A line starts once it has 60 daily returns.';
// The Performance panel prints the index's own row of the windows table,
// by the table's keys. It used to work the returns out here, from the
// index's level series and the calendar start of each window (31/10 for
// the fiscal year), while the table reads the level at the unit value's
// last close before the period (30/10): with a level stored in between the
// two gave different figures for one window. One calculation, the API's.
const RETURN_WINDOWS = [['MTD', 'mtd'], ['YTD', 'ytd'], ['FY', 'fy'], ['1Y', 'm12'], ['3Y', 'a3'], ['5Y', 'a5']];
// One color per constituent, in the order of the table; the index keeps
// its black. Past the last one they come round again.
const PART_COLORS = ['#5B8CFF', '#2DD4A0', '#F5A623', '#F06580', '#A78BFA', '#22B8CF', '#C9A84C',
  '#FF8A5B', '#7BC86C', '#D46BD4', '#8892A4'];
const partColor = (i) => PART_COLORS[i % PART_COLORS.length];
// A constituent with the conversion applied to it: two baskets may hold
// the same series converted differently, and those are two lines.
const partName = (c) => c.label + (c.fx_procode ? ` × ${c.fx_procode}` : '')
  + (c.fx_divisor_procode ? ` ÷ ${c.fx_divisor_procode}` : '');
const clip = (text, n) => (text.length > n ? `${text.slice(0, n - 1)}…` : text);
const daysBetween = (a, b) => Math.round((Date.parse(b) - Date.parse(a)) / 86400000);
// A line cut where the series went more than `limit` days without a
// quote: a point without a value before the quote that ends the stretch.
const cutAtGaps = (trace, limit) => {
  const x = []; const y = [];
  trace.x.forEach((day, i) => {
    if (i && daysBetween(trace.x[i - 1], day) > limit) { x.push(day); y.push(null); }
    x.push(day); y.push(trace.y[i]);
  });
  return { ...trace, x, y };
};

// The fund type a benchmark is paired with: the assignment made in
// Registry, or, for an index declared before assignments existed, its
// procode suffix.
const fundOf = (procode) => {
  const m = /_F(\d)$/.exec(procode || '');
  return m ? Number(m[1]) : null;
};

// A window typed in a chart's corner: the text as typed, whether it is a
// whole number in range, and the window it settles on a moment later (so
// each keystroke does not ask the API).
function useWindowInput() {
  const [text, setText] = useState(String(ROLLING_DEFAULT));
  const [value, setValue] = useState(ROLLING_DEFAULT);
  const valid = /^\d+$/.test(text.trim()) && Number(text) >= ROLLING_MIN && Number(text) <= ROLLING_MAX;
  useEffect(() => {
    if (!valid) return undefined;
    const timer = setTimeout(() => setValue(Number(text)), 500);
    return () => clearTimeout(timer);
  }, [text, valid]);
  return { text, setText, value, valid };
}

export default function BenchmarksPanelPage() {
  const [list, setList] = useState(null);
  const [cfg, setCfg] = useState(null);
  const [selected, setSelected] = useState('');
  // Fund type and period come from the floating pill: the fund narrows
  // the indices to those assigned to it ('all' shows every one), the
  // period is the chart's window.
  const pill = useModule();
  const dash = useDashboard();
  const pillFund = pill?.fund ?? 'all';
  const period = dash?.period || 'YTD';
  const [scale, setScale] = useState('base');
  const [compare, setCompare] = useState(true);
  const [levels, setLevels] = useState(null);       // the whole series, once per benchmark
  const [house, setHouse] = useState(null);         // the house fund over the window
  const [versions, setVersions] = useState([]);
  const [win, setWin] = useState(null);             // return windows, per benchmark
  const [risk, setRisk] = useState(null);           // realized risk over the chart window
  const [parts, setParts] = useState(null);         // the constituents over the chart window
  const [error, setError] = useState(null);
  // The control date governs the WHOLE panel, as in the SPP one: charts,
  // returns, risk and windows are read as of it. '' follows the index's
  // last computed date.
  const [controlDate, setControlDate] = useState('');
  // Rolling tracking error: what is typed, and the window it settles on a
  // moment later (so each keystroke does not ask the API).
  const [rollText, setRollText] = useState(String(ROLLING_DEFAULT));
  const [rollWindow, setRollWindow] = useState(ROLLING_DEFAULT);
  const [rolling, setRolling] = useState(null);
  const [rollMethod, setRollMethod] = useState('equal');
  const rollEwma = rollMethod === 'ewma';
  const rollValid = /^\d+$/.test(rollText.trim())
    && Number(rollText) >= ROLLING_MIN && Number(rollText) <= ROLLING_MAX;
  useEffect(() => {
    if (!rollValid) return undefined;
    const timer = setTimeout(() => setRollWindow(Number(rollText)), 500);
    return () => clearTimeout(timer);
  }, [rollText, rollValid]);

  // Rolling beta of every AFP: its own window.
  const betaWin = useWindowInput();
  const [betaMethod, setBetaMethod] = useState('equal');
  const betaEwma = betaMethod === 'ewma';
  const [betas, setBetas] = useState(null);

  // Rolling alpha of the house fund: its own window, and the references it
  // is measured against ('benchmark', AFP names), one line each. `alphas`
  // holds one answer per reference; the options outlive a reload so the
  // buttons do not blink while the lines are read again.
  const alphaWin = useWindowInput();
  const [against, setAgainst] = useState(['benchmark']);
  const [alphas, setAlphas] = useState(null);
  const [alphaOptions, setAlphaOptions] = useState([]);

  useEffect(() => {
    apiGet('/api/benchmarks').then((j) => {
      const items = j.benchmarks || [];
      setList(items);
      setSelected((s) => s || items.find((b) => b.points)?.procode || items[0]?.procode || '');
    }).catch((e) => setError(e.message));
    apiGet('/api/spp/config').then(setCfg).catch(() => {});
  }, []);

  const visible = useMemo(
    () => (list || []).filter((b) => pillFund === 'all' || b.fund === pillFund), [list, pillFund]);
  // Keep the selection inside the fund in view.
  useEffect(() => {
    if (list && !visible.some((b) => b.procode === selected)) {
      setSelected(visible.find((b) => b.points)?.procode || visible[0]?.procode || '');
    }
  }, [list, visible, selected]);

  const current = (list || []).find((b) => b.procode === selected) || null;
  const fund = current?.fund ?? fundOf(selected);
  const houseName = cfg?.house;
  // Alpha is the house fund against the index: an index assigned to no
  // fund has none, and the chart goes back to Base 100.
  // Its constituents have later prices than the index was computed with.
  const behind = !!current?.to && !!current.prices_to && current.prices_to > current.to;
  const canAlpha = fund != null && !!houseName;
  const view = scale === 'alpha' && !canAlpha ? 'base' : scale;
  const needsHouse = compare || view === 'alpha';

  // The benchmark's whole series: the window is cut client-side so the
  // returns table can look back further than the chart.
  useEffect(() => {
    if (!selected) return undefined;
    let live = true;
    setLevels(null); setHouse(null); setError(null); setControlDate('');
    const p = encodeURIComponent(selected);
    apiGet(`/api/benchmarks/${p}/levels`)
      .then((j) => { if (live) setLevels(j.points || []); })
      .catch((e) => { if (live) setError(e.message); });
    apiGet(`/api/benchmarks/${p}/versions`)
      .then((j) => { if (live) setVersions(j.versions || []); })
      .catch(() => { if (live) setVersions([]); });
    return () => { live = false; };
  }, [selected]);

  // The window, from the pill's period counted back from the series' own
  // last date (Custom brings its own two dates).
  const firstDate = levels?.length ? levels[0][0] : null;
  const lastDate = levels?.length ? levels[levels.length - 1][0] : null;
  // The date everything is read at: the control date, on the index's last
  // level at or before it; the index's last date when none was picked.
  const ownAsOf = useMemo(() => {
    if (!controlDate || !levels?.length) return lastDate;
    const at = [...levels].reverse().find((p) => p[0] <= controlDate);
    return at ? at[0] : lastDate;
  }, [controlDate, levels, lastDate]);
  // An index assigned to a fund is read with it. The windows table stops at
  // the fund's last unit value on or before the control date, and the index
  // quotes on days the fund does not (a holiday here, the day the SBS has
  // not published yet): the chart and the Performance figures would then
  // run one day further than the table under the same control date, and
  // the FY of one would not be the FY of the other. Everything is read at
  // the table's date instead, and a notice says so (readEarlier).
  const tableControl = win?.procode === selected ? win?.control : null;
  const asOf = useMemo(() => {
    if (!tableControl || !ownAsOf || tableControl >= ownAsOf) return ownAsOf;
    const at = [...(levels || [])].reverse().find((p) => p[0] <= tableControl);
    return at ? at[0] : ownAsOf;
  }, [tableControl, ownAsOf, levels]);
  const readEarlier = !!asOf && !!ownAsOf && asOf < ownAsOf;
  // The index's row of the windows table: what the Performance panel prints.
  const indexRow = win?.procode === selected
    ? (win.rows || []).find((r) => r.kind === 'benchmark') || null : null;
  const upTo = useMemo(() => (levels || []).filter((p) => !asOf || p[0] <= asOf), [levels, asOf]);
  const range = useMemo(() => periodWindow(period, asOf,
    { customFrom: dash?.customFrom, customTo: dash?.customTo }),
  [period, asOf, dash?.customFrom, dash?.customTo]);
  const from = range.from;
  // A custom period cannot run past the control date.
  const to = range.to && asOf && range.to > asOf ? asOf : (range.to || asOf);

  // Return windows at the control date.
  useEffect(() => {
    if (!selected) return undefined;
    let live = true;
    setWin(null);
    const q = controlDate ? `?${new URLSearchParams({ date: controlDate })}` : '';
    apiGet(`/api/benchmarks/${encodeURIComponent(selected)}/windows${q}`)
      .then((j) => { if (live) setWin(j); })
      .catch(() => { if (live) setWin({ rows: [], columns: [] }); });
    return () => { live = false; };
  }, [selected, controlDate]);
  const windowed = useMemo(
    () => (levels || []).filter((p) => (!from || p[0] >= from) && (!to || p[0] <= to)), [levels, from, to]);

  // The house fund of the same type, over the same window, for the overlay.
  useEffect(() => {
    if (!needsHouse || fund == null || !houseName || !from || !to) { setHouse(null); return undefined; }
    let live = true;
    const q = new URLSearchParams({ fund: String(fund), afps: houseName, metric: 'valor_cuota', from, to });
    apiGet(`/api/spp/series?${q}`)
      .then((d) => { if (live) setHouse(d.series?.[0]?.points || []); })
      .catch(() => { if (live) setHouse([]); });
    return () => { live = false; };
  }, [needsHouse, fund, houseName, from, to]);

  // Risk follows the chart: same benchmark, same window.
  useEffect(() => {
    if (!selected || !from || !to) { setRisk(null); return undefined; }
    let live = true;
    setRisk(null);
    const q = new URLSearchParams({ from, to });
    apiGet(`/api/benchmarks/${encodeURIComponent(selected)}/risk?${q}`)
      .then((j) => { if (live) setRisk(j); })
      .catch(() => { if (live) setRisk({}); });
    return () => { live = false; };
  }, [selected, from, to]);

  // The constituents follow the chart too: same benchmark, same window.
  useEffect(() => {
    if (!selected || !from || !to) { setParts(null); return undefined; }
    let live = true;
    setParts(null);
    const q = new URLSearchParams({ from, to });
    apiGet(`/api/benchmarks/${encodeURIComponent(selected)}/constituents?${q}`)
      .then((j) => { if (live) setParts(j); })
      .catch(() => { if (live) setParts({ index: [], constituents: [], conversions: [] }); });
    return () => { live = false; };
  }, [selected, from, to]);

  // Rolling tracking error of every AFP: same benchmark, same dates, the
  // window typed in the chart's corner.
  useEffect(() => {
    if (!selected || !from || !to) { setRolling(null); return undefined; }
    let live = true;
    setRolling(null);
    const q = new URLSearchParams({ method: rollMethod, window: String(rollWindow), from, to });
    apiGet(`/api/benchmarks/${encodeURIComponent(selected)}/rolling-te?${q}`)
      .then((j) => { if (live) setRolling(j); })
      .catch(() => { if (live) setRolling({ series: [] }); });
    return () => { live = false; };
  }, [selected, from, to, rollWindow, rollMethod]);

  const rollTraces = useMemo(() => (rolling?.series || []).filter((s) => s.points.length).map((s) => ({
    x: s.points.map((p) => p[0]), y: s.points.map((p) => p[1] * 100),
    type: 'scatter', mode: 'lines', name: s.afp, short: shortAfp(s.afp),
    line: { color: colorOf(cfg, s.afp, true) || grayLine(0.8), width: s.house ? 2.6 : 1.6 },
    hovertemplate: `<b>${s.afp}</b>  %{y:,.2f}%<extra></extra>`,
  })), [rolling, cfg]);

  // Rolling beta of every AFP: same benchmark, same dates, its own window.
  useEffect(() => {
    if (!selected || !from || !to) { setBetas(null); return undefined; }
    let live = true;
    setBetas(null);
    const q = new URLSearchParams({ method: betaMethod, window: String(betaWin.value), from, to });
    apiGet(`/api/benchmarks/${encodeURIComponent(selected)}/rolling-beta?${q}`)
      .then((j) => { if (live) setBetas(j); })
      .catch(() => { if (live) setBetas({ series: [] }); });
    return () => { live = false; };
  }, [selected, from, to, betaWin.value, betaMethod]);

  const betaTraces = useMemo(() => (betas?.series || []).filter((s) => s.points.length).map((s) => ({
    x: s.points.map((p) => p[0]), y: s.points.map((p) => p[1]),
    type: 'scatter', mode: 'lines', name: s.afp, short: shortAfp(s.afp),
    line: { color: colorOf(cfg, s.afp, true) || grayLine(0.8), width: s.house ? 2.6 : 1.6 },
    hovertemplate: `<b>${s.afp}</b>  %{y:,.2f}<extra></extra>`,
  })), [betas, cfg]);

  // Another benchmark may sit on another fund type: back to the index.
  useEffect(() => {
    setAgainst((list) => (list.length === 1 && list[0] === 'benchmark' ? list : ['benchmark']));
    setAlphaOptions([]);
  }, [selected]);
  // One read per reference picked; a reference that fails is left out.
  useEffect(() => {
    if (!selected || !from || !to) { setAlphas(null); return undefined; }
    let live = true;
    setAlphas(null);
    Promise.all(against.map((key) => {
      const q = new URLSearchParams({ window: String(alphaWin.value), against: key, from, to });
      return apiGet(`/api/benchmarks/${encodeURIComponent(selected)}/rolling-alpha?${q}`)
        .catch(() => ({ against: key, points: [], options: [], stats: {} }));
    })).then((all) => {
      if (!live) return;
      setAlphas(all);
      const options = all.find((a) => a.options?.length)?.options;
      if (options) setAlphaOptions(options);
    });
    return () => { live = false; };
  }, [selected, from, to, alphaWin.value, against]);
  // A press adds a reference or takes it away; one always stays. The list
  // keeps the order of the buttons, so a line keeps its place and color.
  const toggleAgainst = (key) => setAgainst((list) => {
    const next = list.includes(key) ? list.filter((k) => k !== key) : [...list, key];
    if (!next.length) return list;
    const order = alphaOptions.map((o) => o.key);
    return [...next].sort((a, b) => order.indexOf(a) - order.indexOf(b));
  });

  const ct = chartTheme();
  const traces = useMemo(() => {
    if (!windowed.length) return [];
    if (view === 'alpha') {
      // The SPP Panel's alpha: the fund's base-100 curve minus the index's,
      // in basis points. Only the dates both quote, so the two are rebased
      // on the same day and the line leaves from zero.
      const quoted = new Set(windowed.map((p) => p[0]));
      const own = (house || []).filter((p) => quoted.has(p[0]));
      const both = new Set(own.map((p) => p[0]));
      const name = current?.display_name || selected;
      const bps = (v) => `${v >= 0 ? '+' : ''}${v.toFixed(1)} bps`;
      return alphaOf([{ afp: houseName, points: own },
        { afp: name, points: windowed.filter((p) => both.has(p[0])) }], houseName).map((c) => ({
        x: c.x, y: c.y, type: 'scatter', mode: 'lines', name: `${houseName} F${fund} vs ${name}`,
        short: `${shortAfp(houseName)} vs ${shortBenchmark(fund)}`,
        line: { color: colorOf(cfg, houseName, true) || grayLine(0.8), width: 2.6 },
        // The value at the date and what that day added to it.
        text: c.y.map((v, i) => bps(v) + (i ? `  ·  day ${bps(v - c.y[i - 1])}` : '')),
        hovertemplate: `<b>vs ${name}</b>  %{text}<extra></extra>`,
      }));
    }
    const base100 = view === 'base';
    const rebase = (pts) => {
      const b = pts[0]?.[1];
      return pts.map((p) => (base100 && b ? (p[1] / b) * 100 : p[1]));
    };
    const out = [{
      x: windowed.map((p) => p[0]), y: rebase(windowed),
      type: 'scatter', mode: 'lines', name: current?.display_name || selected,
      short: shortBenchmark(fund),
      // The index in black (the theme's text color on the dark theme), the
      // fund in the house's color.
      line: { color: benchmarkInk(), width: 2.6 },
      hovertemplate: `<b>${current?.display_name || selected}</b>  %{y:,.4f}<extra></extra>`,
    }];
    // The overlay only makes sense rebased: a cuota of 280 and an index of
    // 115 share no scale.
    if (base100 && house?.length) {
      // Start both lines on the first date both have: one zero for the two.
      const first = windowed[0][0] > house[0][0] ? windowed[0][0] : house[0][0];
      const hp = house.filter((p) => p[0] >= first);
      const bp = windowed.filter((p) => p[0] >= first);
      out[0].x = bp.map((p) => p[0]); out[0].y = rebase(bp);
      out.push({
        x: hp.map((p) => p[0]), y: rebase(hp),
        type: 'scatter', mode: 'lines', name: `${houseName} F${fund}`, short: shortAfp(houseName),
        line: { color: colorOf(cfg, houseName, true) || grayLine(0.8), width: 2 },
        hovertemplate: `<b>${houseName} F${fund}</b>  %{y:,.4f}<extra></extra>`,
      });
    }
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [windowed, house, view, current, cfg]);

  // The index and each constituent on one scale. `partLines` is what the
  // CSV carries (every quote, nothing else); the chart draws them cut
  // where a series went too long without a quote.
  const partLines = useMemo(() => {
    if (!parts?.index?.length) return [];
    const name = current?.display_name || selected;
    const line = (points, rest) => ({
      x: points.map((p) => p[0]), y: points.map((p) => p[1]), type: 'scatter', mode: 'lines', ...rest });
    return [
      line(parts.index, {
        name, short: shortBenchmark(fund), line: { color: benchmarkInk(), width: 2.6 },
        hovertemplate: `<b>${name}</b>  %{y:,.2f}<extra></extra>` }),
      ...parts.constituents.map((c, i) => (c.points.length ? line(c.points, {
        name: partName(c), short: clip(partName(c), 26),
        line: { color: partColor(i), width: 1.6, dash: c.current ? 'solid' : 'dot' },
        hovertemplate: `<b>${partName(c)}</b>  %{y:,.2f}<extra></extra>` }) : null)).filter(Boolean),
    ];
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [parts, current, cfg]);
  const partTraces = useMemo(
    () => partLines.map((t) => cutAtGaps(t, parts?.long_gap_days ?? 5)), [partLines, parts]);

  const latest = versions.length ? versions[versions.length - 1] : null;
  const windowLabel = period === 'Custom' && dash?.customFrom && dash?.customTo
    ? `${fDate(dash.customFrom)} to ${fDate(dash.customTo)}` : period;
  const title = `${current?.display_name || '—'}`;
  const footer = view === 'alpha' ? 'Cumulative alpha' : view === 'base' ? 'Rebased to 100' : 'In level';
  const fmtPct = (v) => (v == null ? '-'
    : `${(v * 100).toLocaleString('es-PE', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}%`);
  const fmtRatio = (v) => (v == null ? '-'
    : `${v > 0 ? '+' : ''}${v.toLocaleString('es-PE', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
  const fmtPlain = (v) => (v == null ? '-'
    : v.toLocaleString('es-PE', { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
  // A thick rule where the unit changes (basis points -> percent), as in
  // the SPP tables.
  const winCols = win?.columns || [];
  const unitBreak = new Set(winCols.filter((c, i) => i > 0 && c[2] !== winCols[i - 1][2]).map((c) => c[0]));
  // Rolling alpha: one line and one histogram per reference, each in the
  // reference's color (the index in its black, an AFP in its own), the
  // histograms on the same bins so they can be read over each other. With
  // one reference both charts carry its rules - the mean, one and two
  // standard deviations; with several, only where each last value stands.
  const refColor = (key) => (key === 'benchmark' ? benchmarkInk() : colorOf(cfg, key, true) || grayLine(0.8));
  const refShort = (key) => (key === 'benchmark' ? shortBenchmark(fund) : shortAfp(key));
  const shownAlphas = (alphas || []).filter((a) => a.points?.length);
  const severalAlphas = shownAlphas.length > 1;
  const alphaRefs = shownAlphas.map((a) => a.reference).join(', ');
  const aStats = shownAlphas.length === 1 ? shownAlphas[0].stats : {};
  const alphaTraces = shownAlphas.map((a) => ({
    x: a.points.map((p) => p[0]), y: a.points.map((p) => p[1] * 100),
    type: 'scatter', mode: 'lines', name: `Alpha vs ${a.reference}`,
    short: severalAlphas ? `vs ${refShort(a.against)}` : `${shortAfp(houseName)} vs ${refShort(a.against)}`,
    line: { color: refColor(a.against), width: 2.2 },
    hovertemplate: `<b>vs ${a.reference}</b>  %{y:+,.2f}%<extra></extra>`,
  }));
  // Thirty bins over all the references together.
  const alphaBins = sharedBins(shownAlphas.map((a) => a.points.map((p) => p[1] * 100)));
  const histTraces = shownAlphas.map((a) => ({
    x: a.points.map((p) => p[1] * 100), type: 'histogram', name: `vs ${a.reference}`,
    ...alphaBins,
    marker: { color: refColor(a.against) }, opacity: severalAlphas ? 0.45 : 0.5,
    hovertemplate: `vs ${a.reference}  ·  %{x}%  ·  %{y} dates<extra></extra>`,
  }));
  const sigmaRules = (aStats.std > 0 ? [-2, -1, 0, 1, 2] : aStats.mean != null ? [0] : []).map((k) => ({
    k, at: (aStats.mean + k * (aStats.std || 0)) * 100,
    line: { color: ct.muted, width: k === 0 ? 1.4 : 1, dash: k === 0 ? 'solid' : 'dot' },
  }));
  const sigmaLabel = (k) => (k === 0 ? 'mean' : `${k > 0 ? '+' : '−'}${Math.abs(k)}σ`);
  const fmtSigned = (v) => (v == null ? '-'
    : `${v > 0 ? '+' : ''}${(v * 100).toLocaleString('es-PE', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}%`);
  const fmtSigma = (z) => `${z > 0 ? '+' : z < 0 ? '−' : ''}${Math.abs(z).toLocaleString('es-PE', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}σ`;
  // The name and the last value at the end of every line, in the three line
  // charts of the page. Each needs the height of its plotting area (chart
  // height minus top and bottom margins) to keep the labels apart.
  const levelLabels = endLabels(traces, view === 'alpha'
    ? { plotPx: 560 - 10 - 60, value: labelValue(1, ' bps', true), boldOver: 2, includeY: [0] }
    : { plotPx: 560 - 10 - 60, value: labelValue(2), boldOver: 2 });
  const partLabels = endLabels(partTraces, { plotPx: 460 - 10 - 60, value: labelValue(2), boldOver: 2 });
  // The series of the table - constituents, then conversion legs - and
  // how many of them went too long without a quote.
  const longGap = parts?.long_gap_days ?? 5;
  const partRows = [...(parts?.constituents || []), ...(parts?.conversions || [])];
  const withLongGaps = partRows.filter((r) => r.gaps.long_gaps.length).length;
  const fmtWeight = (w) => (w == null ? '—'
    : `${(w * 100).toLocaleString('es-PE', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} %`);
  // The cells every series has, constituent or conversion leg.
  const gapCells = (g) => (
    <>
      <td className="num">{nInt(g.quotes)}</td>
      <td className={`num${g.carried ? '' : ' dim'}`}>{nInt(g.carried)} of {nInt(g.dates)}</td>
      <td className={`num${g.longest && g.longest.days > longGap ? ' neg' : ''}`}>
        {g.longest
          ? `${nInt(g.longest.days)} d · ${fDate(g.longest.from)} → ${g.longest.open ? 'no quote since' : fDate(g.longest.to)}`
          : '—'}</td>
      <td className={`num${g.behind_days > longGap ? ' neg' : ''}`}>
        {g.last ? fDate(g.last) : 'no quote'}
        {g.behind_days > 0 ? ` · ${nInt(g.behind_days)} d behind` : ''}</td>
    </>
  );
  const rollLabels = endLabels(rollTraces, {
    plotPx: 420 - 10 - 60, value: labelValue(2, '%'), boldOver: 2, includeY: [0] });
  // Beta 1 is the index itself: the rule every line is read against.
  const betaLabels = endLabels(betaTraces, {
    plotPx: 420 - 10 - 60, value: labelValue(2), boldOver: 2, includeY: [1] });
  const alphaLabels = endLabels(alphaTraces, {
    plotPx: 400 - 10 - 50, value: labelValue(2, '%', true), boldOver: 2,
    includeY: [0, ...sigmaRules.map((r) => r.at)] });
  const fileName = (t) => t.toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '')
    .replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');

  return (
    <div className="bm-page">
      {/* The upstream masthead: brand name over the dashboard title, then
          the one-line subtitle, so every dashboard opens the same way. */}
      <div className="page-brand-block">
        <div className="page-brand-name">Profuturo Analytics</div>
        <div className="page-dashboard-title">Benchmarks</div>
      </div>
      <p className="page-sub">
        The desk's composite indices · {list ? `${nInt(list.length)} declared` : '—'}
        {current?.points ? ` · ${current.display_name}: ${nInt(current.points)} dates (${fDate(current.from)} to ${fDate(current.to)})` : ''}
      </p>
      {error && <div className="panel error">Error: {error}</div>}
      {behind && (
        <div className="panel bm-behind" role="status">
          <b>{current.display_name} is behind its prices.</b> It is computed to {fDate(current.to)} and its
          constituents have prices to {fDate(current.prices_to)}: from {fDate(current.to)} on its returns read 0 and
          the excess of the fund is not valid. Press <b>Rebuild</b> in <b>Registry</b> to bring it up to date.
        </div>
      )}
      {readEarlier && (
        <div className="panel bm-behind read-at-note" role="status">
          <b>Read at {fDate(asOf)}.</b> {current?.display_name || selected} has a level on {fDate(ownAsOf)}
          {fund != null && houseName ? ` and ${houseName} F${fund} has no unit value that day yet` : ''}:
          the chart, the returns and the risk on this page stop where the windows table does, so that
          both give the same figures.
        </div>
      )}

      <div className="panel">
        <div className="controls spp-controls">
          <div className="field"><label>Control date</label>
            <input className="date-input" type="date" value={controlDate || lastDate || ''}
              min={firstDate || undefined} max={lastDate || undefined} disabled={!lastDate}
              title="Everything on this page is read as of this date"
              onChange={(e) => e.target.value && setControlDate(e.target.value === lastDate ? '' : e.target.value)} /></div>
          <div className="field"><label>Benchmark{pillFund === 'all' ? '' : ` · Fund ${pillFund}`}</label>
            {visible.length
              ? <SppSeg items={visible.map((b) => [b.display_name, b.procode])} value={selected} onChange={setSelected} />
              : <span className="dim">No benchmark assigned to this fund.</span>}</div>
          <div className="field"><label>Scale</label>
            <SppSeg items={[['Level', 'level'], ['Base 100', 'base'], ...(canAlpha ? [['Alpha', 'alpha']] : [])]}
              value={view} onChange={setScale} /></div>
          {canAlpha && view !== 'alpha' && (
            <div className="field"><label>Compare</label>
              <SppSeg items={[[`${houseName} F${fund}`, true], ['Index only', false]]}
                value={compare} onChange={setCompare} /></div>
          )}
        </div>
      </div>

      <div className="bm-split">
        <div className="panel">
          <div className="spp-chart-header">
            <span />
            <div className="panel-title" style={{ margin: 0 }}>{title}</div>
            <DataDownload traces={traces} name={fileName(`${title} · ${footer} · ${windowLabel}`)} />
          </div>
          {traces.length ? (
            <PlotlyChart
              data={traces}
              style={{ width: '100%', height: 560 }}
              layout={{
                margin: { l: view === 'alpha' ? 95 : 70, r: Math.max(20, levelLabels.margin), t: 10, b: 60 },
                hovermode: 'x unified', showlegend: false,
                xaxis: { hoverformat: '%d %b %Y', range: levelLabels.xRange },
                yaxis: {
                  type: 'linear', range: levelLabels.yRange,
                  title: view === 'alpha' ? 'Cumulative alpha (bps)' : view === 'base' ? 'Base 100' : 'Level',
                  // In Alpha the zero is the index.
                  ...(view === 'alpha' ? { ticksuffix: ' bps', zeroline: true, zerolinecolor: ct.muted, zerolinewidth: 1.5 } : {}),
                },
                annotations: levelLabels.annotations,
              }}
            />
          ) : !selected
            ? <p className="page-sub dim">No benchmark to show: declare one in <b>Registry</b>.</p>
            : levels === null || (view === 'alpha' && windowed.length > 0 && house === null)
              ? <div className="loading">Loading…</div>
              : view === 'alpha' && windowed.length
                ? <p className="page-sub dim">The index and {houseName} F{fund} have no dates in common in this period.</p>
                : <p className="page-sub dim">No computed levels for this benchmark: declare a version and rebuild in <b>Registry</b>.</p>}
          {traces.length > 0 && (
            <p className="page-sub dim" style={{ textAlign: 'center', margin: '6px 0 0' }}>
              {footer}{view === 'base' && house?.length ? ` · ${houseName} F${fund} in its color, from the first common date` : ''}
              {view === 'alpha' ? ` · in basis points, ${houseName} F${fund} minus the index since ${fDate(traces[0].x[0])}; above zero the fund is ahead` : ''}
            </p>
          )}
        </div>

        <div className="panel">
          <div className="panel-title">Performance</div>
          <p className="page-sub">At the {controlDate ? 'control date' : 'last computed level'}{asOf ? ` (${fDate(asOf)})` : ''}; the
            index's figures of the windows table below, 3Y and 5Y annualized.</p>
          <table className="spp-report"><tbody>
            {RETURN_WINDOWS.map(([label, w]) => {
              const r = indexRow ? indexRow.values?.[w] ?? null : null;
              return (
                <tr key={label}><td>{label}</td>
                  <td className={`num ${r == null ? 'dim' : sign(shownValue(r, 'pct'))}`}>{fmtReturn(r, 'pct')}</td></tr>
              );
            })}
            <tr><td>{controlDate ? 'Level' : 'Last level'}</td><td className="num">{!upTo.length ? '—'
              : upTo[upTo.length - 1][1].toLocaleString('es-PE', { minimumFractionDigits: 2, maximumFractionDigits: 4 })}</td></tr>
          </tbody></table>

          <div className="panel-title" style={{ marginTop: 16 }}>Risk · {windowLabel}</div>
          <table className="spp-report"><tbody>
            <tr><td>Volatility</td><td className="num">{fmtPct(risk?.volatility)}</td></tr>
            {risk?.fund && (
              <>
                <tr><td>Volatility · {risk.fund}</td><td className="num">{fmtPct(risk.fund_volatility)}</td></tr>
                <tr><td>Tracking error</td><td className="num">{fmtPct(risk.tracking_error)}</td></tr>
                <tr><td>Information ratio</td>
                  <td className={`num ${sign(risk.information_ratio == null ? null : +risk.information_ratio.toFixed(2))}`}>
                    {fmtRatio(risk.information_ratio)}</td></tr>
              </>
            )}
          </tbody></table>
          <p className="page-sub dim" style={{ marginTop: 8 }}>
            Annualized, from daily returns over the chart's window
            {risk?.observations ? ` (${nInt(risk.observations)} returns, ${fDate(risk.from)} to ${fDate(risk.to)})` : ''}.
            {risk?.fund
              ? ` Tracking error and information ratio are ${risk.fund} against the index, on the dates both quote.`
              : ' Tracking error and information ratio need a fund: assign the index to one in Registry.'}
            {' '}A window under 20 returns gives no figure.
          </p>

          <div className="panel-title" style={{ marginTop: 16 }}>Current composition</div>
          {latest ? (
            <>
              <p className="page-sub" style={{ margin: '2px 0 6px' }}>
                Version {latest.version_id} · from {fDate(latest.effective_from)} · {METHODS[latest.method] || latest.method}
                {latest.rebalance_frequency ? ` (${latest.rebalance_frequency})` : ''}
                {' · '}<b>{latest.reason}</b> · recorded {fTime(latest.created_at)}
                {latest.recorded_by ? ` by ${latest.recorded_by}` : ''}
              </p>
              <table className="spp-report"><tbody>
                {latest.constituents.map((c) => (
                  <tr key={c.series_id}>
                    <td>{c.label}{(c.fx_series_id ? ` × ${c.fx_procode || 'FX'}` : '')
                      + (c.fx_divisor_series_id ? ` ÷ ${c.fx_divisor_procode || 'FX'}` : '')} <span className="dim">· {c.procode} · {c.source}</span></td>
                    <td className="num">{(c.weight * 100).toLocaleString('es-PE', { maximumFractionDigits: 2 })} %</td>
                  </tr>
                ))}
              </tbody></table>
              <p className="page-sub dim" style={{ marginTop: 8 }}>
                {versions.length} version(s) in total; the full history is in <b>Registry</b>.
              </p>
            </>
          ) : <p className="page-sub dim">No versions declared.</p>}
        </div>
      </div>

      <div className="panel">
        <div className="bm-roll-header">
          <div className="panel-title" style={{ margin: 0 }}>Constituents · {title}</div>
          <div className="bm-roll-tools">
            <DataDownload traces={partLines}
              name={fileName(`${title} · constituents · rebased to 100 · ${windowLabel}`)} />
          </div>
        </div>
        {partTraces.length ? (
          <>
            <PlotlyChart
              data={partTraces}
              style={{ width: '100%', height: 460 }}
              layout={{
                margin: { l: 70, r: Math.max(20, partLabels.margin), t: 10, b: 60 },
                hovermode: 'x unified', showlegend: false,
                xaxis: { hoverformat: '%d %b %Y', range: partLabels.xRange },
                yaxis: { type: 'linear', title: 'Base 100', range: partLabels.yRange },
                annotations: partLabels.annotations,
              }}
            />
            <p className="page-sub dim" style={{ textAlign: 'center', margin: '6px 0 0' }}>
              The index and each constituent rebased to 100 on {fDate(parts.from)}, each as the index prices it:
              converted, with dividends reinvested. A line is cut where its series went more
              than {longGap} days without a quote; a dotted one is not in the basket in force.
            </p>
            <p className="page-sub" style={{ margin: '14px 0 0' }}>
              {withLongGaps
                ? <><b className="neg">{nInt(withLongGaps)} of {nInt(partRows.length)} series</b> went more than {longGap} days without a quote in this window.</>
                : <>No series went more than {longGap} days without a quote in this window.</>}
            </p>
            <div className="table-wrap bm-parts">
              <table>
                <thead><tr>
                  <th className="bm-name">Series</th><th>Weight</th><th>Now</th><th>Quotes</th>
                  <th>Carried</th><th>Longest gap</th><th>Last quote</th>
                </tr></thead>
                <tbody>
                  {parts.constituents.map((c, i) => (
                    <tr key={c.key}>
                      <td className="bm-name">
                        <span className="bm-swatch" style={{ background: partColor(i) }} />
                        {partName(c)}
                        {' '}<span className="dim">· {c.procode} · {c.source}{c.current ? '' : ' · not in the basket in force'}</span>
                      </td>
                      <td className="num">{fmtWeight(c.weight)}</td>
                      <td className="num">{fmtWeight(c.weight_now)}</td>
                      {gapCells(c.gaps)}
                    </tr>
                  ))}
                  {parts.conversions.length > 0 && (
                    <tr className="bm-parts-head"><td colSpan={7}>Conversion series</td></tr>
                  )}
                  {parts.conversions.map((c) => (
                    <tr key={`${c.series_id}-${c.role}`}>
                      <td className="bm-name">
                        <span className="bm-swatch" />
                        {c.role === 'divisor' ? '÷' : '×'} {c.procode}
                        {' '}<span className="dim">· {[c.field, c.source].filter(Boolean).join(' · ')} · converts {c.used_by.join(', ')}</span>
                      </td>
                      <td className="num dim">—</td><td className="num dim">—</td>
                      {gapCells(c.gaps)}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="page-sub dim" style={{ marginTop: 8 }}>
              {windowLabel}: {nInt(parts.index.length)} index dates, {fDate(parts.from)} to {fDate(parts.to)}.
              {' '}<b>Weight</b> is the one declared in the basket in force, <b>Now</b> what it has drifted to at the end of the window.
              {' '}<b>Quotes</b> are the series' own prices in the window; <b>Carried</b>, the index dates it did not quote
              on, where the index priced it with its previous quote. <b>Longest gap</b> is the longest stretch
              between two of its quotes, in calendar days, in red over {longGap}; <b>Last quote</b> turns red when
              the series is more than {longGap} days behind the index.
            </p>
          </>
        ) : !selected
          ? <p className="page-sub dim">No benchmark to show.</p>
          : parts == null
            ? <div className="loading">Loading…</div>
            : <p className="page-sub dim">No computed levels for this benchmark in this period.</p>}
      </div>

      <div className="panel">
        <div className="panel-title">Performance windows</div>
        {win?.control && (
          <p className="page-sub" style={{ margin: '4px 0 0' }}>
            Control {fDate(win.dates.t)} · month start {fDate(win.dates.month)} ·
            M-1 {fDate(win.dates.month1)} · year start {fDate(win.dates.year)} ·
            fiscal year start {fDate(win.dates.fy)}
          </p>
        )}
        {win?.control ? (
          <>
            <div className="table-wrap bm-windows">
              <table>
                <colgroup>
                  <col className="bm-col-name" />
                  {winCols.map((c) => <col key={c[0]} />)}
                </colgroup>
                <thead><tr><th className="bm-name">&nbsp;</th>
                  {winCols.map((c) => (
                    <th key={c[0]} className={unitBreak.has(c[0]) ? 'bm-unit-break' : undefined}>{c[1]}</th>
                  ))}</tr></thead>
                <tbody>
                  {win.rows.map((r) => {
                    // Returns and the excess in whole basis points, as the
                    // tables of the SPP tablero.
                    // The risk rows carry their own unit: a tracking error
                    // is a percent in every column, an information ratio a
                    // plain number.
                    const risky = r.kind === 'te' || r.kind === 'ir' || r.kind === 'beta';
                    // A tracking error and a beta are sizes, not gains: no tone.
                    const plain = r.kind === 'te' || r.kind === 'beta';
                    return (
                      <tr key={r.kind} className={`bm-row-${r.kind}`}>
                        <td className="bm-name">{r.label}</td>
                        {winCols.map((c) => {
                          const v = r.values[c[0]];
                          const tone = plain ? '' : sign(risky ? +v?.toFixed(2) : shownValue(v, c[2]));
                          const cls = v == null ? 'num dim' : `num ${tone}`;
                          const text = r.kind === 'te' ? fmtPct(v) : r.kind === 'ir' ? fmtRatio(v)
                            : r.kind === 'beta' ? fmtPlain(v)
                              : fmtReturn(v, c[2]);
                          return (
                            <td key={c[0]} className={cls + (unitBreak.has(c[0]) ? ' bm-unit-break' : '')}>{text}</td>
                          );
                        })}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <p className="page-sub">Newest on the left. Up to 6M in basis points; from YTD on in
              percent. Trailing windows count back from the control date; 3Y, 5Y and 10Y are annualized.
              FY is the fiscal year, 31/10 to 31/10. The daily columns are that day's move, not cumulative.
              {win.rows.length > 1
                ? ' Tracking error (annualized, in percent in every column), information ratio and beta are the fund against the index over each window of more than one day, from the daily returns inside it; beta is the slope of the fund\'s daily returns on the index\'s (1 moves with it, under 1 moves less). The short ones (5D, MTD, the months) stand on very few returns: read them as an indication. A window is left empty when the fund or the index has no data by its base date. The control date and the bases are the unit value book\'s closes; the index is read at its last level on or before each one.'
                : ' The dates are the index\'s own: it is not assigned to a fund.'}</p>
          </>
        ) : !selected
          ? <div className="page-sub dim">No benchmark to show.</div>
          : win == null
            ? <div className="loading">Loading…</div>
            : <div className="page-sub dim">No computed levels for this benchmark.</div>}
      </div>

      <div className="panel">
        <div className="bm-roll-header">
          <div className="panel-title" style={{ margin: 0 }}>
            Rolling tracking error{fund != null ? ` · Fund ${fund}` : ''} vs {current?.display_name || '—'}</div>
          <div className="bm-roll-tools">
            <SppSeg items={WEIGHTS} value={rollMethod} onChange={setRollMethod} />
            {!rollEwma && (
              <>
                <label htmlFor="bm-roll-window">Window (days)</label>
                <input id="bm-roll-window" className={`date-input${rollValid ? '' : ' bm-roll-bad'}`}
                  type="number" min={ROLLING_MIN} max={ROLLING_MAX} step="1" value={rollText}
                  title={`Daily returns in each window, ${ROLLING_MIN} to ${nInt(ROLLING_MAX)}`}
                  onChange={(e) => setRollText(e.target.value)} />
              </>
            )}
            <DataDownload traces={rollTraces}
              name={fileName(`${title} · rolling tracking error ${rollEwma ? 'ewma 0.94' : `${rollWindow}d`} · ${windowLabel}`)} />
          </div>
        </div>
        {!rollEwma && !rollValid && (
          <p className="page-sub neg" style={{ margin: '6px 0 0', textAlign: 'right' }}>
            The window is a whole number of days between {ROLLING_MIN} and {nInt(ROLLING_MAX)}
            {rollTraces.length ? `; still showing ${nInt(rollWindow)}.` : '.'}</p>
        )}
        {rollTraces.length ? (
          <>
            <PlotlyChart
              data={rollTraces}
              style={{ width: '100%', height: 420 }}
              layout={{
                margin: { l: 70, r: Math.max(20, rollLabels.margin), t: 10, b: 60 },
                hovermode: 'x unified', showlegend: false,
                xaxis: { hoverformat: '%d %b %Y', range: rollLabels.xRange },
                yaxis: { type: 'linear', title: 'Tracking error (annualized)', ticksuffix: '%', range: rollLabels.yRange },
                annotations: rollLabels.annotations,
              }}
            />
            <p className="page-sub dim" style={{ margin: '6px 0 0' }}>
              {rollEwma ? (
                <>Each point is the annualized tracking error of that AFP's Fund {fund} against the index with
                  exponential weights on the daily returns up to that date; on the dates both
                  quote. {EWMA_TEXT}</>
              ) : (
                <>Each point is the tracking error of that AFP's Fund {fund} against the index over
                  the {nInt(rollWindow)} daily returns ending on that date, annualized; on the dates both
                  quote. {windowLabel} shown: the series are read from further back, so the first date
                  already has its whole window. A line starts where its first full window ends.</>
              )}
            </p>
          </>
        ) : !selected
          ? <p className="page-sub dim">No benchmark to show.</p>
          : rolling == null
            ? <div className="loading">Loading…</div>
            : fund == null
              ? <p className="page-sub dim">The index is not assigned to a fund: assign it in <b>Registry</b> to compare it with the AFPs' funds.</p>
              : <p className="page-sub dim">{rollEwma
                ? 'Not enough common history in this period: the exponential weights need 60 daily returns.'
                : `Not enough common history for a window of ${nInt(rollWindow)} days in this period: shorten the window or pick a longer period.`}</p>}
      </div>

      <div className="panel">
        <div className="bm-roll-header">
          <div className="panel-title" style={{ margin: 0 }}>
            Rolling beta{fund != null ? ` · Fund ${fund}` : ''} vs {current?.display_name || '—'}</div>
          <div className="bm-roll-tools">
            <SppSeg items={WEIGHTS} value={betaMethod} onChange={setBetaMethod} />
            {!betaEwma && (
              <>
                <label htmlFor="bm-beta-window">Window (days)</label>
                <input id="bm-beta-window" className={`date-input${betaWin.valid ? '' : ' bm-roll-bad'}`}
                  type="number" min={ROLLING_MIN} max={ROLLING_MAX} step="1" value={betaWin.text}
                  title={`Daily returns in each window, ${ROLLING_MIN} to ${nInt(ROLLING_MAX)}`}
                  onChange={(e) => betaWin.setText(e.target.value)} />
              </>
            )}
            <DataDownload traces={betaTraces}
              name={fileName(`${title} · rolling beta ${betaEwma ? 'ewma 0.94' : `${betaWin.value}d`} · ${windowLabel}`)} />
          </div>
        </div>
        {!betaEwma && !betaWin.valid && (
          <p className="page-sub neg" style={{ margin: '6px 0 0', textAlign: 'right' }}>
            The window is a whole number of days between {ROLLING_MIN} and {nInt(ROLLING_MAX)}
            {betaTraces.length ? `; still showing ${nInt(betaWin.value)}.` : '.'}</p>
        )}
        {betaTraces.length ? (
          <>
            <PlotlyChart
              data={betaTraces}
              style={{ width: '100%', height: 420 }}
              layout={{
                margin: { l: 70, r: Math.max(20, betaLabels.margin), t: 10, b: 60 },
                hovermode: 'x unified', showlegend: false,
                xaxis: { hoverformat: '%d %b %Y', range: betaLabels.xRange },
                yaxis: { type: 'linear', title: 'Beta to the index', range: betaLabels.yRange },
                shapes: [{ type: 'line', xref: 'paper', x0: 0, x1: 1, yref: 'y', y0: 1, y1: 1,
                  line: { color: ct.muted, width: 1, dash: 'dot' } }],
                annotations: betaLabels.annotations,
              }}
            />
            <p className="page-sub dim" style={{ margin: '6px 0 0' }}>
              Each point is the beta of that AFP's Fund {fund} to the index {betaEwma
                ? 'with exponential weights on the daily returns up to that date'
                : `over the ${nInt(betaWin.value)} daily returns ending on that date`}: the slope of the
              fund's daily returns on the index's, on the
              dates both quote. At 1 (the dotted rule) the fund moves with the index; under 1 it moves
              less than the index, over 1 more. {betaEwma ? EWMA_TEXT
                : `${windowLabel} shown: the series are read from further back, so the first date already has its whole window.`}
            </p>
          </>
        ) : !selected
          ? <p className="page-sub dim">No benchmark to show.</p>
          : betas == null
            ? <div className="loading">Loading…</div>
            : fund == null
              ? <p className="page-sub dim">The index is not assigned to a fund: assign it in <b>Registry</b> to compare it with the AFPs' funds.</p>
              : <p className="page-sub dim">{betaEwma
                ? 'Not enough common history in this period: the exponential weights need 60 daily returns.'
                : `Not enough common history for a window of ${nInt(betaWin.value)} days in this period: shorten the window or pick a longer period.`}</p>}
      </div>

      <div className="panel">
        <div className="bm-roll-header">
          <div className="panel-title" style={{ margin: 0 }}>
            Rolling alpha{houseName && fund != null ? ` · ${houseName} F${fund}` : ''} vs {alphaRefs || current?.display_name || '—'}</div>
          <div className="bm-roll-tools">
            {(alphaOptions.length > 1) && (
              <>
                <label title="One line and one distribution per reference picked">Against</label>
                <SppSeg multi items={alphaOptions.map((o) => [o.label, o.key])} value={against} onChange={toggleAgainst} />
              </>
            )}
            <label htmlFor="bm-alpha-window">Window (days)</label>
            <input id="bm-alpha-window" className={`date-input${alphaWin.valid ? '' : ' bm-roll-bad'}`}
              type="number" min={ROLLING_MIN} max={ROLLING_MAX} step="1" value={alphaWin.text}
              title={`Daily returns in each window, ${ROLLING_MIN} to ${nInt(ROLLING_MAX)}`}
              onChange={(e) => alphaWin.setText(e.target.value)} />
            <DataDownload traces={alphaTraces}
              name={fileName(`${title} · rolling alpha ${alphaWin.value}d vs ${alphaRefs} · ${windowLabel}`)} />
          </div>
        </div>
        {!alphaWin.valid && (
          <p className="page-sub neg" style={{ margin: '6px 0 0', textAlign: 'right' }}>
            The window is a whole number of days between {ROLLING_MIN} and {nInt(ROLLING_MAX)}
            {alphaTraces.length ? `; still showing ${nInt(alphaWin.value)}.` : '.'}</p>
        )}
        {alphaTraces.length ? (
          <>
            <div className="bm-alpha-split">
              <PlotlyChart
                data={alphaTraces}
                style={{ width: '100%', height: 400 }}
                layout={{
                  margin: { l: 70, r: Math.max(20, alphaLabels.margin), t: 10, b: 50 },
                  hovermode: 'x unified', showlegend: false,
                  xaxis: { hoverformat: '%d %b %Y', range: alphaLabels.xRange },
                  yaxis: { type: 'linear', title: `Alpha over ${nInt(alphaWin.value)} days`, ticksuffix: '%', zeroline: true,
                    range: alphaLabels.yRange },
                  shapes: sigmaRules.map((r) => ({
                    type: 'line', xref: 'paper', x0: 0, x1: 1, yref: 'y', y0: r.at, y1: r.at, line: r.line })),
                  // The rules are named on the left, over each one: the right
                  // margin belongs to the label at the end of the line.
                  annotations: [...sigmaRules.map((r) => ({
                    xref: 'paper', x: 0, xanchor: 'left', xshift: 4, yref: 'y', y: r.at, yanchor: 'bottom',
                    text: sigmaLabel(r.k), showarrow: false, font: { size: 10, color: ct.muted } })),
                  ...alphaLabels.annotations],
                }}
              />
              <PlotlyChart
                data={histTraces}
                style={{ width: '100%', height: 400 }}
                layout={{
                  margin: { l: 46, r: 16, t: 26, b: 50 },
                  showlegend: false, bargap: 0.04, barmode: 'overlay',
                  xaxis: { title: 'Alpha', ticksuffix: '%' },
                  yaxis: { title: 'Dates' },
                  shapes: [
                    ...sigmaRules.map((r) => ({
                      type: 'line', yref: 'paper', y0: 0, y1: 1, xref: 'x', x0: r.at, x1: r.at, line: r.line })),
                    ...shownAlphas.map((a) => ({
                      type: 'line', yref: 'paper', y0: 0, y1: 1, xref: 'x', x0: a.stats.last * 100, x1: a.stats.last * 100,
                      line: { color: refColor(a.against), width: 2.4 } })),
                  ],
                  annotations: [
                    ...sigmaRules.map((r) => ({
                      yref: 'paper', y: 1, yanchor: 'bottom', xref: 'x', x: r.at, text: sigmaLabel(r.k),
                      showarrow: false, font: { size: 10, color: ct.muted } })),
                    // One under the other, so two last values close together
                    // do not write over each other.
                    ...shownAlphas.map((a, i) => ({
                      yref: 'paper', y: 0.92 - i * 0.08, xref: 'x', x: a.stats.last * 100, xanchor: 'left', xshift: 4,
                      text: `${severalAlphas ? `${refShort(a.against)} ` : ''}now${a.stats.z == null ? '' : ` ${fmtSigma(a.stats.z)}`}`,
                      showarrow: false, font: { size: 11, color: refColor(a.against) } })),
                  ],
                }}
              />
            </div>
            {severalAlphas ? (
              <div className="table-wrap bm-alpha-stats">
                <table>
                  <thead><tr>
                    <th className="bm-name">Against</th><th>Alpha now</th><th>From the mean</th><th>Mean</th>
                    <th>Std deviation</th><th>At or below</th><th>Dates</th><th>Last date</th>
                  </tr></thead>
                  <tbody>
                    {shownAlphas.map((a) => (
                      <tr key={a.against}>
                        <td className="bm-name">
                          <span className="bm-swatch" style={{ background: refColor(a.against) }} />{a.reference}</td>
                        <td className={`num ${sign(+(a.stats.last * 100).toFixed(2))}`}>{fmtSigned(a.stats.last)}</td>
                        <td className="num">{a.stats.z == null ? '-' : fmtSigma(a.stats.z)}</td>
                        <td className="num">{fmtSigned(a.stats.mean)}</td>
                        <td className="num">{fmtPct(a.stats.std)}</td>
                        <td className="num">{fmtPct(a.stats.percentile)}</td>
                        <td className="num">{nInt(a.stats.count)}</td>
                        <td className="num">{fDate(a.points[a.points.length - 1][0])}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="page-sub" style={{ margin: '6px 0 0' }}>
                At {fDate(shownAlphas[0].points[shownAlphas[0].points.length - 1][0])} the alpha is <b className={sign(+(aStats.last * 100).toFixed(2))}>{fmtSigned(aStats.last)}</b>
                {aStats.z == null ? '' : <>, <b>{fmtSigma(aStats.z)}</b> from the mean</>}
                {' '}(mean {fmtSigned(aStats.mean)}{aStats.std == null ? '' : `, standard deviation ${fmtPct(aStats.std)}`}):
                {' '}{fmtPct(aStats.percentile)} of the {nInt(aStats.count)} dates shown were at or below it.
              </p>
            )}
            <p className="page-sub dim" style={{ margin: '4px 0 0' }}>
              Alpha is {houseName} F{fund}'s return over the {nInt(alphaWin.value)} daily returns ending on each date
              minus that of {severalAlphas ? 'each reference' : alphaRefs} over the same dates; not annualized.
              {severalAlphas
                ? ' Each reference has its line and its distribution in its own color, on the same bins; a vertical rule marks where its last figure stands. '
                : ' '}
              The distribution and its mean and standard deviations are those of the dates shown ({windowLabel}): a
              longer period gives the last figure more history to stand against. Consecutive dates share most of
              their window, so the figures are not independent draws.
            </p>
          </>
        ) : !selected
          ? <p className="page-sub dim">No benchmark to show.</p>
          : alphas == null
            ? <div className="loading">Loading…</div>
            : fund == null
              ? <p className="page-sub dim">The index is not assigned to a fund: assign it in <b>Registry</b> to measure the fund's alpha.</p>
              : <p className="page-sub dim">Not enough common history for a window of {nInt(alphaWin.value)} days in this period: shorten the window or pick a longer period.</p>}
      </div>
    </div>
  );
}
