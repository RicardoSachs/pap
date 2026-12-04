// web/apps/dashboards/components/AssetPicker.js
// ---------------------------------------------------------------------------
// OURS. Typeahead picker of the Risk calculator, same look and keys as the
// Price Viewer's SecuritySearch, over two sources in one list:
//
//   1. the lines the fund holds (`held`, filtered in the browser, shown with
//      their weight, largest first)
//   2. every other security, from /api/securities?search= (debounced), so a
//      name the fund does not hold can be traded too. Shown only when typed.
//
// Props:
//   held      [{ key, name, procode, w_port, group?, pinned? }] lines of the
//             fund; `group` is the section heading (default "In the fund"),
//             `pinned` lines go first whatever their weight
//   value     { key, name } | null
//   onSelect  called with { key, name }, or null when cleared
//   label     heading of the field (default "Asset")
//   heldOnly  no server search: only `held` can be picked. The field then
//             always names a selection: typing does not deselect, and text
//             left unpicked snaps back to the selection on leaving the box
//
// The key of a security is its entity_id as text, the same key the tracking
// error rows use, which is how a search result already held is recognised.
// ---------------------------------------------------------------------------
'use client';

import { useEffect, useMemo, useRef, useState } from 'react';
import { apiGet, pct } from '../lib/api';

const LIMIT = 50;
const SECTION = { padding: '6px 12px 2px', fontSize: 10, textTransform: 'uppercase', letterSpacing: '0.08em', color: 'var(--text-muted)' };

function highlight(text, term) {
  const i = term ? text.toLowerCase().indexOf(term.toLowerCase()) : -1;
  if (i < 0) return text;
  return <>{text.slice(0, i)}<span className="combo-hl">{text.slice(i, i + term.length)}</span>{text.slice(i + term.length)}</>;
}

export default function AssetPicker({ held, value, onSelect, label = 'Asset', heldOnly = false }) {
  const [query, setQuery] = useState('');
  const [found, setFound] = useState([]);      // /api/securities matches for `query`
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const boxRef = useRef(null);
  const debounce = useRef(null);

  // show the selection picked elsewhere (a click in the detail table)
  useEffect(() => { if (value) setQuery(value.name); }, [value]);

  useEffect(() => {
    const onDoc = (e) => { if (boxRef.current && !boxRef.current.contains(e.target)) setOpen(false); };
    document.addEventListener('mousedown', onDoc);
    return () => document.removeEventListener('mousedown', onDoc);
  }, []);

  // while the input shows the selection untouched, list everything
  const term = value && query === value.name ? '' : query.trim();

  const items = useMemo(() => {
    const t = term.toLowerCase();
    const mine = held
      .filter((h) => !t || h.name.toLowerCase().includes(t) || (h.procode || '').toLowerCase().includes(t))
      .sort((a, b) => (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0) || Math.abs(b.w_port) - Math.abs(a.w_port))
      .slice(0, LIMIT)
      .map((h) => ({ key: h.key, name: h.name, sub: h.procode, weight: h.w_port, group: h.group || 'In the fund' }));
    const heldKeys = new Set(held.map((h) => h.key));
    const others = (t && !heldOnly ? found : [])
      .filter((s) => !heldKeys.has(String(s.entity_id)))
      .map((s) => ({ key: String(s.entity_id), name: s.ticker || s.display_name,
        sub: [s.ticker ? s.display_name : null, s.isin].filter(Boolean).join(' · '), group: 'Not held' }));
    return [...mine, ...others];
  }, [held, found, term, heldOnly]);

  function onChange(e) {
    const q = e.target.value;
    setQuery(q); setOpen(true); setActive(0);
    if (heldOnly) return;
    if (value) onSelect(null);     // edited text no longer names the selection
    clearTimeout(debounce.current);
    const t = q.trim();
    if (!t) { setFound([]); return; }
    debounce.current = setTimeout(() => {
      apiGet(`/api/securities?search=${encodeURIComponent(t)}&limit=${LIMIT}`).then(setFound).catch(() => {});
    }, 250);
  }

  function choose(it) {
    onSelect({ key: it.key, name: it.name });
    setQuery(it.name);
    setOpen(false);
  }

  function onKeyDown(e) {
    if (!open && (e.key === 'ArrowDown' || e.key === 'Enter')) { setOpen(true); return; }
    if (e.key === 'ArrowDown') { e.preventDefault(); setActive((i) => Math.min(i + 1, items.length - 1)); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive((i) => Math.max(i - 1, 0)); }
    else if (e.key === 'Enter') { e.preventDefault(); if (items[active]) choose(items[active]); }
    else if (e.key === 'Escape') { setOpen(false); }
  }

  return (
    <div className="field" ref={boxRef}>
      <span className="combo-label">{label}</span>
      <div className="combo">
        <input type="text" className="combo-field" value={query} autoComplete="off"
          placeholder={heldOnly ? 'Cash line or holding...' : 'Holding, ticker, name or ISIN...'} aria-label={`${label} search`}
          onBlur={() => { if (heldOnly && value) setQuery(value.name); }}
          onChange={onChange} onKeyDown={onKeyDown}
          onFocus={(e) => { e.target.select(); setOpen(true); }} />
        {(value || query) && (
          <button type="button" className="combo-clear" title="Clear" aria-label="Clear selection"
            onClick={() => { setQuery(''); setFound([]); onSelect(null); }}>×</button>
        )}
        {open && (
          <div className="combo-results">
            {!items.length && <div className="combo-empty">Nothing held or registered matches this search</div>}
            {items.map((it, i) => (
              <div key={it.key}>
                {it.group !== items[i - 1]?.group && <div style={SECTION}>{it.group}</div>}
                <div className={`combo-item ${i === active ? 'active' : ''}`}
                  onMouseEnter={() => setActive(i)}
                  onMouseDown={(e) => { e.preventDefault(); choose(it); }}>
                  <div className="combo-line1" style={{ display: 'flex', justifyContent: 'space-between', gap: 12 }}>
                    <span>{highlight(it.name, term)}</span>
                    {it.weight != null && <span className="combo-meta">{pct(it.weight)}</span>}
                  </div>
                  {it.sub && <div className="combo-isin">{highlight(it.sub, term)}</div>}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
