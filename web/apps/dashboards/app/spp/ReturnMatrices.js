// web/apps/dashboards/app/spp/ReturnMatrices.js
// ---------------------------------------------------------------------------
// OURS. The return tables of the Panel again, as three grids of small bar
// charts: one row of charts per fund, one column per window (YTD, 3Y, 5Y,
// 10Y). Relative (the house minus each competitor), absolute (every AFP's
// own return) and the house against the benchmark assigned to the fund (its
// return, the index's and the excess).
//
// The figures are the API's (/api/spp/windows, "matrices"): the same returns
// the tables print, so a bar never disagrees with its cell. Each grid is ONE
// Plotly figure with a subplot per cell, not sixteen charts: they share
// their margins and line up by construction. Every cell has its own scale -
// a year to date and ten years annualized do not fit one axis - so the value
// is written on each bar and the axis carries no ticks.
//
// The download is a small Excel table built by the API from those same rows.
// ---------------------------------------------------------------------------
'use client';

import { useState } from 'react';
import dynamic from 'next/dynamic';
import { apiUrl, colorOf, grayLine, shortAfp } from '../../lib/spp';
import { chartTheme, useThemeVersion } from '../../lib/theme';

const PlotlyChart = dynamic(() => import('../../components/PlotlyChart'), { ssr: false });

const ROW_PX = 150;
const TOP_PX = 34;        // the window names
const BOTTOM_PX = 22;
const LEFT_PX = 64;       // the fund names
const pctText = (v) => `${v >= 0 ? '+' : ''}${(v * 100).toFixed(2)}%`;
const axisName = (base, n) => (n === 1 ? base : `${base}${n}`);

// What a bar is called under it: an AFP by its three letters.
const tickOf = (s) => (s.role === 'relative' ? `vs ${shortAfp(s.name)}`
  : s.role === 'benchmark' ? 'BMK' : s.role === 'excess' ? 'Excess' : shortAfp(s.name));

/**
 * Plotly data and layout of one grid. `blocks`: [{fund, series}], `columns`:
 * [[key, label]], `inkOf(series, index, count, value)`: the bar's color.
 */
function figure({ blocks, columns, inkOf, emptyRow, theme }) {
  const rows = blocks.length;
  const cols = columns.length;
  const height = rows * ROW_PX + TOP_PX + BOTTOM_PX;
  const data = [];
  const annotations = [];
  const layout = {};
  const gapX = 0.03;
  // Room inside each row for the bar names under the axis.
  const rowH = 1 / rows;
  const padY = 0.24 * rowH;

  columns.forEach(([key, label], c) => {
    annotations.push({
      text: `<b>${label}</b>${key === 'ytd' ? '' : ' · annualized'}`,
      xref: 'paper', yref: 'paper', x: (c + 0.5) / cols, y: 1,
      xanchor: 'center', yanchor: 'bottom', yshift: 10, showarrow: false,
      font: { size: 12, color: theme.text },
    });
  });

  blocks.forEach((block, r) => {
    const top = 1 - r * rowH;
    const yDomain = [top - rowH + padY, top - 0.04 * rowH];
    const yMid = (yDomain[0] + yDomain[1]) / 2;
    annotations.push({
      text: `Fund ${block.fund}`, xref: 'paper', yref: 'paper', x: 0, y: yMid,
      xanchor: 'right', yanchor: 'middle', xshift: -12, showarrow: false,
      font: { size: 12, color: theme.muted },
    });
    if (!block.series.length) {
      annotations.push({
        text: emptyRow(block.fund), xref: 'paper', yref: 'paper', x: 0.5, y: yMid,
        xanchor: 'center', yanchor: 'middle', showarrow: false,
        font: { size: 12, color: theme.muted },
      });
    }
    columns.forEach(([key, label], c) => {
      const n = r * cols + c + 1;
      const xDomain = [c / cols + gapX / 2, (c + 1) / cols - gapX / 2];
      const shown = block.series.filter((s) => s.values[key] != null);
      const ys = shown.map((s) => s.values[key] * 100);
      // The zero is always in sight, and the side a label sits on gets room.
      const lo = Math.min(0, ...ys);
      const hi = Math.max(0, ...ys);
      const span = (hi - lo) || 1;
      layout[axisName('xaxis', n)] = {
        domain: xDomain, anchor: axisName('y', n), type: 'category',
        // Every bar keeps its place, also the one without a figure.
        categoryorder: 'array', categoryarray: block.series.map(tickOf),
        range: [-0.6, block.series.length - 0.4],
        showgrid: false, showline: false, zeroline: false, fixedrange: true,
        tickfont: { size: 10, color: theme.muted }, ticks: '',
        visible: block.series.length > 0,
      };
      layout[axisName('yaxis', n)] = {
        domain: yDomain, anchor: axisName('x', n),
        range: [lo - span * (lo < 0 ? 0.3 : 0.06), hi + span * (hi > 0 ? 0.3 : 0.06)],
        showticklabels: false, showgrid: false, showline: false, fixedrange: true,
        zeroline: true, zerolinecolor: theme.muted, zerolinewidth: 1,
        visible: block.series.length > 0,
      };
      if (block.series.length && !shown.length) {
        annotations.push({
          text: 'no data', xref: 'paper', yref: 'paper',
          x: (xDomain[0] + xDomain[1]) / 2, y: yMid, xanchor: 'center', yanchor: 'middle',
          showarrow: false, font: { size: 11, color: theme.muted },
        });
      }
      data.push({
        type: 'bar', xaxis: axisName('x', n), yaxis: axisName('y', n),
        x: shown.map(tickOf), y: ys,
        text: shown.map((s) => pctText(s.values[key])),
        textposition: 'outside', cliponaxis: false,
        textfont: { size: 10, color: theme.text },
        marker: { color: shown.map((s) => inkOf(s, block.series.indexOf(s), block.series.length, s.values[key])) },
        customdata: shown.map((s) => s.label),
        hovertemplate: `<b>Fund ${block.fund} · ${label}</b><br>%{customdata}: %{text}<extra></extra>`,
        width: 0.62,
      });
    });
  });

  return {
    data, height,
    layout: {
      ...layout, annotations, showlegend: false, bargap: 0.3,
      margin: { l: LEFT_PX, r: 8, t: TOP_PX, b: BOTTOM_PX },
    },
  };
}

