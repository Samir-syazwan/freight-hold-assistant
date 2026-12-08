# RAG vs keyword search

Own question set `eval/rag_questions.json`: test split = 22 in-scope (English, Malay, paraphrased) + 6 out-of-scope. Thresholds chosen on the separate dev split only. Current procedures only.

| Method | No-match threshold (dev) | Document Hit@1 | Section Hit@1 | Section Hit@3 | MRR | Wrong abstentions | Out-of-scope correctly refused | Relevant cases P@3 |
|---|---|---|---|---|---|---|---|---|
| semantic | 0.5066 | 0.909 | 0.727 | 0.909 | 0.831 | 0/22 | 1.0 | 0.5 |
| bm25 | 7.5893 | 0.682 | 0.545 | 0.636 | 0.595 | 6/22 | 1.0 | 0.312 |
| hybrid | sem>=0.555 or (sem>=0.458 and BM25>=7.14) | 1.0 | 0.818 | 1.0 | 0.902 | 0/22 | 1.0 | 0.542 |
