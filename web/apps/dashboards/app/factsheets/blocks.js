// web/apps/dashboards/app/factsheets/blocks.js
// ---------------------------------------------------------------------------
// The shapes a factsheet block comes in (table, chart, stats, text,
// heading, error) drawn on screen, and the one function that turns a chart
// block into Plotly traces and layout. The PDF uses that same function
// with paper colors, so the sheet on screen and the sheet on paper are the
// same figures drawn twice.
//
// A block arrives already computed and formatted by /api/factsheets/render:
// nothing here knows which module a block came from.
// ---------------------------------------------------------------------------
'use client';

import dynamic from 'next/dynamic';
import { colorOf, GRAY_HEX } from '../../lib/spp';
import { chartTheme } from '../../lib/theme';

const PlotlyChart = dynamic(() => import('../../components/PlotlyChart'), { ssr: false });

// Lines that are not an AFP (a benchmark, a single series): a fixed order
// of tones, the first one the brand's.
const SCREEN_EXTRA = ['#E83224', '#4C8DF6', '#E0A030', '#2DD4A0'];
// On paper a line that is not an AFP (a benchmark) goes dark: the AFPs keep
// the colors they have on screen, so the reader finds each one where the
// monitor taught them to look.
const PAPER_HOUSE = '#D02B1F';
const PAPER_EXTRA = ['#1f2933', '#3b6fb6', '#b07a1c'];

// Columns of the sheet's six-column grid each width takes, and the height
// of a chart on screen. The PDF reads the same widths.
export const SPANS = { third: 2, half: 3, two_thirds: 4, full: 6 };
export const WIDTH_LABELS = [['⅓', 'third'], ['½', 'half'], ['⅔', 'two_thirds'], ['Full', 'full']];
export const HEIGHT_LABELS = [['Short', 'short'], ['Normal', 'normal'], ['Tall', 'tall']];
const CHART_PX = { short: 240, normal: 340, tall: 460 };

// "PROFUTURO F3" names the AFP's fund: the color is the AFP's.
const afpName = (name) => String(name).replace(/ F\d$/, '');

/**
 * Plotly data and layout of a chart block. `paper`: white background and
 * print tones (the PDF); otherwise the live theme and the AFPs' own colors.
 *
 * A line chart carries the name and the last value of each series at the
 * end of its line (as the SPP Panel does), so it reads without a legend:
 * `plotPx` is the height of the plotting area, needed to keep neighbouring
 * labels a line of type apart; `compact` (a narrow block) leaves the value
 * out. The room the labels need on the right comes back as `labelMargin`.
 */
