# web/api/services/formats.py
# ---------------------------------------------------------------------------
# Which columns each upload site expects: just enough to draw the help
# window - the headers and one example row.
#
# The column NAMES come from the same constants the reader parses with,
# not from a list written apart. A separate list drifts the first time
# someone touches a reader, and then it lies - worse than being absent,
# because the operator follows it and the file fails for no visible reason.
#
# The only hand-written parts are the example row, which cannot be derived
# from anything, and the notes of the SPP histories. Those files are not a
# flat table of columns - two header rows, a block per fund type - so
# instead of `columns` they carry `sheet`: the grid of cells as it looks in
# Excel, which the window draws, built by the same module that writes the
# template (valor_cuota/template.py). The `notes` say only what a picture
# cannot.
# ---------------------------------------------------------------------------
from __future__ import annotations

import datetime as dt

from src.pipelines.prices.sbs.valor_cuota import template as spp_template
from src.pipelines.tradebook import operaciones as tb


def _column(name: str, required: bool, example=None) -> dict:
    """What the window shows for each column, and nothing more."""
    return {"name": name, "required": required, "example": example}


TRADEBOOK_EXAMPLE = {
    "fecha": "10/09/2026", "fondo": "2", "lado": "compra",
    "instrumento": "PERU 3.55 03/31", "cantidad": "1,000,000", "precio": "98.45",
    "monto": "984,500.00", "moneda": "USD", "contraparte": "BCP",
    "referencia": "OP00123",
    "trader": "R. SACHS", "nota": "", "operador": "M. LOPEZ",
}


def _tradebook(origin: str) -> dict:
    from_traders = origin in tb.ORIGENES_TRADER
    columns = []
    for name in tb._ALIAS:
        if name == "trader" and not from_traders:
            continue
        required = name in tb._OBLIGATORIAS or (name == "trader" and from_traders)
        columns.append(_column(tb.encabezado(name), required, TRADEBOOK_EXAMPLE.get(name)))
    return {
        "title": ("Operaciones · registro del trader" if from_traders
                  else "Operaciones · reporte de FMS"),
        "columns": columns,
        "template": f"/api/tradebook/plantilla?origen={origin}",
    }


def _sheet(metric: str) -> dict:
    """The historical Excel of `metric` as a grid of display cells:
    {"text", "kind", "span"} per cell, dates and numbers already written
    the way Excel shows them."""
    layout = spp_template.history_layout(metric)
    decimals = layout["decimals"]

    def text(cell) -> str:
        v = cell["v"]
        if v is None:
            return ""
        if isinstance(v, dt.date):
            return v.strftime("%d/%m/%Y")
        if isinstance(v, (int, float)):
            return f"{v:,.{decimals}f}"
        return str(v)

    return {
        "name": layout["sheet"],
        "rows": [[{"text": text(c), "kind": c["kind"], "span": c["span"]} for c in row]
                 for row in layout["rows"]],
    }


def _valor_cuota_history() -> dict:
    """The SBS's own Excel: the picture shows what the reader looks for
    in it, and what there is to say about the format is not to touch it."""
    return {
        "title": "Unit value history (the SBS file)",
        "columns": [],
        "sheet": _sheet("valor_cuota"),
        "notes": [
            "Download it with the \"Open the SBS page\" button next to this one, "
            "and choose \"Valores cuota desde Agosto 1993\". Upload it as it "
            "comes: the sheet must keep its name.",
            "Future dates are discarded and reported.",
            "Uploading it loads NOTHING yet: it first shows what would change, "
            "and the load is confirmed afterwards.",
        ],
        "template": None,
    }


def _aum_history() -> dict:
    """A file of ours, laid out like the SBS one so there is a single
    layout to learn: fund types, AFPs under them, dates down column A."""
    return {
        "title": "AUM history (fund size, in soles)",
        "columns": [],
        "sheet": _sheet("fondo"),
        "notes": [
            "Amounts in soles, the whole figure - not thousands or millions. "
            "It is the same unit the daily scrape stores.",
            "The reader takes the first sheet, whatever its name, and finds "
            "the fund-type row within the first 20 rows; the AFP names go "
            "right under it. Rows above are free text.",
            "An AFP or a fund type that is missing is simply not loaded; an "
            "empty cell is left as it is and never deletes.",
            "Future dates are discarded and reported.",
            "Uploading it loads NOTHING yet: it first shows what would change, "
            "and the load is confirmed afterwards.",
        ],
        "template": "/api/spp/history/template?metric=fondo",
    }


FORMATS = {
    "tradebook_traders": lambda: _tradebook("excel"),
    "tradebook_fms": lambda: _tradebook("fms"),
    "valor_cuota_history": _valor_cuota_history,
    "aum_history": _aum_history,
}


def describe(key: str) -> dict:
    """The format of one upload site. Raises KeyError for an unknown key."""
    if key not in FORMATS:
        raise KeyError(key)
    return {"key": key, **FORMATS[key]()}
