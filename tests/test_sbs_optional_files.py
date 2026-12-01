# tests/test_sbs_optional_files.py
# The SBS derivatives file is downloaded next to the others but nothing
# reads it: it must never hold the ingestion gate, and a file the portal
# names for another day must never be stored under the day asked for.
from datetime import date
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

DAY = date(2026, 11, 11)


def _required_files(root: Path):
    from src.scrapers.sbs import SBS_FILES, _file_name
    for cfg in SBS_FILES.values():
        if not cfg.get("optional"):
            (root / cfg["folder"]).mkdir(parents=True, exist_ok=True)
            (root / cfg["folder"] / _file_name(DAY, cfg)).write_text("x")


def test_derivados_is_registered_as_an_optional_xlsx():
    from src.scrapers.sbs import SBS_FILES, _file_name, optional_file_types
    cfg = SBS_FILES["derivados"]
    assert optional_file_types() == {"derivados"}
    assert _file_name(DAY, cfg) == "20261111.xlsx"
    assert _file_name(DAY, SBS_FILES["tipo_cambio"]) == "20261111.xls"


def test_the_ingestion_gate_does_not_wait_for_an_optional_file(tmp_path: Path):
    from src.scrapers.sbs import all_files_present
    _required_files(tmp_path)
    assert all_files_present(DAY, raw_dir=tmp_path)
    # The acquisition does ask for it, so the browser still opens.
    assert not all_files_present(DAY, raw_dir=tmp_path, include_optional=True)

    (tmp_path / "derivados").mkdir()
    (tmp_path / "derivados" / "20261111.xlsx").write_text("x")
    assert all_files_present(DAY, raw_dir=tmp_path, include_optional=True)


def test_a_required_file_still_holds_the_gate(tmp_path: Path):
    from src.scrapers.sbs import all_files_present
    _required_files(tmp_path)
    (tmp_path / "tc" / "20261111.xls").unlink()
    assert not all_files_present(DAY, raw_dir=tmp_path)


def test_find_latest_file_keeps_xls_and_xlsx_apart(tmp_path: Path):
    from src.scrapers.sbs import find_latest_file
    (tmp_path / "derivados").mkdir()
    (tmp_path / "derivados" / "20261111.xlsx").write_text("x")
    assert find_latest_file("derivados", DAY, tmp_path) is None
    assert find_latest_file("derivados", DAY, tmp_path, ext=".xlsx").name == "20261111.xlsx"


def test_a_file_named_for_another_day_is_not_the_day_asked_for():
    from src.scrapers.sbs import _names_date
    assert _names_date("Derivados_PR00_11112026.xlsx", DAY)
    assert not _names_date("Derivados_PR00_30112026.xlsx", DAY)
    assert not _names_date("excel.xlsx", DAY)