export function plotOf(block, { cfg, paper = false, plotPx = 0, compact = false } = {}) {
  const t = paper ? { muted: '#666666', text: '#222222' } : chartTheme();
  let extra = 0;
  const colorFor = (tr) => {
    const c = colorOf(cfg, afpName(tr.name), true);
    if (c !== GRAY_HEX) return c;
    if (paper) return tr.house ? PAPER_HOUSE : PAPER_EXTRA[extra++ % PAPER_EXTRA.length];
    return SCREEN_EXTRA[extra++ % SCREEN_EXTRA.length];
  };
  const width = paper ? 2.4 : 1.7;
  const data = (block.traces || []).map((tr) => (tr.type === 'histogram' ? {
    x: tr.x, type: 'histogram', nbinsx: 30, name: tr.name,
    marker: { color: paper ? '#b8c0ca' : 'rgba(128, 138, 152, 0.45)' },
    hovertemplate: `%{x}${block.x_suffix || ''}  ·  %{y}<extra></extra>`,
  } : {
    x: tr.x, y: tr.y, type: 'scatter', mode: 'lines', name: tr.name,
    line: { color: colorFor(tr), width: tr.house ? width * 1.5 : width, dash: tr.dash || 'solid' },
    hovertemplate: `<b>${tr.name}</b>  %{y:,.2f}${block.y_suffix || ''}<extra></extra>`,
  }));

  const size = paper ? 20 : 10;
  const rules = block.rules || [];
  const shapes = rules.map((r) => {
    const line = r.now
      ? { color: paper ? PAPER_HOUSE : SCREEN_EXTRA[0], width: paper ? 3.5 : 2.4 }
      : { color: t.muted, width: r.strong ? (paper ? 2 : 1.4) : (paper ? 1.5 : 1), dash: r.strong ? 'solid' : 'dot' };
    return r.axis === 'x'
      ? { type: 'line', yref: 'paper', y0: 0, y1: 1, xref: 'x', x0: r.at, x1: r.at, line }
      : { type: 'line', xref: 'paper', x0: 0, x1: 1, yref: 'y', y0: r.at, y1: r.at, line };
  });
  const annotations = rules.map((r) => {
    const font = { size: r.now ? size + 1 : size, color: r.now ? (paper ? PAPER_HOUSE : SCREEN_EXTRA[0]) : t.muted };
    if (r.axis !== 'x') {
      // On the left, over its rule: the right margin belongs to the labels
      // at the end of the lines.
      return { xref: 'paper', x: 0, xanchor: 'left', xshift: 4, yref: 'y', y: r.at, yanchor: 'bottom',
        text: r.label, showarrow: false, font };
    }
    return r.now
      ? { yref: 'paper', y: 0.9, xref: 'x', x: r.at, xanchor: 'left', xshift: 4, text: r.label, showarrow: false, font }
      : { yref: 'paper', y: 1, yanchor: 'bottom', xref: 'x', x: r.at, text: r.label, showarrow: false, font };
  });

  const histogram = data.some((d) => d.type === 'histogram');
  const layout = {
    hovermode: histogram ? 'closest' : 'x unified',
    showlegend: data.length > 1,
    bargap: 0.04,
    shapes, annotations,
    xaxis: { title: block.x_title, ticksuffix: block.x_suffix || '', hoverformat: histogram ? undefined : '%d %b %Y' },
    yaxis: { title: block.y_title, ticksuffix: block.y_suffix || '', zeroline: !!block.zero },
  };

  // ---- Labels at the end of the lines ---------------------------------------
  const lines = data.filter((d) => d.type === 'scatter' && d.y?.length && d.y[d.y.length - 1] != null);
  let labelMargin = 0;
  if (lines.length && plotPx > 0) {
    let lo = Infinity; let hi = -Infinity;
    lines.forEach((d) => d.y.forEach((v) => { if (v != null) { if (v < lo) lo = v; if (v > hi) hi = v; } }));
    rules.filter((r) => r.axis !== 'x').forEach((r) => { lo = Math.min(lo, r.at); hi = Math.max(hi, r.at); });
    if (block.zero) { lo = Math.min(lo, 0); hi = Math.max(hi, 0); }
    const pad = (hi - lo || Math.abs(hi) || 1) * 0.06;
    lo -= pad; hi += pad;
    const labelSize = paper ? 20 : 11;
    const gap = (labelSize * 1.3) / (plotPx / (hi - lo));
    const suffix = block.y_suffix || '';
    const digits = suffix.includes('bps') ? 0 : 2;
    const value = (v) => `${v.toLocaleString('es-PE', { minimumFractionDigits: digits, maximumFractionDigits: digits })}${suffix}`;
    // One line: the title already says what it is, the label gives the figure.
    const textOf = (d) => {
      const last = d.y[d.y.length - 1];
      if (lines.length === 1) return value(last);
      return compact ? d.name : `${d.name}  ${value(last)}`;
    };
    const labels = lines.map((d) => ({
      anchor: d.y[d.y.length - 1], color: d.line.color, text: textOf(d), bold: d.line.width > width,
    })).sort((a, b) => b.anchor - a.anchor);
    // Top-down: each label at least a line of type under the one above;
    // bottom-up: the stack does not run past the floor.
    labels.forEach((l, i) => { l.y = i ? Math.min(l.anchor, labels[i - 1].y - gap) : l.anchor; });
    for (let i = labels.length - 1; i >= 0; i -= 1) {
      const floor = i === labels.length - 1 ? lo + gap / 2 : labels[i + 1].y + gap;
      labels[i].y = Math.max(labels[i].y, floor);
    }
    let x0 = null; let x1 = null;
    lines.forEach((d) => {
      if (x0 == null || d.x[0] < x0) x0 = d.x[0];
      const last = d.x[d.x.length - 1];
      if (x1 == null || last > x1) x1 = last;
    });
    layout.yaxis.range = [lo, hi];
    // The lines run to the edge of the grid; the labels sit just outside it.
    if (x0 != null && x1 != null && x0 !== x1) layout.xaxis.range = [x0, x1];
    // Level date labels, fewer in a narrow block: tilted they eat the chart.
    layout.xaxis.tickangle = 0;
    if (compact) { layout.xaxis.nticks = 3; layout.xaxis.tickformat = '%b %y'; }
    layout.showlegend = false;
    layout.annotations = [...annotations, ...labels.map((l) => ({
      xref: 'paper', x: 1, xanchor: 'left', xshift: paper ? 10 : 6, yref: 'y', y: l.y, yanchor: 'middle',
      align: 'left', text: l.text, showarrow: false,
      font: { color: l.color, size: labelSize, weight: l.bold ? 700 : 400 },
    }))];
    const longest = Math.max(...labels.map((l) => l.text.length));
    // The screen's type is monospaced and wider than the paper's Helvetica.
    labelMargin = Math.round(longest * labelSize * (paper ? 0.56 : 0.64) + (paper ? 26 : 20));
  }
  return { data, layout, labelMargin };
}

