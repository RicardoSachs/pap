// web/apps/dashboards/app/risk/page.js
// ---------------------------------------------------------------------------
// Risk · Tracking error. Ex-ante tracking error of the fund in the global
// pill against a benchmark picked here, over /api/risk:
//
//   - KPI strip: TE, the same with short-history names removed, the beta
//     to the benchmark, the absolute volatility, the scenario TE once trades
//     exist, coverage and NAV seen by the model
//   - history: the stored rolling series of TE or volatility (one big chart,
//     switched) and, under it, of beta (weights of each date, window
//     ending on it) inside the pill's period; "Compute history" recomputes
//     that range in the shared background task
//   - calculator: trades as weight changes (% of NAV) against a cash line or
//     another holding (a switch). The scenario recalculates by itself when
//     the trade list changes, with the same covariance inputs; nothing is
//     saved
//   - contributors chart and detail table, base against scenario
//
// Units: TE and contributions are annualised fractions shown as %;
// contributions sum to TE, "share" is the same number over TE (sums to 100%).
// Two decompositions of the same TE ("Contributions" selector):
//   active  on active weights: benchmark legs are rows of their own
//   bench   on excess returns over the benchmark: the legs are spread over
//           the holdings; adds asset TE (100% in the asset), standalone TE
//           (the position alone) and correlation with the active return.
//           contribution = sign(weight) x standalone x correlation. NAV the
//           model did not see is an "Uncovered NAV" row, so it still sums.
// The same selector has a third view that is not a split of TE:
//   beta    the fund's ex-ante beta to the benchmark, same covariance.
//           Asset beta x fund weight = beta contribution; they sum to the
//           fund's beta (a plain number, not %). The "Beta" tile also gives
//           the TE split: beta bet and residual, whose squares add to TE^2.
//   vol     the fund's absolute volatility in PEN, same covariance. Asset
//           vol (100% in the asset), standalone (the position alone) and
//           contributions that sum to the fund's volatility.
// The big history chart shows TE or volatility (fund and benchmark), picked
// by "Chart"; beta keeps its small chart under it.
// Asset keys are entity ids as text, or CCY_<code> for a currency exposure
// (cash, deposits, receivables and forward legs of that currency).
// ---------------------------------------------------------------------------
'use client';

import { useEffect, useMemo, useRef, useState } from 'react';
import dynamic from 'next/dynamic';
import { apiGet, apiSend, pct, num } from '../../lib/api';
import { useDashboard } from '../../components/DashboardProvider';
import KpiBar from '../../components/KpiBar';
import DataTable from '../../components/DataTable';
import AssetPicker from '../../components/AssetPicker';
import Log from '../../components/Log';
import useTask from '../../components/useTask';

const PlotlyChart = dynamic(() => import('../../components/PlotlyChart'), { ssr: false });

const BLUE = '#5B8CFF';
const AMBER = '#C9A84C';
const LS_BENCH = 'profuturo.risk.benchmark';
const WINDOW_DAYS = 756;
const TOP_N = 15;
const NUDGES = [-1, -0.5, 0.5, 1];      // one-click trades, % of NAV

// halflife '' = equal weights. 11.2 days is RiskMetrics lambda 0.94.
const ESTIMATORS = [
  ['', 'Equal weights · 3 years'],
  ['126', 'EWMA · half-life 126 days'],
  ['63', 'EWMA · half-life 63 days'],
  ['11.2', 'EWMA · λ 0.94 (11.2 days)'],
];
const VIEWS = [['active', 'TE · on active weights'], ['bench', 'TE · versus benchmark'], ['beta', 'Beta'], ['vol', 'Volatility']];
const VIEW_TITLE = { active: 'on active weights', bench: 'versus benchmark', beta: 'beta to the benchmark', vol: 'fund volatility' };
// which row fields a view decomposes, and the total they sum to
const FIELDS = { active: ['contribution', 'share'], bench: ['contribution_bench', 'share_bench'],
  beta: ['beta_contribution'], vol: ['vol_contribution'] };
const TOTAL = { active: 'te', bench: 'te', beta: 'beta', vol: 'vol' };
const CHARTS = [['te', 'Tracking error'], ['vol', 'Volatility']];
// the calculator's result: [label, field, shown as %]
const MEASURES = [['Tracking error', 'te', true], ['Beta', 'beta', false], ['Volatility', 'vol', true]];
const FREQS = [['weekly', 'Weekly'], ['monthly', 'Month-end'], ['daily', 'Daily']];

