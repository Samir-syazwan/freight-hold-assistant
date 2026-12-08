"""Wording robustness of the cause patterns on unseen phrasings (eval/paraphrase_signals.json).
Usage: PYTHONPATH=src python -m app.eval.paraphrase -> logs/eval_paraphrase.json"""
import json
from datetime import date

from app.analysis.signals import email_signals
from app.config import PROJECT_ROOT


def run(semantic: bool = True) -> dict:
    items = json.loads((PROJECT_ROOT / "eval" / "paraphrase_signals.json").read_text(encoding="utf-8"))["items"]
    rows, tp, fp, fn, none_ok, none_n = [], 0, 0, 0, 0, 0
    for text, exp in items:
        got = {s.code for s in email_signals("message", text, date(2026, 11, 20), "x", "x") if s.kind == "cause"}
        regex_only = set(got)
        if not got and semantic:
            from app.analysis.semantic import semantic_cause
            from app.analysis.causes import CAUSES
            sc = semantic_cause(text, CAUSES[exp].direction if exp != 'NONE' else None)
            got = {sc[0]} if sc else set()
        if exp == "NONE":
            none_n += 1
            none_ok += not got
            fp += len(got)
        else:
            tp += exp in got
            fn += exp not in got
            fp += len(got - {exp})
        rows.append({"text": text, "expected": exp, "got": sorted(got), "regex": sorted(regex_only),
                     "ok": (exp in got) if exp != "NONE" else not got})
    n = len([r for r in rows if r["expected"] != "NONE"])
    return {"cause_items": n, "detected": tp, "recall": round(tp / n, 3), "false_signals": fp,
            "none_items": none_n, "none_correct": none_ok, "rows": rows}


if __name__ == "__main__":
    base = run(semantic=False)
    r = run(semantic=True)
    r["patterns_only"] = {k: v for k, v in base.items() if k != "rows"}
    (PROJECT_ROOT / "logs" / "eval_paraphrase.json").write_text(json.dumps(r, indent=2, ensure_ascii=False))
    print({k: v for k, v in r.items() if k != "rows"})
    for x in r["rows"]:
        if not x["ok"]:
            print("MISS", x["expected"], x["got"], "|", x["text"])
