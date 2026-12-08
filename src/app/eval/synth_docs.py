"""Held-out document evaluation on SYNTHETIC documents (fictional companies, generated here).

Ground truth is known by construction, so this test is independent of the real exports
the rules were built on. Each set has B/L, invoice, packing list and K1 in the same
layout as the real documents, with either injected REAL mismatches or COSMETIC
differences that must be ignored (SOP-IMP-07 s2.2). Every set is produced twice:
  - text PDFs (one per document)
  - a scanned bundle (B/L + INV + PL in one image-only PDF; noise, blur, JPEG, and some
    pages rotated 90/180/270 or skewed) plus a scanned K1.
Measures: classification + bundle splitting, rotation handling, field accuracy (text vs OCR),
mismatch precision / recall and cosmetic false positives.

Usage: PYTHONPATH=src python -m app.eval.synth_docs [--sets 24]
"""
from __future__ import annotations

import argparse
import json
import random
from decimal import Decimal
from pathlib import Path

import cv2
import numpy as np
import pymupdf

from app.config import PROJECT_ROOT, get_settings
from app.docs.classify import split_document
from app.docs.extract import extract_pdf
from app.docs.fields import extract_fields
from app.docs.mismatch import find_mismatches

OUT = get_settings().data_dir / "eval_synth"
FIRST = ["Alpha", "Bintang", "Cendana", "Delima", "Embun", "Firdaus", "Gemersik", "Halia", "Intan", "Jasa", "Kenari", "Laksa"]
SECOND = ["Trading", "Industries", "Supplies", "Logistik", "Plastik", "Elektrik", "Makanan", "Tekstil"]
GOODS = ["LED lighting modules", "Industrial bearings", "Ceramic floor tiles", "Cotton fabric in rolls"]
PERTURB = [None, None, "party", "gross_weight", "packages", "quantity", "cosmetic_name", "cosmetic_weight", "cosmetic_case"]


def _txt(p: pymupdf.Page, x, y, s, size=10, bold=False):
    p.insert_text((x, y), s, fontsize=size, fontname="hebo" if bold else "helv")


