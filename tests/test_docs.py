"""Document pipeline tests on synthetic pages (no real documents)."""
from decimal import Decimal

import pytest

from app.docs.classify import classify_page, split_document
from app.docs.extract import Line, PageText
from app.docs.fields import extract_fields, find_value, parse_num
from app.docs.mismatch import compare_names, compare_weights, find_mismatches
from app.docs.run import link


def page(rows, n=0, method="ocr"):
    """rows: (text, x0, y0) with fixed-size boxes."""
    return PageText(n, method, 0, 150, [Line(t, (x, y, x + 0.3, y + 0.02), 0.99) for t, x, y in rows])


@pytest.mark.parametrize("raw,val", [
    ("1,656", Decimal("1656")), ("364.7 KGS", Decimal("364.7")), ("5,291.7", Decimal("5291.7")),
    ("2.598.34", Decimal("2598.34")), ("47 CARTONS", Decimal("47")), ("23,175.1 kg", Decimal("23175.1")),
    (None, None),
])
def test_parse_num(raw, val):
    assert parse_num(raw) == val


def test_find_value_out_of_order_ocr():
    # Labels and values in jumbled line order, two columns: geometry decides.
    p = page([("SHIPPER", 0.05, 0.30), ("CONSIGNEE", 0.55, 0.30), ("Gamma Trading Ltd", 0.55, 0.33),
              ("Alpha Exports Co", 0.05, 0.33), ("PACKAGES", 0.05, 0.60), ("47 CARTONS", 0.05, 0.63)])
    assert find_value(p.lines, "SHIPPER", below_only=True) == "Alpha Exports Co"
    assert find_value(p.lines, "CONSIGNEE", below_only=True) == "Gamma Trading Ltd"
    assert find_value(p.lines, "PACKAGES") == "47 CARTONS"


def test_find_value_skewed_and_empty_block():
    # Value starts slightly above the label's bottom (skew) -> still found.
    p = page([("CONSIGNEE", 0.49, 0.141), ("Gamma Sdn Bhd", 0.49, 0.150), ("Lot 1 Jalan X", 0.49, 0.170)])
    assert find_value(p.lines, "CONSIGNEE", below_only=True) == "Gamma Sdn Bhd"
    # Empty consignee block: must not take the value of the next label below.
    p = page([("CONSIGNEE", 0.50, 0.137), ("PORT OF LOADING", 0.50, 0.180), ("Hamburg", 0.50, 0.195)])
    assert find_value(p.lines, "CONSIGNEE", below_only=True) is None


def test_file_name_refs():
    from app.docs.run import _name_refs
    assert _name_refs("K1_IM260002.pdf")["job_no"] == "IM260002"
    assert _name_refs("BL_PLCN26188348.pdf")["bl_no"] == "PLCN26188348"
    assert _name_refs("INV_EI-26-1018.pdf")["invoice_no"] == "EI-26-1018"


def test_classify_and_split_bundle():
    bl = page([("BILL OF LADING", 0.3, 0.05), ("B/L NO.", 0.6, 0.1), ("PLCN26000001", 0.6, 0.13)], 0)
    inv = page([("COMMERCIAL INVOICE", 0.3, 0.05)], 1)
    cont = page([("Description", 0.1, 0.1), ("more lines", 0.1, 0.2)], 2)  # untitled continuation
    pl = page([("PACKING LIST", 0.3, 0.05)], 3)
    segs = split_document([bl, inv, cont, pl])
    assert [s.doc_type for s in segs] == ["BL", "INV", "PL"]
    assert len(segs[1].pages) == 2


def test_classify_tolerates_ocr_noise_and_id_card():
    assert classify_page(page([("BlLL OF LADlNG", 0.3, 0.05)]))[0] == "BL"
    idc = page([("KAD PENGENALAN", 0.1, 0.1), ("MYKAD", 0.1, 0.2), ("900101-14-5678", 0.1, 0.3)])
    assert classify_page(idc)[0] == "ID_CARD"


