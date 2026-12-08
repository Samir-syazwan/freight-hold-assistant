"""Fixed Malay wording for causes and payers, so the model copies terms instead of
translating them (a 4B model mistranslated 'declared value' as 'quantity')."""

CAUSE_MS = {
    "HS_QUERY": "pertanyaan Kastam mengenai klasifikasi kod HS",
    "VALUATION_QUERY": "pertanyaan Kastam mengenai nilai barang yang diisytiharkan",
    "CUSTOMS_EXAM": "pemeriksaan fizikal oleh Kastam",
    "PERMIT_PENDING": "permit import atau kelulusan agensi belum diluluskan",
    "DUTY_UNPAID": "duti dan cukai belum dibayar",
    "DO_HOLD": "pesanan penghantaran (D/O) ditahan oleh syarikat perkapalan",
    "DOC_MISMATCH": "dokumen tidak sepadan dan perlu dipinda",
    "VESSEL_DELAY": "kelewatan kapal",
    "CONGESTION": "kesesakan di pelabuhan",
    "CONSIGNEE_NOT_READY": "penerima belum bersedia menerima barang",
    "HAULIER_SHORTAGE": "kekurangan lori atau pengangkut",
    "LATE_DOCS": "dokumen diterima selepas tarikh tutup (cut-off)",
    "VGM_MISSING": "VGM (berat kasar disahkan) tidak difailkan",
    "K2_QUERY": "pertanyaan Kastam mengenai borang eksport K2",
    "EXPORT_PERMIT": "lesen atau sijil eksport belum diluluskan",
    "ROLLED": "kargo dipindahkan ke kapal seterusnya oleh syarikat perkapalan",
    "EMPTY_SHORTAGE": "kekurangan kontena kosong",
}
PAYER_MS = {
    "Consignee": "penerima barang (consignee)",
    "Exporter": "pengeksport",
}