const signed = (x, digits = 2) => (x == null ? '—' : `${x >= 0 ? '+' : ''}${(x * 100).toFixed(digits)}%`);
const tone = (x) => (x == null || x === 0 ? '' : x > 0 ? 'neg' : 'pos');   // more risk reads red

export default function RiskPage() {
  const { portfolioId, range } = useDashboard();
  const { task, busy, start } = useTask();

  const [benchmarks, setBenchmarks] = useState(null);
  const [benchmark, setBenchmark] = useState('');
  const [asOf, setAsOf] = useState('');             // '' = latest available
  const [halflife, setHalflife] = useState('');
  const [freq, setFreq] = useState('weekly');
  const [view, setView] = useState('active');
  const [chart, setChart] = useState('te');         // what the big history chart shows

  const [base, setBase] = useState(null);
  const [scenario, setScenario] = useState(null);
  const [history, setHistory] = useState([]);
  const [loading, setLoading] = useState(false);
  const [recalculating, setRecalculating] = useState(false);
  const [error, setError] = useState(null);
  const [echo, setEcho] = useState(null);

  // ---- calculator form ----
  const [trades, setTrades] = useState([]);
  const [asset, setAsset] = useState(null);         // { key, name }
  const [mode, setMode] = useState('change');       // which box was typed: 'change' by x% | 'set' to x%
  const [amount, setAmount] = useState('');
  const [funding, setFunding] = useState('CCY_PEN');
  const [calcError, setCalcError] = useState(null);
  const amountRef = useRef(null);
  const calcSeq = useRef(0);

  // asset keys belong to a fund: a new fund starts a clean calculator
  useEffect(() => { setTrades([]); setAsset(null); setAmount(''); setFunding('CCY_PEN'); }, [portfolioId]);

  const query = useMemo(() => {
    const sp = new URLSearchParams({ portfolio_id: portfolioId, benchmark, window_days: WINDOW_DAYS });
    if (halflife) sp.set('halflife_days', halflife);
    return sp;
  }, [portfolioId, benchmark, halflife]);

  // benchmarks once; remember the last one used
  useEffect(() => {
    apiGet('/api/benchmarks')
      .then((j) => {
        const items = j.benchmarks || [];
        setBenchmarks(items);
        let stored = '';
        try { stored = localStorage.getItem(LS_BENCH) || ''; } catch { /* ignore */ }
        setBenchmark(items.some((b) => b.procode === stored) ? stored : (items[0]?.procode || ''));
      })
      .catch((e) => { setBenchmarks([]); setError(e.message); });
  }, []);

  const pickBenchmark = (procode) => {
    setBenchmark(procode);
    try { localStorage.setItem(LS_BENCH, procode); } catch { /* ignore */ }
  };

  // base calculation
  useEffect(() => {
    if (!portfolioId || !benchmark) return;
    let stale = false;
    setLoading(true); setError(null); setScenario(null);
    const sp = new URLSearchParams(query);
    if (asOf) sp.set('date', asOf);
    apiSend(`/api/risk/tracking-error?${sp}`, 'GET').then((r) => {
      if (stale) return;
      if (r.ok) setBase(r.data); else { setBase(null); setError(r.data.detail); }
      setLoading(false);
    });
    return () => { stale = true; };
  }, [portfolioId, benchmark, asOf, query]);

  // stored history inside the pill's period
  const loadHistory = () => {
    if (!portfolioId || !benchmark) return;
    const sp = new URLSearchParams(query);
    sp.set('from', range.from); sp.set('to', range.to);
    apiGet(`/api/risk/tracking-error/series?${sp}`)
      .then((j) => setHistory(j.series || []))
      .catch(() => setHistory([]));
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(loadHistory, [portfolioId, benchmark, query, range.from, range.to]);

  const computeHistory = async () => {
    setEcho(null);
    const r = await apiSend('/api/risk/tracking-error/series', 'POST', {
      portfolio_id: Number(portfolioId), benchmark, date_from: range.from, date_to: range.to,
      freq, window_days: WINDOW_DAYS, halflife_days: halflife ? Number(halflife) : null,
    });
    if (!r.ok) { setEcho({ ok: false, text: r.data.detail }); return; }
    start(r.data.action, (t) => {
      loadHistory();
      setEcho(t.error
        ? { ok: false, text: `The history run failed: ${t.error}` }
        : { ok: true, text: `History stored: ${t.result?.dates ?? 0} dates.` });
    });
  };

  // ---- calculator ----
  const baseRows = base?.rows || [];
  const byKey = useMemo(() => Object.fromEntries(baseRows.map((r) => [r.key, r])), [baseRows]);
  const tradable = useMemo(
    () => baseRows.filter((r) => r.kind !== 'benchmark').sort((a, b) => a.name.localeCompare(b.name)),
    [baseRows]);
  const cashLines = useMemo(() => {
    const keys = baseRows.filter((r) => r.kind === 'currency').map((r) => r.key);
    return keys.includes('CCY_PEN') ? keys : ['CCY_PEN', ...keys];
  }, [baseRows]);
  const lineName = (k) => (k.startsWith('CCY_') ? `${k.slice(4)} cash` : byKey[k]?.name || k);
  // "against" picker: cash lines pinned first, then the holdings (a switch)
  const againstLines = useMemo(() => [
    ...cashLines.map((k) => ({ key: k, name: `${k.slice(4)} cash`, w_port: byKey[k]?.w_port || 0, group: 'Cash', pinned: true })),
    ...tradable.filter((r) => r.kind !== 'currency').map((r) => ({ ...r, group: 'Switch with a holding' })),
  ], [cashLines, tradable, byKey]);
  const against = useMemo(
    () => ({ key: funding, name: funding.startsWith('CCY_') ? `${funding.slice(4)} cash` : byKey[funding]?.name || funding }),
    [funding, byKey]);

  // net weight change per asset key over every trade, funding legs included:
  // this is what the scenario is priced on
  const net = useMemo(() => {
    const d = {};
    for (const t of trades) {
      d[t.key] = (d[t.key] || 0) + t.delta;
      d[t.funding] = (d[t.funding] || 0) - t.delta;
    }
    return d;
  }, [trades]);
  const weightNow = (k) => (byKey[k]?.w_port || 0) + (net[k] || 0);   // base + trades so far

  const tradeKey = asset?.key || '';
  const currentWeight = weightNow(tradeKey);
  const typed = amount === '' ? NaN : Number(amount);
  const delta = Number.isNaN(typed) ? null : (mode === 'set' ? typed / 100 - currentWeight : typed / 100);
  // the two boxes are one number: typing in either fills the other
  const boxValue = (m) => (mode === m ? amount
    : delta == null ? '' : ((m === 'set' ? currentWeight + delta : delta) * 100).toFixed(2));
  const type = (m) => (e) => { setMode(m); setAmount(e.target.value); };

  // same asset against the same line is one trade: a second entry adds to it
  const addTrade = (d = delta) => {
    if (!base || !tradeKey || !d || tradeKey === funding) return;
    setTrades((list) => {
      const same = list.find((t) => t.key === tradeKey && t.funding === funding);
      return same
        ? list.map((t) => (t === same ? { ...t, delta: t.delta + d } : t)).filter((t) => Math.abs(t.delta) > 1e-9)
        : [...list, { id: Date.now(), key: tradeKey, name: asset.name, delta: d, funding }];
    });
    setAmount('');
  };
  const editTrade = (id, text) => {
    const d = Number(text) / 100;
    if (text === '' || Number.isNaN(d)) return;
    setTrades((list) => (d ? list.map((t) => (t.id === id ? { ...t, delta: d } : t)) : list.filter((t) => t.id !== id)));
  };
  const removeTrade = (id) => setTrades((list) => list.filter((t) => t.id !== id));
  const pickAsset = (r) => { setAsset({ key: r.key, name: r.name }); amountRef.current?.focus(); };
  const onEnter = (e) => { if (e.key === 'Enter') addTrade(); };

  // scenario follows the trade list by itself. The previous scenario stays on
  // screen while the new one is priced; a late answer of an older list is dropped.
  useEffect(() => {
    const id = ++calcSeq.current;
    const deltas = Object.fromEntries(Object.entries(net).filter(([, v]) => Math.abs(v) > 1e-9));
    if (!base || !Object.keys(deltas).length) { setScenario(null); setRecalculating(false); setCalcError(null); return undefined; }
    setRecalculating(true);
    const timer = setTimeout(async () => {
      const r = await apiSend('/api/risk/tracking-error/what-if', 'POST', {
        portfolio_id: base.portfolio.portfolio_id, benchmark: base.benchmark, date: base.as_of,
        window_days: base.window_days, halflife_days: base.halflife_days || null, deltas,
      });
      if (id !== calcSeq.current) return;
      setRecalculating(false);
      if (r.ok) { setScenario(r.data); setCalcError(null); } else { setScenario(null); setCalcError(r.data.detail); }
    }, 300);
    return () => clearTimeout(timer);
  }, [net, base]);

  // lines the trades would push below zero (an overdrawn cash line, a short)
  const overdrawn = Object.keys(net).filter((k) => net[k] < 0 && weightNow(k) < -1e-9);

  // ---- derived views ----
  const rows = useMemo(() => {
    const scn = Object.fromEntries((scenario?.rows || []).map((r) => [r.key, r]));
    const keys = [...new Set([...baseRows.map((r) => r.key), ...Object.keys(scn)])];
    const [cf, sf] = FIELDS[view];
    const whole = base?.[TOTAL[view]];
    const out = keys.map((k) => {
      const b = byKey[k]; const s = scn[k];
      const ref = b || s;
      return {
        beta_bench: ref.beta_bench, asset_vol: ref.asset_vol, vol_standalone: b?.vol_standalone ?? 0,
        asset_te: ref.asset_te, corr: b?.corr ?? null, standalone: b?.standalone ?? 0,
        scn_standalone: s ? s.standalone : null,
        __key: k, key: k, name: ref.name, kind: ref.kind, tier: (s || ref).tier,
        n_obs: (s || ref).n_obs, beta: (s || ref).beta,
        w_port: b?.w_port ?? 0, w_bench: ref.w_bench, active: b?.active ?? -ref.w_bench,
        contribution: b?.[cf] ?? 0,
        share: sf ? b?.[sf] ?? 0 : whole ? (b?.[cf] ?? 0) / whole : null,
        scn_w_port: s ? s.w_port : null,
        scn_contribution: s ? s[cf] : null,
        scn_change: s ? s[cf] - (b?.[cf] ?? 0) : null,
      };
    });
    // weight the model did not see: without this row the column misses TE
    if (view === 'bench' && base && Math.abs(base.uncovered_bench || 0) > 1e-9) {
      const u = base.uncovered_bench; const su = scenario ? scenario.uncovered_bench || 0 : null;
      out.push({
        __key: '__uncovered', key: '__uncovered', name: 'Uncovered NAV', kind: 'uncovered', tier: '',
        w_port: 1 - base.w_port_sum, w_bench: 0, active: null, asset_te: null, corr: null, standalone: null,
        contribution: u, share: base.te ? u / base.te : null,
        scn_w_port: scenario ? 1 - scenario.w_port_sum : null, scn_standalone: null,
        scn_contribution: su, scn_change: scenario ? su - u : null,
      });
    }
    return out;
  }, [baseRows, byKey, scenario, view, base]);

  const gross = baseRows.reduce((s, r) => s + Math.abs(r.active), 0);
  const fullGross = baseRows.filter((r) => r.tier === 'full').reduce((s, r) => s + Math.abs(r.active), 0);
  const change = scenario && base ? scenario.te - base.te : null;
  // the beta view shows plain numbers, the TE views percentages
  const isBeta = view === 'beta';
  const unit = isBeta ? 1 : 100;
  const fmtC = (v) => (v == null ? '—' : isBeta ? v.toFixed(3) : pct(v, 3));
  const fmtD = (v) => (v == null ? '—' : isBeta ? `${v >= 0 ? '+' : ''}${v.toFixed(3)}` : signed(v, 3));
  const total = base?.[TOTAL[view]];
  const scnTotal = scenario?.[TOTAL[view]];
  const movers = scenario
    ? rows.filter((r) => Math.abs(r.scn_change || 0) > 5e-6)
      .sort((a, b) => Math.abs(b.scn_change) - Math.abs(a.scn_change)).slice(0, 3)
    : [];

  const kpis = [
    { label: 'Tracking error', value: base ? pct(base.te) : '—',
      meta: base ? `as of ${base.as_of} · ${base.n_days} daily returns` : '' },
    { label: 'Short history at zero vol', value: base ? pct(base.te_zero_vol) : '—',
      meta: 'gap to TE = what rests on the backfill' },
    { label: 'Beta', value: base?.beta != null ? base.beta.toFixed(2) : '—',
      meta: base?.te_beta != null ? `active ${base.beta >= 1 ? '+' : ''}${(base.beta - 1).toFixed(2)} · TE split: beta bet ${pct(base.te_beta)} · residual ${pct(base.te_residual)}` : '' },
    { label: 'Volatility (PEN)', value: base?.vol != null ? pct(base.vol) : '—',
      meta: base?.vol != null
        ? `benchmark ${pct(base.vol_bench)} · correlation ${base.corr_bench == null ? '—' : base.corr_bench.toFixed(2)}` : '' },
    { label: 'Scenario TE', value: scenario ? pct(scenario.te) : '—', accent: true,
      meta: scenario
        ? `${signed(change)} vs base · beta ${scenario.beta.toFixed(2)} · ${trades.length} trade${trades.length === 1 ? '' : 's'}`
        : 'add a trade in the calculator' },
    { label: 'Coverage', value: gross ? pct(fullGross / gross, 1) : '—', meta: 'active weight on full history' },
    { label: 'NAV in model', value: base ? pct(base.w_port_sum, 1) : '—',
      meta: base?.aum != null ? `AUM ${num(base.aum, 0)}` : '' },
  ];

  const top = [...rows]
    .sort((a, b) => Math.abs(b.scn_contribution ?? b.contribution) - Math.abs(a.scn_contribution ?? a.contribution))
    .slice(0, TOP_N).reverse();
  const bar = (name, field, color) => ({
    type: 'bar', orientation: 'h', name, marker: { color },
    y: top.map((r) => r.name), x: top.map((r) => (r[field] ?? 0) * unit),
    hovertemplate: `%{y}: %{x:.3f}${isBeta ? '' : '%'}<extra></extra>`,
  });
  const barTraces = scenario
    ? [bar('Base', 'contribution', BLUE), bar('Scenario', 'scn_contribution', AMBER)]
    : [bar('Base', 'contribution', BLUE)];

  const historyTraces = [
    { type: 'scatter', mode: 'lines+markers', name: 'Tracking error', line: { color: BLUE },
      x: history.map((h) => h.date), y: history.map((h) => h.te * 100),
      hovertemplate: '%{x}: %{y:.2f}%<extra></extra>' },
    { type: 'scatter', mode: 'lines', name: 'Short history at zero vol', line: { color: AMBER, dash: 'dot' },
      x: history.map((h) => h.date), y: history.map((h) => h.te_zero_vol * 100),
      hovertemplate: '%{x}: %{y:.2f}%<extra></extra>' },
  ];
  const volHistory = history.filter((h) => h.vol != null);
  const volLine = (name, field, color) => ({
    type: 'scatter', mode: 'lines+markers', name, line: { color },
    x: volHistory.map((h) => h.date), y: volHistory.map((h) => h[field] * 100),
    hovertemplate: '%{x}: %{y:.2f}%<extra></extra>',
  });
  const volTraces = [volLine('Fund', 'vol', BLUE), volLine('Benchmark', 'vol_bench', AMBER)];
  // rows stored before the beta and volatility columns existed have none until recomputed
  const betaHistory = history.filter((h) => h.beta != null);
  const betaTraces = [
    { type: 'scatter', mode: 'lines+markers', name: 'Beta', line: { color: BLUE },
      x: betaHistory.map((h) => h.date), y: betaHistory.map((h) => h.beta),
      hovertemplate: '%{x}: %{y:.3f}<extra></extra>' },
  ];

  const cols = [
    { key: 'name', label: 'Asset', align: 'left',
      render: (v, r) => (r.kind === 'benchmark' || r.kind === 'uncovered' ? v
        : <button className="btn" title="Trade this line in the calculator" onClick={() => pickAsset(r)}>{v}</button>) },
    { key: 'kind', label: 'Kind', align: 'left', render: (v) => <span className="tag">{v}</span> },
    { key: 'tier', label: 'History', align: 'left',
      render: (v) => <span className={v === 'full' ? '' : 'neg'}>{v}</span> },
    { key: 'n_obs', label: 'Obs', numeric: true, defaultHidden: true },
    { key: 'beta', label: 'Bucket beta', numeric: true, defaultHidden: true, render: (v) => (v == null ? '—' : v.toFixed(2)) },
    { key: 'w_port', label: 'Fund', numeric: true, render: (v) => pct(v) },
    { key: 'w_bench', label: 'Bench', numeric: true, render: (v) => pct(v) },
    { key: 'active', label: 'Active', numeric: true, render: (v) => signed(v) },
    ...(view === 'bench' ? [
      { key: 'asset_te', label: 'Asset TE', numeric: true, render: (v) => pct(v) },
      { key: 'standalone', label: 'Standalone TE', numeric: true, render: (v) => pct(v, 3) },
      { key: 'corr', label: 'Corr', numeric: true, render: (v) => (v == null ? '—' : v.toFixed(2)) },
    ] : []),
    ...(isBeta ? [
      { key: 'beta_bench', label: 'Asset beta', numeric: true, render: (v) => (v == null ? '—' : v.toFixed(2)) },
    ] : []),
    ...(view === 'vol' ? [
      { key: 'asset_vol', label: 'Asset vol', numeric: true, render: (v) => pct(v) },
      { key: 'vol_standalone', label: 'Standalone vol', numeric: true, render: (v) => pct(v, 3) },
    ] : []),
    { key: 'contribution', label: { beta: 'Beta contribution', vol: 'Vol contribution' }[view] || 'Contribution',
      numeric: true, render: fmtC },
    { key: 'share', label: `Share of ${{ beta: 'beta', vol: 'volatility' }[view] || 'TE'}`, numeric: true,
      render: (v) => pct(v, 1) },
    ...(scenario ? [
      { key: 'scn_w_port', label: 'Scn fund', numeric: true, render: (v) => pct(v) },
      ...(view === 'bench' ? [{ key: 'scn_standalone', label: 'Scn standalone', numeric: true, render: (v) => pct(v, 3) }] : []),
      { key: 'scn_contribution', label: 'Scn contribution', numeric: true, render: fmtC },
      // more beta is not "more risk": no red/green in the beta view
      { key: 'scn_change', label: 'Δ contribution', numeric: true,
        render: (v) => <span className={isBeta ? '' : tone(v)}>{fmtD(v)}</span>, csv: (v) => v },
    ] : []),
  ];
  const totalRow = {
    name: 'Total',
    contribution: total != null ? fmtC(total) : '',
    share: total != null ? pct(1, 1) : '',
    ...(scenario ? { scn_contribution: fmtC(scnTotal), scn_change: fmtD(scnTotal - total) } : {}),
  };
  const warnings = [
    base?.fx_missing?.length ? `No FX series for ${base.fx_missing.join(', ')}: that exposure carries no currency risk.` : null,
    base?.stale?.length ? `Stale prices (over half the daily returns are zero): ${base.stale.join(', ')}.` : null,
    base && Math.abs(base.w_bench_sum - 1) > 0.001 ? `Benchmark weights sum to ${pct(base.w_bench_sum)}; rematerialize it.` : null,
  ].filter(Boolean);

  return (
    <div>
      <div className="page-brand-block">
        <div className="page-brand-name">Profuturo Analytics</div>
        <div className="page-dashboard-title">Risk</div>
      </div>
      <p className="page-sub">Tracking error · ex-ante, annualised: today&apos;s active weights against the
        covariance of daily returns in PEN. Contributions sum to the tracking error.</p>

      <div className="panel">
        <div className="controls">
          <div className="field"><label htmlFor="r-bench">Benchmark</label>
            <select id="r-bench" className="select" value={benchmark} onChange={(e) => pickBenchmark(e.target.value)}>
              {benchmarks === null && <option value="">Loading…</option>}
              {benchmarks && !benchmarks.length && <option value="">No benchmark declared</option>}
              {(benchmarks || []).map((b) => <option key={b.procode} value={b.procode}>{b.display_name}</option>)}
            </select></div>
          <div className="field"><label htmlFor="r-date">Weights as of</label>
            <input id="r-date" className="date-input" type="date" value={asOf} onChange={(e) => setAsOf(e.target.value)} /></div>
          <div className="field"><label htmlFor="r-est">Covariance</label>
            <select id="r-est" className="select" value={halflife} onChange={(e) => setHalflife(e.target.value)}>
              {ESTIMATORS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select></div>
          <div className="field"><label htmlFor="r-view">Contributions</label>
            <select id="r-view" className="select" value={view} onChange={(e) => setView(e.target.value)}
              title="What the contributors chart and the detail table decompose: the tracking error (two ways), the fund's beta or its volatility">
              {VIEWS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select></div>
          {asOf && <div className="field"><label aria-hidden="true">&nbsp;</label>
            <button className="btn" onClick={() => setAsOf('')}>Latest date</button></div>}
        </div>
      </div>

      <KpiBar tiles={kpis} />

      {error && <div className="panel error">Error: {error}</div>}
      {warnings.map((w) => <div className="panel neg" key={w}>{w}</div>)}

      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1fr)', gap: 18, alignItems: 'start' }}>
        <div className="panel">
          <div className="panel-title">History · rolling ex-ante ({range.from} → {range.to})</div>
          {!history.length ? <div className="muted">No stored history for this pair, covariance and period.</div>
            : chart === 'vol' && !volHistory.length
              ? <div className="muted">Volatility is not stored for these dates yet: compute the history again.</div>
              : <PlotlyChart data={chart === 'vol' ? volTraces : historyTraces}
                layout={{ yaxis: { title: '%' } }} style={{ height: '320px' }} />}
          {history.length > 0 && (betaHistory.length
            ? <PlotlyChart data={betaTraces}
              layout={{ yaxis: { title: 'beta' }, shapes: [{ type: 'line', xref: 'paper', x0: 0, x1: 1, y0: 1, y1: 1,
                line: { color: AMBER, dash: 'dot', width: 1 } }] }} style={{ height: '200px' }} />
            : <div className="muted">Beta is not stored for these dates yet: compute the history again.</div>)}
          <div className="controls" style={{ marginTop: 12 }}>
            <div className="field"><label htmlFor="r-chart">Chart</label>
              <select id="r-chart" className="select" value={chart} onChange={(e) => setChart(e.target.value)}>
                {CHARTS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
              </select></div>
            <div className="field"><label htmlFor="r-freq">Cadence</label>
              <select id="r-freq" className="select" value={freq} onChange={(e) => setFreq(e.target.value)}>
                {FREQS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
              </select></div>
            <div className="field"><label aria-hidden="true">&nbsp;</label>
              <button className="btn" disabled={busy || !benchmark || !portfolioId} onClick={computeHistory}
                title="Recompute and store the history of the period in the pill">Compute history</button></div>
          </div>
          {task && <Log task={task} />}
        </div>

        <div className="panel">
          <div className="panel-title">Top {TOP_N} contributors · {VIEW_TITLE[view]} ({isBeta ? 'beta units' : '%, annualised'})</div>
          {loading ? <div className="loading">Loading… the first read of a date takes a while.</div>
            : rows.length
              ? <PlotlyChart data={barTraces}
                layout={{ barmode: 'group', margin: { l: 170, r: 20, t: 10, b: 40 },
                  xaxis: { title: isBeta ? 'beta' : '%', zeroline: true, zerolinewidth: 2 }, yaxis: { automargin: true } }}
                style={{ height: `${Math.max(320, top.length * (scenario ? 34 : 24))}px` }} />
              : <div className="muted">—</div>}
        </div>
      </div>

      <div className="panel">
        <div className="panel-title">Calculator · trades on top of the {base?.as_of || ''} weights</div>
        <p className="page-sub">Pick a holding or search any security, type the change or the new weight
          (% of NAV) and press Enter. Each trade is taken from, or paid into, the &quot;against&quot; line. The
          scenario recalculates by itself; nothing is saved.</p>
        <div className="controls">
          <AssetPicker key={portfolioId} held={tradable} value={asset} onSelect={setAsset} />
          <div className="field"><label htmlFor="c-change">Change by %</label>
            <input id="c-change" ref={amountRef} className="date-input" type="number" step="0.1" style={{ width: 100 }}
              value={boxValue('change')} placeholder="+1.00" onChange={type('change')} onKeyDown={onEnter} /></div>
          <div className="field"><label htmlFor="c-target">New weight %</label>
            <input id="c-target" className="date-input" type="number" step="0.1" style={{ width: 100 }}
              value={boxValue('set')} placeholder={tradeKey ? (currentWeight * 100).toFixed(2) : ''}
              onChange={type('set')} onKeyDown={onEnter} /></div>
          {/* cleared, it falls back to PEN cash: a trade always has a counterpart */}
          <AssetPicker key={`against-${portfolioId}`} label="Against" heldOnly held={againstLines} value={against}
            onSelect={(v) => setFunding(v ? v.key : 'CCY_PEN')} />
          <div className="field"><label aria-hidden="true">&nbsp;</label>
            <button className="btn primary" disabled={!base || !tradeKey || !delta || tradeKey === funding}
              onClick={() => addTrade()}>Add trade</button></div>
          <div className="field"><label>One click</label>
            <div style={{ display: 'flex', gap: 6 }}>
              {NUDGES.map((n) => (
                <button key={n} className="btn" disabled={!base || !tradeKey || tradeKey === funding}
                  onClick={() => addTrade(n / 100)}>{n > 0 ? '+' : ''}{n}%</button>
              ))}
              <button className="btn" disabled={!base || !tradeKey || tradeKey === funding || Math.abs(currentWeight) < 1e-9}
                title="Take the weight of this line to zero" onClick={() => addTrade(-currentWeight)}>Close</button>
            </div></div>
        </div>
        <div className="muted mono" style={{ marginTop: 8, minHeight: 18 }}>
          {tradeKey === funding && tradeKey ? 'The asset and the "against" line are the same.'
            : tradeKey ? (
              <>
                {asset.name}: {pct(currentWeight)}
                {delta ? ` → ${pct(currentWeight + delta)} (${signed(delta)}${base?.aum != null ? `, ≈ PEN ${num(delta * base.aum, 0)}` : ''})` : ' now'}
                {' · '}{lineName(funding)}: {pct(weightNow(funding))}{delta ? ` → ${pct(weightNow(funding) - delta)}` : ''}
              </>
            ) : ''}
        </div>

        {trades.length > 0 && (
          <div className="table-wrap" style={{ marginTop: 12 }}>
            <table>
              <thead><tr><th>Asset</th><th className="num">Δ weight %</th><th className="num">Weight after</th>
                <th className="num">≈ PEN</th><th>Against</th><th /></tr></thead>
              <tbody>
                {trades.map((t) => (
                  <tr key={t.id}>
                    <td><button className="btn" title="Trade this line again"
                      onClick={() => { setFunding(t.funding); pickAsset(t); }}>{t.name}</button></td>
                    {/* uncontrolled: commits on Enter or on leaving the box; 0 removes the trade */}
                    <td className="num"><input key={t.delta} className="date-input" type="number" step="0.1"
                      style={{ width: 90, textAlign: 'right' }} defaultValue={(t.delta * 100).toFixed(2)}
                      aria-label={`Weight change of ${t.name}`}
                      onBlur={(e) => { if (e.target.value !== e.target.defaultValue) editTrade(t.id, e.target.value); }}
                      onKeyDown={(e) => { if (e.key === 'Enter') e.target.blur(); }} /></td>
                    <td className="num">{pct(weightNow(t.key))}</td>
                    <td className="num">{base?.aum != null ? num(t.delta * base.aum, 0) : '—'}</td>
                    <td>{lineName(t.funding)}</td>
                    <td><button className="btn danger" title="Remove this trade" aria-label={`Remove ${t.name}`}
                      onClick={() => removeTrade(t.id)}>×</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {overdrawn.map((k) => (
          <div className="neg" key={k} style={{ marginTop: 8 }}>
            {lineName(k)} would end at {pct(weightNow(k))}: the trades take more than the line holds.
          </div>
        ))}
        <div className="controls" style={{ marginTop: 12, alignItems: 'center' }}>
          <button className="btn" disabled={!trades.length} onClick={() => setTrades([])}>Clear trades</button>
          {recalculating && <span className="muted">Recalculating…</span>}
          {scenario && (
            <span className="mono" style={{ opacity: recalculating ? 0.5 : 1 }}>
              {movers.length > 0 && <>Biggest moves ({VIEW_TITLE[view]}): {movers.map((r, i) => (
                <span key={r.key}>{i ? ', ' : ''}{r.name} <span className={isBeta ? '' : tone(r.scn_change)}>{fmtD(r.scn_change)}</span></span>
              ))}</>}
            </span>
          )}
          {calcError && <span className="neg">{calcError}</span>}
        </div>
        {scenario && (
          <div className="table-wrap" style={{ marginTop: 8, maxWidth: 460, opacity: recalculating ? 0.5 : 1 }}>
            <table>
              <thead><tr><th>Measure</th><th className="num">Base</th><th className="num">Scenario</th>
                <th className="num">Change</th></tr></thead>
              <tbody>
                {MEASURES.map(([label, f, isPct]) => {
                  const d = scenario[f] - base[f];
                  const show = (v) => (isPct ? pct(v) : v.toFixed(3));
                  return (
                    <tr key={f}><td>{label}</td><td className="num">{show(base[f])}</td>
                      <td className="num">{show(scenario[f])}</td>
                      <td className="num"><span className={isPct ? tone(d) : ''}>
                        {isPct ? signed(d) : `${d >= 0 ? '+' : ''}${d.toFixed(3)}`}</span></td></tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="panel">
        <div className="panel-title">Detail · {VIEW_TITLE[view]}</div>
        {view === 'vol' && <p className="page-sub">Absolute risk of the fund in PEN, not against the benchmark.
          Asset vol: volatility of 100% in the asset. Standalone vol: weight × asset vol. Contribution: the
          position&apos;s part of the fund&apos;s volatility after diversification; the column sums to it, the
          standalone column does not. Stale prices understate these numbers.</p>}
        {isBeta && <p className="page-sub">Asset beta: sensitivity of the asset&apos;s PEN return to the benchmark&apos;s.
          Beta contribution = fund weight × asset beta; the column sums to the fund&apos;s beta. Benchmark-only legs
          and NAV the model did not see contribute nothing.</p>}
        {view === 'bench' && <p className="page-sub">Each holding against the whole benchmark. Asset TE: tracking
          error of 100% in the asset. Standalone TE: weight × asset TE, the position as the only bet. Contribution
          = standalone × correlation with the fund&apos;s active return (signed by the weight); it sums to the
          tracking error, the standalone column does not.</p>}
        {loading ? <div className="loading">Loading…</div>
          : rows.length
            ? <DataTable columns={cols} rows={rows} initialSort={scenario ? 'scn_contribution' : 'contribution'}
              totalRow={totalRow} storageKey="risk-te"
              exportName={`${base?.portfolio?.procode || 'fund'}_te_${base?.as_of || ''}`} />
            : <div className="muted">No data.</div>}
      </div>
    </div>
  );
}
