// web/apps/dashboards/app/factsheets/pdf.js
// ---------------------------------------------------------------------------
// The factsheet as a PDF, built in the browser from the SAME rendered
// blocks the preview shows: tables with jspdf-autotable, charts rasterized
// by Plotly from plotOf() in paper colors. A4 portrait, one block after
// another, a new page when the next one does not fit.
//
// jspdf, jspdf-autotable and Plotly load only when the button is pressed.
// jsPDF's base font is Latin-1: what it cannot print is replaced (latin1).
// ---------------------------------------------------------------------------
'use client';

import { fDate } from '../../lib/spp';
import { plotOf } from './blocks';

const CHART_W = 1600;
const CHART_H = 700;
const GREEN = [22, 140, 90];
const RED = [190, 40, 40];
const GRAY = [95, 95, 95];
const HOUSE_SHADE = [253, 238, 236];

const latin1 = (t) => String(t ?? '')
  .replace(/−/g, '-').replace(/→/g, '->').replace(/σ/g, ' sd').replace(/[“”]/g, '"').replace(/[‘’]/g, "'")
  .replace(/[–—]/g, '-').replace(/…/g, '...').replace(/[^\x00-\xFF]/g, '?');

function paperLayout(layout) {
  const font = { family: 'Helvetica, Arial, sans-serif', size: 22, color: '#222' };
  const axis = { gridcolor: '#e6e6e6', linecolor: '#cccccc', zerolinecolor: '#777', tickfont: font, titlefont: font };
  return {
    ...layout,
    paper_bgcolor: '#ffffff', plot_bgcolor: '#ffffff', font,
    margin: { l: 150, r: 90, t: 40, b: 120 },
    legend: { orientation: 'h', y: -0.2, font },
    xaxis: { ...axis, ...layout.xaxis },
    yaxis: { ...axis, ...layout.yaxis },
  };
}

/**
 * Builds and downloads the PDF. `sheet`: {name, team}; `rendered`: the
 * /api/factsheets/render response; `cfg`: /api/spp/config.
 */
