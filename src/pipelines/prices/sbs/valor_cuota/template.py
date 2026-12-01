# src/pipelines/prices/sbs/valor_cuota/template.py
# ---------------------------------------------------------------
# The layout of a historical Excel, said ONCE as a grid of cells and
# used twice: the dashboard draws it in the help window of the upload,
# and the AUM template is that same grid written to an .xlsx. Drawing
# and template cannot drift apart, and both follow config/afps.yaml:
# an AFP added there shows in the picture and in the file.
#
# The layout is the one extract.parse_history reads: a row with the
# fund types (merged over their AFPs), the AFP names under it, the
# dates down column A. The unit value file is the SBS's own, so its
# grid is only a picture; the AUM file is ours and has a template.
# ---------------------------------------------------------------

import datetime as dt
import io

from src.pipelines.prices.sbs.valor_cuota import afps
from src.pipelines.prices.sbs.valor_cuota.extract import (
    HISTORY_METRICS, HISTORY_SHEET)

# Sheet name, title row, and one example value per fund type (the
# following AFPs and days step away from it so the cells differ).
_SPEC = {
    "valor_cuota": {
        "sheet": HISTORY_SHEET,
        "title": "Valor Cuota Diario de los Fondos de Pensiones (SBS title rows)",
        "first": {0: 15.8712345, 1: 39.4521876, 2: 277.4013562, 3: 68.2145937},
        "step": 0.0131, "day_step": 1.0004, "decimals": 7,
    },
    "fondo": {
        "sheet": "AUM",
        "title": "AUM by fund, in soles (S/) - title rows are free text",
        "first": {0: 287093020.88, 1: 1759332722.66, 2: 13905019812.17, 3: 5881023530.90},
        "step": 0.37, "day_step": 1.0011, "decimals": 2,
    },
}
_EXAMPLE_DAYS = [dt.date(2026, 11, 24), dt.date(2026, 11, 25), dt.date(2026, 11, 26)]


def _blocks() -> list[tuple[int, list[str]]]:
    """(fund type, names of the AFPs that operate it), in registry order."""
    out = []
    for fund in afps.funds():
        names = [a["name"] for a in afps.afps() if afps.operates(a["key"], fund)]
        if names:
            out.append((fund, names))
    return out


def history_layout(metric: str) -> dict:
    """
    The grid of the historical Excel of `metric`. Each cell is
    {"v": value, "kind": ..., "span": n}; kinds: title, blank, corner,
    group, afp, date, value. Values keep their type (date, float) so the
    template writes them as such; the drawing formats them.
    """
    if metric not in HISTORY_METRICS:
        raise KeyError(metric)
    spec = _SPEC[metric]
    blocks = _blocks()
    width = 1 + sum(len(names) for _, names in blocks)

    groups = [{"v": None, "kind": "corner", "span": 1}]
    names_row = [{"v": "Fecha", "kind": "corner", "span": 1}]
    for fund, names in blocks:
        groups.append({"v": f"Fondo Tipo {fund}", "kind": "group", "span": len(names)})
        names_row += [{"v": n, "kind": "afp", "span": 1} for n in names]

    rows = [
        [{"v": spec["title"], "kind": "title", "span": width}],
        [{"v": None, "kind": "blank", "span": width}],
        groups,
        names_row,
    ]
    for d, day in enumerate(_EXAMPLE_DAYS):
        row = [{"v": day, "kind": "date", "span": 1}]
        for fund, names in blocks:
            for i in range(len(names)):
                value = (spec["first"].get(fund, 100.0)
                         * (1 + spec["step"] * i) * spec["day_step"] ** d)
                row.append({"v": round(value, spec["decimals"]),
                            "kind": "value", "span": 1})
        rows.append(row)
    return {"sheet": spec["sheet"], "decimals": spec["decimals"], "rows": rows}


def history_template(metric: str) -> bytes:
    """The layout as an .xlsx to fill in: same cells, merged groups, the
    example rows in place (replace them with the real ones)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    layout = history_layout(metric)
    wb = Workbook()
    ws = wb.active
    ws.title = layout["sheet"]
    bold = Font(bold=True)
    number_format = "#,##0." + "0" * layout["decimals"]
    for r, row in enumerate(layout["rows"], start=1):
        c = 1
        for cell in row:
            target = ws.cell(row=r, column=c, value=cell["v"])
            if cell["kind"] in ("group", "afp", "corner", "title"):
                target.font = bold
            if cell["kind"] == "group":
                target.alignment = Alignment(horizontal="center")
                if cell["span"] > 1:
                    ws.merge_cells(start_row=r, start_column=c,
                                   end_row=r, end_column=c + cell["span"] - 1)
            if cell["kind"] == "date":
                target.number_format = "DD/MM/YYYY"
            if cell["kind"] == "value":
                target.number_format = number_format
            c += cell["span"]
    ws.column_dimensions["A"].width = 13
    for c in range(2, ws.max_column + 1):
        ws.column_dimensions[get_column_letter(c)].width = 20
    ws.freeze_panes = "B5"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