def test_bl_fields():
    p = page([("BILL OF LADING", 0.3, 0.02), ("B/L NO.", 0.6, 0.08), ("PLCN26000001", 0.6, 0.11),
              ("CONSIGNEE", 0.05, 0.3), ("Gamma Trading Sdn Bhd", 0.05, 0.33),
              ("PACKAGES", 0.05, 0.6), ("47 CARTONS", 0.05, 0.63),
              ("GROSS WEIGHT", 0.55, 0.6), ("1,743.3 KGS", 0.55, 0.63),
              ("CONTAINER/SEAL", 0.05, 0.5), ("KMRU1436089/E794435/40'GP", 0.05, 0.53)])
    f = extract_fields(split_document([p])[0])
    assert f["bl_no"] == "PLCN26000001" and f["consignee"] == "Gamma Trading Sdn Bhd"
    assert f["packages"] == 47 and f["gross_kg"] == Decimal("1743.3")
    assert f["containers"] == ["KMRU1436089"]


@pytest.mark.parametrize("a,b,verdict", [
    ("Gamma Trading Sdn Bhd", "Gamma Trading Sdn Bhd", "same"),
    ("Gamma Trading Sdn. Bhd.", "GAMMA TRADING SDN BHD", "cosmetic"),
    ("Contoh Auto Parts Sdn Bhd", "Contoh Auto Psrts Sdn Bhd", "cosmetic"),   # OCR slip
    ("Gamma Industries Sdn Bhd", "Gamma Sdn Bhd", "mismatch"),                # extra word
    ("Gamma Trading Sdn Bhd", "Delta Trading Sdn Bhd", "mismatch"),
])
def test_compare_names(a, b, verdict):
    assert compare_names(a, b) == verdict


def test_compare_weights_tolerance():
    assert compare_weights(Decimal("1743.3"), Decimal("1743.3")) == "same"
    assert compare_weights(Decimal("1743.3"), Decimal("1744.0")) == "cosmetic"
    assert compare_weights(Decimal("1743.3"), Decimal("1843.3")) == "mismatch"


def test_find_mismatches_import():
    docs = [{"id": 1, "doc_type": "BL", "fields": {"consignee": "Gamma Sdn Bhd", "gross_kg": 100, "packages": 10}},
            {"id": 2, "doc_type": "PL", "fields": {"consignee": "Gamma Sdn. Bhd.", "gross_kg": 150, "total_cartons": 10}},
            {"id": 3, "doc_type": "K1", "fields": {"party": "Gamma Holdings Sdn Bhd", "quantity": 5}},
            {"id": 4, "doc_type": "INV", "fields": {"buyer": "Gamma Sdn Bhd", "total_qty": 5}}]
    mm = find_mismatches("IM1", "IMPORT", docs)
    real = {(m["check"], m["doc_a"], m["doc_b"]) for m in mm if m["verdict"] == "mismatch"}
    assert ("gross_weight", 1, 2) in real
    assert {("party", 1, 3), ("party", 2, 3), ("party", 3, 4)} <= real
    assert not any(m["check"] in ("packages", "quantity") for m in mm)


def _idx():
    return {"jobs": {"IM260001", "IM260002"}, "bl": {"PLCN26000001": {"IM260001"}},
            "cntr": {"KMRU1436089": {"IM260001"}, "TZWU7286172": {"IM260002"}},
            "form": {}, "permit": {}, "inv": {"SI-26-1730": {"IM260001"}}}


def test_link_by_bl_and_invoice():
    j, m, conflict, _ = link({"doc_type": "BL", "bl_no": "PLCN26000001", "bl_nos": [], "job_nos": [],
                              "containers": ["KMRU1436089"]}, {}, _idx())
    assert (j, m, conflict) == ("IM260001", "bl_no", False)
    j, m, _, _ = link({"doc_type": "INV", "invoice_no": "SI-26-1730", "bl_nos": [], "job_nos": [],
                       "containers": []}, {}, _idx())
    assert (j, m) == ("IM260001", "invoice_via_pl")


def test_link_conflict_is_flagged_not_hidden():
    j, _, conflict, note = link({"doc_type": "BL", "bl_no": "PLCN26000001", "bl_nos": [], "job_nos": [],
                                 "containers": ["TZWU7286172"]}, {}, _idx())
    assert j == "IM260001" and conflict and "IM260002" in note