function Table({ block }) {
  return (
    <div className="table-wrap fs-table">
      <table>
        <thead><tr>
          {block.columns.map((c, i) => (
            <th key={i} className={c.align === 'left' ? 'fs-left' : undefined}>{c.label}</th>
          ))}
        </tr></thead>
        <tbody>
          {block.rows.map((r, i) => (
            <tr key={i} className={r.bold ? 'fs-bold' : undefined}>
              {r.cells.map((cell, j) => (
                <td key={j} className={block.columns[j]?.align === 'left' ? 'fs-left'
                  : `num ${cell === '-' ? 'dim' : (r.tones?.[j] || '')}`}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function BlockView({ block, cfg, height = 'normal', width = 'full' }) {
  if (block.kind === 'heading') return <h2 className="fs-heading">{block.text}</h2>;
  let body = null;
  if (block.kind === 'error') body = <p className="fs-error">{block.error}</p>;
  else if (block.kind === 'text') body = <p className="fs-text">{block.text}</p>;
  else if (block.kind === 'table') body = <Table block={block} />;
  else if (block.kind === 'stats') {
    body = (
      <div className="fs-stats">
        {block.items.map((it) => (
          <div key={it.label} className="fs-stat">
            <div className="fs-stat-label">{it.label}</div>
            <div className={`fs-stat-value ${it.tone || ''}`}>{it.value}</div>
          </div>
        ))}
      </div>
    );
  } else if (block.kind === 'chart') {
    const px = CHART_PX[height] || CHART_PX.normal;
    const margin = { l: 58 + 7 * (block.y_suffix || '').length, t: 22, b: 46 };
    const { data, layout, labelMargin } = plotOf(block, {
      cfg, plotPx: px - margin.t - margin.b, compact: width === 'third' });
    body = (
      <PlotlyChart data={data} style={{ width: '100%', height: px }}
        layout={{ ...layout, margin: { ...margin, r: Math.max(16, labelMargin) } }} />
    );
  }
  return (
    <section className="fs-block">
      <div className="fs-block-title">{block.title}</div>
      {block.subtitle && <div className="fs-block-sub">{block.subtitle}</div>}
      {body}
      {block.note && block.kind !== 'error' && <p className="fs-note">{block.note}</p>}
    </section>
  );
}
