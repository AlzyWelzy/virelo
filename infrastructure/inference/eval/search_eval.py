# SPDX-License-Identifier: AGPL-3.0-or-later
"""Retrieval quality: bge-m3 vs Qwen3-Embedding-0.6B (dense), bge-reranker-v2-m3 vs Qwen3-Reranker-0.6B (rerank).

Sets: MIRACL hard negatives dev (en, de, hi, zh; up to 200 queries each) and SciFact test. Models are served by TEI
containers (the image Virelo uses) and reached over HTTP.

  embed NAME URL [qwen]      embed every corpus and the queries; `qwen` adds Qwen3-Embedding's query instruction
  rerank NAME TARGET [qwen]  rerank bge-m3's top 20 for every query; `qwen` applies Qwen3-Reranker's prompt format.
                             TARGET is a TEI URL, or a model directory (/models/...) scored here with transformers:
                             TEI 1.10 cannot serve Qwen3 as a classifier.
  score                      nDCG@10 and recall@20 for every embedding and reranker that has results
"""

import glob
import json
import math
import os
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

BASE = os.environ.get("EVAL_DIR", "/eval")
DATA, OUT = f"{BASE}/data", f"{BASE}/out"
MAX_Q = 200
TASK = "Given a web search query, retrieve relevant passages that answer the query"
SETS = ["miracl-en", "miracl-de", "miracl-hi", "miracl-zh", "scifact"]


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, obj, **kw):
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, **kw), encoding="utf-8")


def _id(row):
    return str(row["_id"] if "_id" in row else row["id"])  # BEIR files use `_id`, MTEB's MIRACL files `id`


def load(name):
    corpus = pq.read_table(f"{DATA}/{name}-corpus.parquet").to_pylist()
    queries = pq.read_table(f"{DATA}/{name}-queries.parquet").to_pylist()
    qrels = pq.read_table(f"{DATA}/{name}-qrels.parquet").to_pylist()
    rel = {}
    for r in qrels:
        if float(r.get("score", 1)) > 0:
            rel.setdefault(str(r["query-id"]), {})[str(r["corpus-id"])] = float(r.get("score", 1))
    queries = [q for q in queries if _id(q) in rel][:MAX_Q]
    docs = [(_id(d), ((d.get("title") or "") + "\n" + (d.get("text") or "")).strip()) for d in corpus]
    return docs, queries, rel


def post(url, body):
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    for attempt in range(5):
        try:
            return json.load(urllib.request.urlopen(req, timeout=600))
        except Exception:
            if attempt == 4:
                raise
            time.sleep(2 + attempt * 3)


def embed_texts(url, texts, bs=32):
    out = []
    for i in range(0, len(texts), bs):
        out.extend(post(f"{url}/embed", {"inputs": texts[i : i + bs], "truncate": True, "normalize": True}))
    return np.asarray(out, dtype=np.float32)


def embed(name, url, qwen=False):
    os.makedirs(f"{OUT}/{name}", exist_ok=True)
    for s in SETS:
        docs, queries, _ = load(s)
        t = time.perf_counter()
        D = embed_texts(url, [d[1] for d in docs])
        dt = time.perf_counter() - t
        qs = [q["text"] for q in queries]
        if qwen:
            qs = [f"Instruct: {TASK}\nQuery:{q}" for q in qs]
        Q = embed_texts(url, qs)
        top = np.argsort(-(Q @ D.T), axis=1)[:, :20]
        res = {_id(q): [docs[j][0] for j in row] for q, row in zip(queries, top)}
        write_json(f"{OUT}/{name}/{s}.json", {"top20": res, "docs_per_s": len(docs) / dt})
        print(name, s, len(docs), "docs", round(len(docs) / dt), "docs/s", flush=True)


def tei_scorer(url):
    def score(query, texts):
        scored = post(f"{url}/rerank", {"query": query, "texts": texts, "truncate": True})
        out = [0.0] * len(texts)
        for x in scored:
            out[x["index"]] = x["score"]
        return out

    return score


