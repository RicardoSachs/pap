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
 */
export function plotOf(block, { cfg, paper = false } = {}) {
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
      return { xref: 'paper', x: 1, xanchor: 'left', yref: 'y', y: r.at, text: r.label, showarrow: false, font };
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
  return { data, layout };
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

export function BlockView({ block, cfg, height = 'normal' }) {
  if (block.kind === 'heading') return <h2 className="fs-heading">{block.text}</h2>;
  const rightMargin = (block.rules || []).some((r) => r.axis !== 'x') ? 46 : 16;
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
    const { data, layout } = plotOf(block, { cfg });
    body = (
      <PlotlyChart data={data} style={{ width: '100%', height: CHART_PX[height] || CHART_PX.normal }}
        layout={{ ...layout, margin: { l: 58 + 7 * (block.y_suffix || '').length, r: rightMargin, t: 22, b: 46 } }} />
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
