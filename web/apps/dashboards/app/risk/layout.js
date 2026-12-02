// web/apps/dashboards/app/risk/layout.js
// ---------------------------------------------------------------------------
// Wrapper of the Risk module views. Loads the widgets our dashboards share
// (styles/widgets.css: the background-task log) here and not in globals.css,
// which stays verbatim as it comes from upstream.
// ---------------------------------------------------------------------------
import '../styles/widgets.css';

export default function RiskLayout({ children }) {
  return children;
}