function Matrix({ title, note, kind, blocks, columns, inkOf, emptyRow, control, openAtStart = true }) {
  // Plotly cannot size itself inside a closed <details>: the figure is
  // mounted only while its section is open.
  const [open, setOpen] = useState(openAtStart);
  useThemeVersion();
  const theme = chartTheme();
  const any = blocks.some((b) => b.series.length);
  const fig = open && any ? figure({ blocks, columns, inkOf, emptyRow, theme }) : null;
  const href = apiUrl(`/api/spp/windows/matrix?${new URLSearchParams({ kind, date: control })}`);
  return (
    <details className="spp-collapsible" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>{title}</summary>
      <div className="spp-matrix-head">
        <p className="page-sub" style={{ margin: 0 }}>{note}</p>
        {/* The same rows as a small table: funds and series down, the
            windows across. Built by the API, a real .xlsx. */}
        {any
          ? <a className="btn" href={href} title="Download these figures as a small Excel table">↓ Data · Excel</a>
          : <button type="button" className="btn" disabled>↓ Data · Excel</button>}
      </div>
      {fig ? (
        <div className="spp-matrix">
          <PlotlyChart data={fig.data} layout={fig.layout} style={{ height: `${fig.height}px` }} />
        </div>
      ) : open && <p className="page-sub dim">{emptyRow(null)}</p>}
    </details>
  );
}

export default function ReturnMatrices({ cfg, matrices, control }) {
  useThemeVersion();
  if (!matrices || !control) return null;
  const theme = chartTheme();
  const house = cfg?.house;
  const columns = matrices.columns || [];
  const bySign = (v) => (v < 0 ? theme.negative : theme.positive);
  // The house in its color, the competitors in grays of decreasing weight:
  // the Panel's scheme, so a bar says "the house" before it says which AFP.
  const identity = (s, i, count) => {
    if (s.role === 'house') return colorOf(cfg, house, true);
    if (s.role === 'benchmark') return theme.muted;
    const others = Math.max(1, count - 1);
    return grayLine((0.85 - (0.5 * (i - 1)) / Math.max(1, others - 1)).toFixed(2));
  };
  // Only the funds that have a benchmark get a row of charts; the others
  // are named in the note - three empty rows said nothing.
  const withBench = (matrices.benchmark || []).filter((b) => b.series.length);
  const named = withBench
    .map((b) => `Fund ${b.fund}: ${b.series.find((s) => s.role === 'benchmark')?.name}`);
  const without = (matrices.benchmark || []).filter((b) => !b.series.length).map((b) => `Fund ${b.fund}`);
  const windowsText = columns.map((c) => c[1]).join(', ');
  const scale = 'In percent; 3Y, 5Y and 10Y annualized. Each chart has its own scale: read the figure on the bar.';
  return (
    <>
      <Matrix kind="relative" control={control} columns={columns} blocks={matrices.relative || []}
        title={`Relative returns in charts · ${house} minus each competitor · ${windowsText}`}
        note={`A bar above zero: ${house} ahead of that AFP in the window. ${scale}`}
        inkOf={(s, i, n, v) => bySign(v)}
        emptyRow={() => 'No returns to compare at this date.'} />
      <Matrix kind="absolute" control={control} columns={columns} blocks={matrices.absolute || []}
        title={`Absolute returns in charts · every AFP · ${windowsText}`}
        note={`${house} in its color, the other AFPs in gray. ${scale}`}
        inkOf={identity}
        emptyRow={() => 'No returns at this date.'} />
      <Matrix kind="benchmark" control={control} columns={columns} blocks={withBench}
        title={`${house} vs its benchmark in charts · fund, benchmark and excess · ${windowsText}`}
        note={`${named.length ? `${named.join(' · ')}. ` : ''}`
          + `${without.length && named.length ? `No benchmark assigned: ${without.join(', ')}. ` : ''}`
          + `Excess: ${house} minus the benchmark, green ahead and red behind. `
          + `A window the benchmark's history does not reach has no bar. ${scale}`}
        inkOf={(s, i, n, v) => (s.role === 'excess' ? bySign(v) : identity(s, i, n))}
        emptyRow={() => 'No benchmark is assigned to a fund: assign one in Benchmarks · Registry.'} />
    </>
  );
}