def make_set(i: int, rnd: random.Random) -> dict:
    company = f"{rnd.choice(FIRST)} {rnd.choice(SECOND)} Sdn Bhd"
    shipper = f"{rnd.choice(FIRST)} Export Co., Ltd."
    bl = f"PLCN26{rnd.randint(100000, 999999)}"
    cntr = rnd.choice(["KMRU", "TZWU", "XQZU"]) + f"{rnd.randint(1000000, 9999999)}"
    inv = f"SI-26-{rnd.randint(1000, 9999)}"
    form = f"K1/26/PKL/{rnd.randint(1000000, 9999999)}"
    goods = rnd.choice(GOODS)
    items = [rnd.randint(50, 900) for _ in range(rnd.randint(2, 4))]
    cartons = [max(1, q // rnd.randint(10, 40)) for q in items]
    gross = round(sum(cartons) * rnd.uniform(15, 40), 1)
    p = PERTURB[i % len(PERTURB)]
    truth = {"company": company, "bl_no": bl, "container": cntr, "invoice_no": inv, "form_no": form,
             "packages": sum(cartons), "gross_kg": gross, "total_qty": sum(items), "perturb": p}
    # per-document values (perturbations make one document disagree)
    bl_cons, pl_cons, k1_party, inv_buyer = company, company, company, company
    pl_gross, pl_cartons, k1_qty = gross, sum(cartons), sum(items)
    if p == "party":
        bl_cons = company.replace(" Sdn Bhd", " Holdings Sdn Bhd")
    elif p == "gross_weight":
        pl_gross = round(gross * 1.08, 1)
    elif p == "packages":
        pl_cartons = sum(cartons) + 3
    elif p == "quantity":
        k1_qty = sum(items) + 25
    elif p == "cosmetic_name":
        pl_cons = company.replace("Sdn Bhd", "Sdn. Bhd.")
    elif p == "cosmetic_weight":
        pl_gross = round(gross * 1.003, 1)
    elif p == "cosmetic_case":
        inv_buyer = company.upper()
    truth["expected_real"] = {"party": ["party"], "gross_weight": ["gross_weight"], "packages": ["packages"],
                              "quantity": ["quantity"]}.get(p, [])
    docs = {}
    # B/L
    d = pymupdf.open(); pg = d.new_page(width=595, height=842)
    _txt(pg, 40, 44, "BILL OF LADING", 18, True); _txt(pg, 40, 62, "Pelican Shipping - Non-negotiable copy", 9)
    for x, lab, val in [(40, "B/L NO.", bl), (250, "VESSEL / VOYAGE", "PELICAN BAY V.12E"), (430, "DATE OF ISSUE", "02/11/2026")]:
        _txt(pg, x, 92, lab, 7); _txt(pg, x, 104, val)
    _txt(pg, 40, 122, "SHIPPER", 7); _txt(pg, 40, 134, shipper); _txt(pg, 40, 146, "No. 8 Harbour Road, Busan", 9)
    _txt(pg, 300, 122, "CONSIGNEE", 7); _txt(pg, 300, 134, bl_cons); _txt(pg, 300, 146, "Lot 1, Jalan Ujian 2, Klang", 9)
    _txt(pg, 40, 174, "NOTIFY PARTY", 7); _txt(pg, 40, 186, "Same as consignee")
    _txt(pg, 300, 174, "PORT OF LOADING", 7); _txt(pg, 300, 186, "Busan")
    _txt(pg, 430, 174, "PORT OF DISCHARGE", 7); _txt(pg, 430, 186, "Port Klang")
    _txt(pg, 40, 226, "CONTAINER / SEAL", 7); _txt(pg, 40, 238, f"{cntr} / A123456 / 40'GP")
    _txt(pg, 40, 256, "FREIGHT TERMS", 7); _txt(pg, 40, 268, "PREPAID")
    _txt(pg, 250, 256, "PACKAGES", 7); _txt(pg, 250, 268, f"{sum(cartons)} CARTONS")
    _txt(pg, 430, 256, "GROSS WEIGHT", 7); _txt(pg, 430, 268, f"{gross:,.1f} KGS")
    _txt(pg, 40, 290, f"Description of goods: {goods.upper()}", 9)
    docs["BL"] = d
    # Invoice
    d = pymupdf.open(); pg = d.new_page(width=595, height=842)
    _txt(pg, 40, 44, "COMMERCIAL INVOICE", 18, True)
    for x, lab, val in [(40, "INVOICE NO.", inv), (250, "DATE", "30/10/2026"), (430, "INCOTERM", "CIF")]:
        _txt(pg, x, 92, lab, 7); _txt(pg, x, 104, val)
    _txt(pg, 40, 122, "SELLER", 7); _txt(pg, 40, 134, shipper)
    _txt(pg, 300, 122, "BUYER", 7); _txt(pg, 300, 134, inv_buyer)
    _txt(pg, 40, 180, "Description", 8, True); _txt(pg, 280, 180, "Qty", 8, True); _txt(pg, 360, 180, "Unit USD", 8, True); _txt(pg, 450, 180, "Amount USD", 8, True)
    y, total = 196, 0.0
    for k, q in enumerate(items):
        unit = round(rnd.uniform(1, 9), 3); amt = round(q * unit, 2); total += amt
        _txt(pg, 40, y, f"{goods} - type {'ABCD'[k]}", 9); _txt(pg, 280, y, f"{q:,}", 9); _txt(pg, 360, y, f"{unit:.3f}", 9); _txt(pg, 450, y, f"{amt:,.2f}", 9)
        y += 14
    _txt(pg, 40, y + 16, f"TOTAL (CIF): USD {total:,.2f}")
    docs["INV"] = d
    # Packing list
    d = pymupdf.open(); pg = d.new_page(width=595, height=842)
    _txt(pg, 40, 44, "PACKING LIST", 18, True)
    for x, lab, val in [(40, "INVOICE REF.", inv), (250, "DATE", "30/10/2026"), (430, "B/L", bl)]:
        _txt(pg, x, 92, lab, 7); _txt(pg, x, 104, val)
    _txt(pg, 40, 122, "CONSIGNEE", 7); _txt(pg, 40, 134, pl_cons)
    _txt(pg, 300, 122, "CONTAINER(S)", 7); _txt(pg, 300, 134, cntr)
    _txt(pg, 40, 152, "Description", 8, True); _txt(pg, 300, 152, "Cartons", 8, True)
    y = 168
    for k, c in enumerate(cartons):
        _txt(pg, 40, y, f"{goods} - type {'ABCD'[k]}", 9); _txt(pg, 300, y, str(c), 9); y += 14
    _txt(pg, 40, y + 16, f"TOTAL: {pl_cartons} cartons   Net {pl_gross * 0.92:,.1f} kg   Gross {pl_gross:,.1f} kg   3.10 CBM")
    docs["PL"] = d
    # K1
    d = pymupdf.open(); pg = d.new_page(width=595, height=842)
    _txt(pg, 40, 44, "CUSTOMS DECLARATION FORM K1", 18, True); _txt(pg, 40, 62, "Copy generated from customs portal (SMK)", 9)
    for x, lab, val in [(40, "DECLARATION NO.", form), (250, "STATION", "Port Klang - Westports"), (430, "SUBMITTED", "01/11/2026")]:
        _txt(pg, x, 92, lab, 7); _txt(pg, x, 104, val)
    _txt(pg, 40, 122, "IMPORTER", 7); _txt(pg, 40, 134, k1_party)
    _txt(pg, 300, 122, "DECLARANT (LICENSED AGENT)", 7); _txt(pg, 300, 134, "Selat Bestari Logistics Sdn Bhd")
    _txt(pg, 40, 164, "VESSEL / B/L", 7); _txt(pg, 40, 176, f"PELICAN BAY V.12E / {bl}")
    _txt(pg, 300, 164, "CONTAINERS", 7); _txt(pg, 300, 176, cntr)
    _txt(pg, 40, 204, "HS CODE", 7); _txt(pg, 40, 216, "85395000")
    _txt(pg, 150, 204, "DESCRIPTION", 7); _txt(pg, 150, 216, goods)
    _txt(pg, 400, 204, "QUANTITY", 7); _txt(pg, 400, 216, f"{k1_qty:,}")
    _txt(pg, 40, 260, "STATUS: SUBMITTED", 12, True)
    docs["K1"] = d
    truth["doc_values"] = {"BL": {"consignee": bl_cons, "packages": sum(cartons), "gross_kg": gross, "bl_no": bl},
                           "INV": {"buyer": inv_buyer, "total_qty": sum(items), "invoice_no": inv},
                           "PL": {"consignee": pl_cons, "total_cartons": pl_cartons, "gross_kg": pl_gross, "bl_no": bl},
                           "K1": {"party": k1_party, "quantity": k1_qty, "form_no": form, "bl_no": bl}}
    return {"docs": docs, "truth": truth}


def scan(doc: pymupdf.Document, rnd: random.Random, rotation: int, skew: float) -> np.ndarray:
    pix = doc[0].get_pixmap(dpi=140, colorspace=pymupdf.csRGB)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, 3).copy()
    if skew:
        h, w = img.shape[:2]
        img = cv2.warpAffine(img, cv2.getRotationMatrix2D((w / 2, h / 2), skew, 1.0), (w, h), borderValue=(255, 255, 255))
    img = cv2.GaussianBlur(img, (3, 3), rnd.uniform(0.4, 1.0))
    img = np.clip(img.astype(np.int16) + np.random.default_rng(rnd.randint(0, 10**6)).normal(0, rnd.uniform(6, 14), img.shape), 0, 255).astype(np.uint8)
    if rotation:
        img = np.ascontiguousarray(np.rot90(img, {90: 1, 180: 2, 270: 3}[rotation]))
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, rnd.randint(55, 80)])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def image_pdf(images: list[np.ndarray], path: Path) -> None:
    out = pymupdf.open()
    for img in images:
        ok, png = cv2.imencode(".png", img)
        h, w = img.shape[:2]
        page = out.new_page(width=w * 72 / 140, height=h * 72 / 140)
        page.insert_image(page.rect, stream=png.tobytes())
    out.save(path)