export async function downloadFactsheet({ sheet, rendered, cfg }) {
  const [{ jsPDF }, { default: autoTable }, Plotly] = await Promise.all([
    import('jspdf'), import('jspdf-autotable'), import('plotly.js-dist-min'),
  ]);
  const doc = new jsPDF({ orientation: 'portrait', unit: 'mm', format: 'a4' });
  const W = doc.internal.pageSize.getWidth();
  const H = doc.internal.pageSize.getHeight();
  const M = 12;
  const BOTTOM = H - 14;
  const inner = W - 2 * M;
  let y = 18;

  const room = (needed) => { if (y + needed > BOTTOM) { doc.addPage(); y = 16; } };
  const write = (text, { size, style = 'normal', color = [30, 30, 30], gap = 1.2 }) => {
    doc.setFont('helvetica', style); doc.setFontSize(size); doc.setTextColor(...color);
    const lines = doc.splitTextToSize(latin1(text), inner);
    const step = size * 0.42;
    lines.forEach((line) => { room(step); doc.text(line, M, y); y += step; });
    y += gap;
  };

  // ---- Masthead -------------------------------------------------------------
  write(sheet.name || 'Factsheet', { size: 17, style: 'bold', gap: 0.6 });
  write([sheet.team, `Fund ${rendered.fund}`, rendered.house,
    rendered.control ? `Control date ${fDate(rendered.control)}` : null].filter(Boolean).join(' · '),
  { size: 9, color: GRAY, gap: 1 });
  doc.setDrawColor(208, 43, 31); doc.setLineWidth(0.6); doc.line(M, y, W - M, y);
  y += 6;

  // ---- Blocks ---------------------------------------------------------------
  for (const b of rendered.blocks) {
    if (b.kind === 'heading') {
      room(16);
      y += 2;
      write(b.text, { size: 13, style: 'bold', gap: 0.4 });
      doc.setDrawColor(210); doc.setLineWidth(0.2); doc.line(M, y, W - M, y);
      y += 4;
      continue;
    }
    // Title, subtitle and the start of the content stay on one page.
    room(b.kind === 'chart' ? inner * CHART_H / CHART_W + 16 : 26);
    write(b.title, { size: 10.5, style: 'bold', gap: 0.2 });
    if (b.subtitle) write(b.subtitle, { size: 7.5, color: GRAY, gap: 0.6 });

    if (b.kind === 'error') {
      write(b.error, { size: 8.5, color: RED });
    } else if (b.kind === 'text') {
      write(b.text, { size: 9.5, gap: 1.5 });
    } else if (b.kind === 'stats') {
      autoTable(doc, {
        startY: y, margin: { left: M, right: M }, theme: 'plain',
        body: [b.items.map((it) => latin1(it.label)), b.items.map((it) => latin1(it.value))],
        styles: { font: 'helvetica', halign: 'left', cellPadding: { top: 0.6, bottom: 0.6, left: 0, right: 2 } },
        didParseCell: (d) => {
          if (d.row.index === 0) { d.cell.styles.fontSize = 7; d.cell.styles.textColor = GRAY; return; }
          d.cell.styles.fontSize = 12; d.cell.styles.fontStyle = 'bold';
          const tone = b.items[d.column.index]?.tone;
          d.cell.styles.textColor = tone === 'pos' ? GREEN : tone === 'neg' ? RED : [30, 30, 30];
        },
      });
      y = doc.lastAutoTable.finalY + 4;
    } else if (b.kind === 'table') {
      const wide = b.columns.length > 12;
      autoTable(doc, {
        startY: y, margin: { left: M, right: M, bottom: 16 }, theme: 'grid',
        head: [b.columns.map((c) => latin1(c.label))],
        body: b.rows.map((r) => r.cells.map(latin1)),
        styles: { font: 'helvetica', fontSize: wide ? 5.6 : 8, cellPadding: wide ? 0.8 : 1.3, halign: 'right',
          lineColor: [225, 225, 225], lineWidth: 0.2, textColor: [40, 40, 40], overflow: wide ? 'visible' : 'linebreak' },
        headStyles: { fillColor: [240, 240, 240], textColor: [60, 60, 60], fontStyle: 'bold' },
        columnStyles: Object.fromEntries(b.columns.map((c, i) => [i,
          c.align === 'left' ? { halign: 'left', ...(wide && i === 0 ? { cellWidth: 26 } : {}) } : {}])),
        didParseCell: (d) => {
          if (d.section !== 'body') return;
          const r = b.rows[d.row.index];
          if (r.bold) { d.cell.styles.fontStyle = 'bold'; d.cell.styles.fillColor = HOUSE_SHADE; }
          const tone = r.tones?.[d.column.index];
          if (tone === 'pos') d.cell.styles.textColor = GREEN;
          else if (tone === 'neg') d.cell.styles.textColor = RED;
        },
      });
      y = doc.lastAutoTable.finalY + 4;
    } else if (b.kind === 'chart') {
      const { data, layout } = plotOf(b, { cfg, paper: true });
      const img = await Plotly.toImage({ data, layout: paperLayout(layout) },
        { format: 'png', width: CHART_W, height: CHART_H, scale: 1.2 });
      const h = inner * CHART_H / CHART_W;
      // 'FAST' = Flate: jsPDF stores the PNG uncompressed unless asked.
      doc.addImage(img, 'PNG', M, y, inner, h, undefined, 'FAST');
      y += h + 1;
    }
    if (b.note && b.kind !== 'error') write(b.note, { size: 7, color: GRAY, gap: 0.5 });
    y += 4;
  }

  // ---- Footer on every page -------------------------------------------------
  const pages = doc.getNumberOfPages();
  const today = new Date();
  const stamp = `${String(today.getDate()).padStart(2, '0')}/${String(today.getMonth() + 1).padStart(2, '0')}/${today.getFullYear()}`;
  for (let p = 1; p <= pages; p += 1) {
    doc.setPage(p);
    doc.setFont('helvetica', 'normal'); doc.setFontSize(7); doc.setTextColor(...GRAY);
    doc.text(latin1(`${sheet.name || 'Factsheet'} · generated ${stamp} from Profuturo Analytics`), M, H - 7);
    doc.text(`${p} / ${pages}`, W - M, H - 7, { align: 'right' });
  }

  const safe = (sheet.name || 'Factsheet').replace(/[\\/:*?"<>|]+/g, ' ').trim();
  const date = rendered.control ? ` ${fDate(rendered.control).replace(/\//g, '-')}` : '';
  doc.save(`${safe}${date}.pdf`);
  return { pages };
}
