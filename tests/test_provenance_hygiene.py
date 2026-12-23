"""Provenance completeness, regulatory-statement integrity, README rendering and repository hygiene."""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess

import openpyxl
import pytest

from cbsk import docs, pipeline
from cbsk.io import DOCS, RESULTS, ROOT, load_yaml
from cbsk.reference import LABELS

METHODS = {"html", "pdf", "ezhs", "image", "manual"}


def _committed():
    return {n: json.loads((RESULTS / n / "results.json").read_text(encoding="utf-8")) for n in pipeline.TEMPLATES_ORDER}


def test_sources_have_url_and_access_date(ref):
    for sid, s in ref.sources.items():
        assert s["url"].startswith("https://"), sid
        assert str(s["accessed"]) == "2026-11-15", sid
        assert s["kind"] in {"official", "intergovernmental", "index", "data", "secondary"}, sid


def test_statements_are_well_formed(ref):
    for sid, st in ref.statements.items():
        assert st["status"] in {"verified", "corrected", "not_verified"}, sid
        assert st["en"].strip() and st["zh"].strip(), sid
        assert st["check"]["method"] in METHODS, sid
        for s in st["sources"]:
            assert s in ref.sources, (sid, s)
        if st["status"] in ("verified", "corrected"):
            assert st["sources"], f"{sid}: a verified statement needs a source"
            assert all(ref.sources[s]["kind"] != "secondary" for s in st["sources"][:1]), \
                f"{sid}: the first source of a verified statement must not be secondary"
        if st["check"]["method"] in ("html", "pdf"):
            assert st["check"]["phrase"], sid
            assert st["check"]["source"] in st["sources"], sid


def test_every_parameter_is_labelled_and_real_ones_are_sourced(ref):
    for name, res in _committed().items():
        for p in res["provenance"] + [dict(a, note=a.get("desc_en", "")) for a in res["assumptions"]]:
            assert p["label"] in LABELS, (name, p["id"])
            if p["label"] == "REAL":
                assert p["sources"], (name, p["id"])
                for s in p["sources"]:
                    assert s in ref.sources, (name, p["id"], s)


def test_unverified_statements_never_back_a_real_rate(ref):
    for name, res in _committed().items():
        for a in res["assumptions"]:
            for sid in [x for x in str(a.get("statement") or "").split(",") if x]:
                if ref.statements[sid]["status"] == "not_verified":
                    assert a["label"] != "REAL", (name, a["id"], sid)


def test_flags_cite_existing_statements(ref):
    for name, res in _committed().items():
        for sid in res["statements_used"]:
            assert sid in ref.statements, (name, sid)
        for ln in res["lanes"]:
            for f in ln["lane_flags"] + [f for o in ln["options"] for f in o["flags"]]:
                for sid in f["statements"]:
                    assert sid in ref.statements, (name, f["id"], sid)
                if f["verified"] is True:     # a "verified" finding must rest on verified statements only
                    assert f["statements"], (name, f["id"])
                    assert all(ref.statements[s]["status"] in ("verified", "corrected") for s in f["statements"]), (name, f["id"])
                if f["verified"] is None:     # operational finding, no regulatory claim
                    assert f["statements"] == [], (name, f["id"])


def test_provenance_doc_lists_every_parameter():
    text = (DOCS / "data_provenance.md").read_text(encoding="utf-8")
    for name, res in _committed().items():
        for p in res["provenance"] + res["assumptions"]:
            assert f"`{p['id']}`" in text, (name, p["id"])


def test_regulatory_check_doc_lists_every_statement(ref):
    text = (DOCS / "regulatory_check.md").read_text(encoding="utf-8")
    for sid in ref.statements:
        assert f"`{sid}`" in text


def test_readme_is_rendered_from_results(ref):
    mut_path = DOCS / "mutation_report.json"
    mutation = json.loads(mut_path.read_text(encoding="utf-8")) if mut_path.exists() else None
    values = docs.readme_values(_committed(), ref.statements, mutation)
    expected = docs.render_template((DOCS / "README.template.md").read_text(encoding="utf-8"), values)
    assert (ROOT / "README.md").read_text(encoding="utf-8") == expected + ("" if expected.endswith("\n") else "\n")


def _tracked_text_files():
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    return [ROOT / p for p in out if not p.endswith((".xlsx", ".pdf", ".png"))]


def test_text_files_use_lf_line_endings():
    files = _tracked_text_files()
    assert files, "git ls-files returned nothing"
    bad = [str(p.relative_to(ROOT)) for p in files if p.exists() and b"\r\n" in p.read_bytes()]
    assert bad == []


