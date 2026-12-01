# tests/web/test_formats.py
# ---------------------------------------------------------------
# The help window of the SPP historical uploads draws the sheet. The
# drawing must be the layout the reader takes: a row of fund types
# whose spans cover the AFP row under it, then dates with one value
# per AFP column. No database needed.
# ---------------------------------------------------------------

import pytest

from web.api.services import formats


@pytest.mark.parametrize("key", ["valor_cuota_history", "aum_history"])
def test_history_formats_carry_a_drawn_sheet(key):
    fmt = formats.describe(key)
    rows = fmt["sheet"]["rows"]
    width = sum(c["span"] for c in rows[0])
    assert all(sum(c["span"] for c in row) == width for row in rows)
    groups = next(r for r in rows if any(c["kind"] == "group" for c in r))
    names = rows[rows.index(groups) + 1]
    assert sum(c["span"] for c in groups if c["kind"] == "group") == \
        sum(1 for c in names if c["kind"] == "afp")
    dated = [r for r in rows if r[0]["kind"] == "date"]
    assert dated and all(c["text"] for c in dated[0])
    assert fmt["notes"]


def test_only_the_aum_history_offers_a_template():
    assert formats.describe("valor_cuota_history")["template"] is None
    assert "metric=fondo" in formats.describe("aum_history")["template"]