def local_scorer(model_dir):
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    tok = AutoTokenizer.from_pretrained(model_dir)
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForSequenceClassification.from_pretrained(model_dir, torch_dtype=torch.float16)
    model = model.to("cuda:0").eval()

    def score(query, texts, bs=4):
        # A (query, document) pair is the two strings joined, as sentence-transformers' CrossEncoder passes them.
        # Small batches: 20 long documents at once do not fit next to the services on a 24 GB GPU.
        out = []
        for i in range(0, len(texts), bs):
            part = texts[i : i + bs]
            enc = tok([query] * len(part), part, padding=True, truncation="only_second", max_length=8192)
            enc = enc.convert_to_tensors("pt").to("cuda:0")
            with torch.no_grad():
                out.extend(model(**enc).logits[:, 0].float().tolist())
        return out

    return score


def rerank(name, target, qwen=False):
    score = tei_scorer(target) if target.startswith("http") else local_scorer(target)
    os.makedirs(f"{OUT}/rerank-{name}", exist_ok=True)
    for s in SETS:
        docs, queries, _ = load(s)
        text = dict(docs)
        base = read_json(f"{OUT}/bge-m3/{s}.json")["top20"]
        res = {}
        t = time.perf_counter()
        for q in queries:
            qid = _id(q)
            cands = base[qid]
            query, texts = q["text"], [text[c] for c in cands]
            if qwen:
                query = (
                    "<|im_start|>system\nJudge whether the Document meets the requirements based on the Query and the "
                    'Instruct provided. Note that the answer can only be "yes" or "no".<|im_end|>\n<|im_start|>user\n'
                    f"<Instruct>: {TASK}\n<Query>: {query}\n"
                )
                texts = [
                    f"<Document>: {d}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
                    for d in texts
                ]
            scores = score(query, texts)
            res[qid] = [c for _, c in sorted(zip(scores, cands), key=lambda x: -x[0])]
        dt = time.perf_counter() - t
        write_json(f"{OUT}/rerank-{name}/{s}.json", {"top20": res, "queries_per_s": len(queries) / dt})
        print("rerank", name, s, round(len(queries) / dt, 1), "queries/s", flush=True)


def ndcg10(ranked, rel):
    dcg = sum(rel.get(d, 0) / math.log2(i + 2) for i, d in enumerate(ranked[:10]))
    ideal = sorted(rel.values(), reverse=True)[:10]
    idcg = sum(g / math.log2(i + 2) for i, g in enumerate(ideal))
    return dcg / idcg if idcg else 0.0


def score():
    systems = sorted(os.path.basename(p) for p in glob.glob(f"{OUT}/*") if os.path.isdir(p))
    rels = {s: load(s)[2] for s in SETS}
    table = {}
    for sysname in systems:
        for s in SETS:
            f = f"{OUT}/{sysname}/{s}.json"
            if not os.path.exists(f):
                continue
            top = read_json(f)["top20"]
            n = [ndcg10(top[q], rels[s][q]) for q in top]
            r20 = [len(set(top[q][:20]) & set(rels[s][q])) / len(rels[s][q]) for q in top]
            table[(sysname, s)] = (100 * sum(n) / len(n), 100 * sum(r20) / len(r20), len(n))
    print(f"{'system':24}" + "".join(f"{s:>12}" for s in SETS) + f"{'mean':>8}")
    for sysname in systems:
        vals = [table.get((sysname, s), (float("nan"),))[0] for s in SETS]
        print(f"{sysname:24}" + "".join(f"{v:12.1f}" for v in vals) + f"{sum(vals) / len(vals):8.1f}")
    print("(nDCG@10, %; rerankers re-order bge-m3's top 20.) recall@20 of the dense models:")
    for sysname in systems:
        if not sysname.startswith("rerank-"):
            print(
                f"{sysname:24}"
                + "".join(f"{table.get((sysname, s), (0, float('nan')))[1]:12.1f}" for s in SETS)
            )
    write_json(f"{OUT}/scores.json", {f"{k[0]}|{k[1]}": v for k, v in table.items()})


if __name__ == "__main__":
    st = sys.argv[1]
    if st == "embed":
        embed(sys.argv[2], sys.argv[3], len(sys.argv) > 4 and sys.argv[4] == "qwen")
    elif st == "rerank":
        rerank(sys.argv[2], sys.argv[3], len(sys.argv) > 4 and sys.argv[4] == "qwen")
    elif st == "score":
        score()