# The freight and handling rates are illustrative, so no real carrier or forwarder may stand next to them.
CARRIERS_AND_FORWARDERS = [r"\bMaersk\b", r"\bMSC\b", r"\bCOSCO\b", r"\bOOCL\b", r"\bEvergreen\b", r"\bHapag", r"\bDHL\b",
                           r"\bFedEx\b", r"\bUPS\b", r"\bKuehne", r"\bSchenker\b", r"\bDSV\b", r"\bCEVA\b",
                           r"\bCMA CGM\b", r"\bNinja ?Van\b", r"\bKTMB\b"]


def test_no_real_carrier_or_forwarder_is_named():
    hits = []
    for p in _tracked_text_files():
        if not p.exists() or p.name == "test_provenance_hygiene.py":
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        for pat in CARRIERS_AND_FORWARDERS:
            if re.search(pat, text):
                hits.append((str(p.relative_to(ROOT)), pat))
    assert hits == []


LOCAL_PATH = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/]+(?![\\/])[A-Za-z_]|(?<![\w.])/(?:[a-z]/Users|mnt/[a-z]|home|Users)/", re.IGNORECASE)


def test_local_path_pattern():
    for bad in (r"D:\\ProgramData\\x", r"C:\Users\x", "C:/Users/x", "/c/Users/x", "/home/x/y", "/mnt/d/x"):
        assert LOCAL_PATH.search(bad), bad
    for good in ("https://example.org/home/a", "file: a", "3:4", "ratio D: x"):
        assert not LOCAL_PATH.search(good), good


def test_no_local_machine_paths():
    hits = [(str(p.relative_to(ROOT)), m.group(0)) for p in _tracked_text_files()
            if p.exists() and p.name != "test_provenance_hygiene.py"
            for m in [LOCAL_PATH.search(p.read_text(encoding="utf-8", errors="replace"))] if m]
    assert hits == []


def _load_recheck_script():
    spec = importlib.util.spec_from_file_location("recheck", ROOT / "scripts" / "check_regulatory_sources.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_recheck_script_fails_without_touching_the_log_when_sources_are_unreachable(monkeypatch):
    mod = _load_recheck_script()

    def offline(*_):
        raise OSError("offline")
    monkeypatch.setattr(mod, "fetch", offline)
    monkeypatch.setattr(mod, "check_ezhs", offline)
    log = DOCS / "regulatory_check_log.json"
    before = log.read_bytes()
    assert mod.main() == 1
    assert log.read_bytes() == before


def test_local_stock_days_are_explained_where_they_are_shown():
    res = _committed()["consumer_ecom_sea"]
    p90 = [o["quantities"]["replenishment_p90_days"] for ln in res["lanes"] for o in ln["options"]
           if o["mode"] == "ocean_bulk_local"]
    span = f"{min(p90):.0f}-{max(p90):.0f} days"
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
    en = (RESULTS / "consumer_ecom_sea" / "proposal_en.md").read_text(encoding="utf-8")
    zh = (RESULTS / "consumer_ecom_sea" / "proposal_zh.md").read_text(encoding="utf-8")
    assert f"(P90 {span}) is not in the table" in readme
    assert f"(P90 {span} across the lanes) is not included" in en
    assert f"{min(p90):.0f}–{max(p90):.0f} 天），未模拟缺货" in zh
    assert "door-to-door days (local-stock options: from the local warehouse, see section 1)" in en
    assert "门到门天数（备货方案从当地仓库起算" in zh
    summary = openpyxl.load_workbook(RESULTS / "consumer_ecom_sea" / "quotation.xlsx")["Summary"]
    assert f"Replenishment (P90 {span}) is not included" in str(summary["A5"].value)


def test_acfta_saving_is_never_shown_without_its_caveat():
    en = (RESULTS / "automotive_ckd_cn_my" / "proposal_en.md").read_text(encoding="utf-8")
    zh = (RESULTS / "automotive_ckd_cn_my" / "proposal_zh.md").read_text(encoding="utf-8")
    first_screen = (ROOT / "README.md").read_text(encoding="utf-8").split("## The three templates")[0]
    assert "ACFTA cuts annual duty" in en and "confirm the rates before relying on this saving" in en
    assert "适用 ACFTA 后年度关税" in zh and "须重新确认税率" in zh
    assert "ACFTA origin cuts" in first_screen and "may have changed in 2026 (not verified)" in " ".join(first_screen.split())


def test_licence_and_customers():
    lic = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in lic and "Copyright (c) 2026 Wenjie Luo (LUOaini1213)" in lic
    for name in pipeline.TEMPLATES_ORDER:
        rfq = load_yaml(ROOT / "templates" / name / "rfq.yaml")
        assert rfq["customer"] == "Customer A (fictional)"
