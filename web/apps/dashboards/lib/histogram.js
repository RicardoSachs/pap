// web/apps/dashboards/lib/histogram.js
// ---------------------------------------------------------------------------
// OURS. One set of bins for histograms drawn over each other (the alpha
// distribution against several references, in Benchmarks and in Factsheets):
// left to itself Plotly bins each trace on its own range, and bars of
// different widths cannot be read against each other.
// ---------------------------------------------------------------------------

/**
 * `series`: the value lists of the histograms of one chart. Returns the
 * Plotly trace fields that put them all on `count` equal bins over their
 * common range; the last edge sits a hair past the largest value so that it
 * falls inside a bin. Without a range (no values, or all the same) Plotly
 * keeps its own binning.
 */
export function sharedBins(series, count = 30) {
  let lo = Infinity; let hi = -Infinity;
  (series || []).forEach((values) => (values || []).forEach((v) => {
    if (v != null) { if (v < lo) lo = v; if (v > hi) hi = v; }
  }));
  const size = (hi - lo) / count;
  return size > 0 && Number.isFinite(size)
    ? { autobinx: false, xbins: { start: lo, end: lo + size * (count + 0.001), size } }
    : { nbinsx: count };
}