def _num_eq(a, b, tol=0.0) -> bool:
    try:
        return abs(Decimal(str(a)) - Decimal(str(b))) <= Decimal(str(tol))
    except Exception:
        return False


def _field_ok(field: str, got, want) -> bool:
    if got in (None, ""):
        return False
    if field in ("consignee", "buyer", "party"):
        from rapidfuzz import fuzz
        return fuzz.ratio(str(got).upper(), str(want).upper()) >= 90
    if field in ("packages", "total_cartons", "total_qty", "quantity"):
        return _num_eq(got, want)
    if field == "gross_kg":
        return _num_eq(got, want, 0.1)
    return str(got).replace(" ", "").upper() == str(want).replace(" ", "").upper()


def run(n_sets: int) -> dict:
    OUT.mkdir(parents=True, exist_ok=True)
    rnd = random.Random(20261208)
    rotations = [0, 0, 90, 180, 270, 0]
    res = {"sets": n_sets, "segmentation": {"bundles": 0, "correct": 0}, "classification": {"pages": 0, "correct": 0},
           "rotated_pages": {"n": 0, "classified": 0}, "fields": {}, "mismatch": {}}
    fields = {"text": {}, "ocr": {}}
    mm = {"text": {"tp": 0, "fp": 0, "fn": 0, "cosmetic_fp": 0, "ocr_uncertain": 0},
          "ocr": {"tp": 0, "fp": 0, "fn": 0, "cosmetic_fp": 0, "ocr_uncertain": 0}}
    errors = []
    for i in range(n_sets):
        s = make_set(i, rnd)
        t = s["truth"]
        # text PDFs
        text_docs = {}
        for k, d in s["docs"].items():
            path = OUT / f"set{i:02d}_{k}.pdf"
            d.save(path)
            segs = split_document(extract_pdf(path))
            text_docs[k] = extract_fields(segs[0]) if segs else {}
        # scanned bundle (BL+INV+PL) + scanned K1
        rots = [rotations[(i + j) % len(rotations)] for j in range(3)]
        skews = [rnd.choice([0, 0, 1.5, -2.0]) for _ in range(3)]
        imgs = [scan(s["docs"][k], rnd, r, sk) for k, r, sk in zip(("BL", "INV", "PL"), rots, skews)]
        bpath = OUT / f"set{i:02d}_bundle_scan.pdf"
        image_pdf(imgs, bpath)
        kpath = OUT / f"set{i:02d}_K1_scan.pdf"
        image_pdf([scan(s["docs"]["K1"], rnd, 0, rnd.choice([0, 1.0]))], kpath)
        pages = extract_pdf(bpath)
        segs = split_document(pages)
        res["segmentation"]["bundles"] += 1
        types = [sg.doc_type for sg in segs]
        if types == ["BL", "INV", "PL"]:
            res["segmentation"]["correct"] += 1
        else:
            errors.append({"set": i, "issue": "bundle split", "got": types, "rotations": rots})
        for j, (want, r) in enumerate(zip(("BL", "INV", "PL"), rots)):
            from app.docs.classify import classify_page
            got = classify_page(pages[j])[0]
            res["classification"]["pages"] += 1
            res["classification"]["correct"] += got == want
            if r:
                res["rotated_pages"]["n"] += 1
                res["rotated_pages"]["classified"] += got == want
        ocr_docs = {sg.doc_type: extract_fields(sg) for sg in segs}
        ksegs = split_document(extract_pdf(kpath))
        if ksegs:
            ocr_docs["K1"] = extract_fields(ksegs[0])
        # field accuracy
        for mode, docs in (("text", text_docs), ("ocr", ocr_docs)):
            for dt, want_fields in t["doc_values"].items():
                for f, want in want_fields.items():
                    got = docs.get(dt, {}).get(f)
                    st = fields[mode].setdefault(f"{dt}.{f}", [0, 0])
                    st[1] += 1
                    ok = _field_ok(f, got, want)
                    st[0] += ok
                    if not ok and mode == "ocr" and len(errors) < 60:
                        errors.append({"set": i, "issue": f"ocr field {dt}.{f}", "got": str(got)[:40], "want": str(want)[:40]})
        # mismatches
        for mode, docs in (("text", text_docs), ("ocr", ocr_docs)):
            ds = [{"id": n, "doc_type": dt, "fields": f, "method": "text" if mode == "text" else "ocr",
                   "mean_conf": 0.99 if mode == "text" else 0.95} for n, (dt, f) in enumerate(docs.items())]
            found = find_mismatches(f"SYN{i}", "IMPORT", ds)
            real = {m["check"] for m in found if m["verdict"] == "mismatch"}
            unsure = {m["check"] for m in found if m["verdict"] == "ocr_uncertain"}
            exp = set(t["expected_real"])
            m = mm[mode]
            m["tp"] += len(real & exp)
            m["fn"] += len(exp - real - unsure)
            m["ocr_uncertain"] += len((exp | real | unsure) & unsure)
            fp = real - exp
            m["fp"] += len(fp)
            if t["perturb"] and t["perturb"].startswith("cosmetic"):
                m["cosmetic_fp"] += len(fp)
            if (fp or exp - real) and len(errors) < 80:
                errors.append({"set": i, "mode": mode, "issue": "mismatch", "perturb": t["perturb"],
                               "expected": sorted(exp), "found_real": sorted(real), "found_uncertain": sorted(unsure)})
    for mode in ("text", "ocr"):
        res["fields"][mode] = {k: f"{v[0]}/{v[1]}" for k, v in sorted(fields[mode].items())}
        tot = [sum(v[0] for v in fields[mode].values()), sum(v[1] for v in fields[mode].values())]
        res["fields"][f"{mode}_overall"] = round(tot[0] / tot[1], 3)
        m = mm[mode]
        m["precision"] = round(m["tp"] / (m["tp"] + m["fp"]), 3) if m["tp"] + m["fp"] else None
        m["recall"] = round(m["tp"] / (m["tp"] + m["fn"]), 3) if m["tp"] + m["fn"] else None
        res["mismatch"][mode] = m
    res["errors"] = errors
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--sets", type=int, default=24)
    r = run(ap.parse_args().sets)
    (PROJECT_ROOT / "logs" / "eval_synth_docs.json").write_text(json.dumps(r, indent=2, default=str))
    print(json.dumps({k: v for k, v in r.items() if k != "errors"}, indent=2, default=str))
    for e in r["errors"][:25]:
        print("ERR", e)
