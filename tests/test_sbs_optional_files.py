# tests/test_sbs_optional_files.py
# The SBS derivatives file is a legacy-mode file (share folder Forwards)
# that nothing reads. Being optional it must never hold the ingestion
# gate, never reopen or fail a day of a range, and be asked for once; and
# a file the portal names for another day must never be stored under the
# day asked for.
from datetime import date
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

DAY = date(2026, 11, 11)
NEXT = date(2026, 11, 12)


def _write(root: Path, day: date, registry: dict, optional: bool):
    """The files of one day on disk: the required ones, or the optional."""
    from src.scrapers.sbs import _file_name
    for cfg in registry.values():
        if bool(cfg.get("optional")) == optional:
            (root / cfg["folder"]).mkdir(parents=True, exist_ok=True)
            (root / cfg["folder"] / _file_name(day, cfg)).write_text("x")


def test_derivados_is_a_legacy_file_in_the_forwards_folder():
    from src.scrapers.sbs import SBS_FILES, SBS_FILES_LEGACY, _file_name, optional_file_types
    assert "derivados" not in SBS_FILES
    assert optional_file_types() == set()                 # what the scheduled job downloads
    cfg = SBS_FILES_LEGACY["derivados"]
    assert optional_file_types(SBS_FILES_LEGACY) == {"derivados"}
    assert cfg["folder"] == "Forwards" and cfg["mode"] == "form"
    assert _file_name(DAY, cfg) == "20261111.xlsx"        # no postfix
    assert _file_name(DAY, SBS_FILES_LEGACY["tipo_cambio"]) == "20261111 TC.xls"


def test_the_ingestion_gate_does_not_wait_for_an_optional_file(tmp_path: Path):
    from src.scrapers.sbs import SBS_FILES_LEGACY, all_files_present
    _write(tmp_path, DAY, SBS_FILES_LEGACY, optional=False)
    assert all_files_present(DAY, raw_dir=tmp_path, sbs_files=SBS_FILES_LEGACY)
    # acquire_sbs.py does ask for it, so the browser still opens.
    assert not all_files_present(DAY, raw_dir=tmp_path, sbs_files=SBS_FILES_LEGACY,
                                 include_optional=True)

    _write(tmp_path, DAY, SBS_FILES_LEGACY, optional=True)
    assert (tmp_path / "Forwards" / "20261111.xlsx").exists()
    assert all_files_present(DAY, raw_dir=tmp_path, sbs_files=SBS_FILES_LEGACY,
                             include_optional=True)


def test_a_required_file_still_holds_the_gate(tmp_path: Path):
    from src.scrapers.sbs import SBS_FILES_LEGACY, all_files_present
    _write(tmp_path, DAY, SBS_FILES_LEGACY, optional=False)
    (tmp_path / "TC" / "20261111 TC.xls").unlink()
    assert not all_files_present(DAY, raw_dir=tmp_path, sbs_files=SBS_FILES_LEGACY)


def test_a_range_does_not_reopen_a_day_for_an_optional_file(tmp_path: Path):
    from src.scrapers.sbs import SBS_FILES_LEGACY, _diff_against_raw
    _write(tmp_path, DAY, SBS_FILES_LEGACY, optional=False)       # complete but for derivados
    _write(tmp_path, NEXT, SBS_FILES_LEGACY, optional=False)
    (tmp_path / "TC" / "20261112 TC.xls").unlink()                # lacks a required file

    assert _diff_against_raw([DAY, NEXT], SBS_FILES_LEGACY, tmp_path) == [NEXT]

    # Asked for alone, the optional file is what the range is for.
    only = {"derivados": SBS_FILES_LEGACY["derivados"]}
    assert _diff_against_raw([DAY, NEXT], only, tmp_path) == [DAY, NEXT]
    _write(tmp_path, DAY, SBS_FILES_LEGACY, optional=True)
    assert _diff_against_raw([DAY, NEXT], only, tmp_path) == [NEXT]


def test_a_failed_optional_file_does_not_fail_the_day():
    from src.scrapers.sbs import SBS_FILES_LEGACY, _day_outcome, _optional_failures
    ok = {name: "ok" for name in SBS_FILES_LEGACY}
    assert _day_outcome(ok, SBS_FILES_LEGACY) == "succeeded"

    missed = {**ok, "derivados": "failed"}
    assert _optional_failures(missed, SBS_FILES_LEGACY) == ["derivados"]
    assert _day_outcome(missed, SBS_FILES_LEGACY) == "succeeded"

    # On disk already but for the optional file, which did not come down.
    assert _day_outcome({**{name: "skipped" for name in ok}, "derivados": "failed"},
                        SBS_FILES_LEGACY) == "skipped"
    # A required file still fails it.
    broken = {**ok, "tipo_cambio": "failed"}
    assert _optional_failures(broken, SBS_FILES_LEGACY) == []
    assert _day_outcome(broken, SBS_FILES_LEGACY) == "failed"


def test_an_optional_file_gets_one_attempt(tmp_path: Path, monkeypatch):
    import src.scrapers.sbs as sbs
    calls = {"form": 0, "report": 0}

    def form(driver, **kwargs):
        calls["form"] += 1
        return False

    def report(driver, **kwargs):
        calls["report"] += 1
        return False

    monkeypatch.setattr(sbs, "_download_form_file", form)
    monkeypatch.setattr(sbs, "_download_file", report)
    monkeypatch.setattr(sbs.time, "sleep", lambda seconds: None)
    files = {name: sbs.SBS_FILES_LEGACY[name] for name in ("tipo_cambio", "derivados")}

    out = sbs._download_day(None, run_date=DAY, files_to_download=files, max_retries=4,
                            retry_delay=0, raw_dir=tmp_path)

    assert out == {"tipo_cambio": "failed", "derivados": "failed"}
    assert calls == {"form": 1, "report": 4}


def test_find_latest_file_keeps_xls_and_xlsx_apart(tmp_path: Path):
    from src.scrapers.sbs import find_latest_file
    (tmp_path / "Forwards").mkdir()
    (tmp_path / "Forwards" / "20261111.xlsx").write_text("x")
    assert find_latest_file("Forwards", DAY, tmp_path) is None
    assert find_latest_file("Forwards", DAY, tmp_path, ext=".xlsx").name == "20261111.xlsx"


def test_a_file_named_for_another_day_is_not_the_day_asked_for():
    from src.scrapers.sbs import _names_date
    assert _names_date("Derivados_PR00_11112026.xlsx", DAY)
    assert not _names_date("Derivados_PR00_30112026.xlsx", DAY)
    assert not _names_date("excel.xlsx", DAY)
