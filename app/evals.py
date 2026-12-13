"""Retrieval evals over the golden set: precision@k, recall@k, MRR per search mode.

CLI: python -m app.evals [--k 5]
Questions tagged "unanswerable" have no expected passages; they are listed but
excluded from the retrieval metrics (they test the answer step, not retrieval).
"""
import argparse
import json
import time

from app.config import DATA_DIR, settings
from app.retrieval import MODES, _cached_query_embedding, search


def load_golden() -> list[dict]:
    return json.loads((DATA_DIR / "golden_set.json").read_text(encoding="utf-8"))


def score_question(expected: list[str], retrieved: list[str], k: int) -> dict:
    """precision@k = relevant in top k / k; recall@k = relevant in top k / all relevant;
    reciprocal rank = 1 / rank of the first relevant result (0 if none in top k)."""
    top = retrieved[:k]
    rel = set(expected)
    hits = [key for key in top if key in rel]
    first = next((i for i, key in enumerate(top, start=1) if key in rel), None)
    return {
        "precision": len(hits) / k,
        "recall": len(set(hits)) / len(rel) if rel else 0.0,
        "rr": 1.0 / first if first else 0.0,
        "hit": first is not None,
        "first_rank": first,
    }


def _mean(rows: list[dict], key: str) -> float | None:
    return round(sum(r[key] for r in rows) / len(rows), 4) if rows else None


def run_evals(top_k: int = 5) -> dict:
    golden = load_golden()
    questions = [{**q, "per_mode": {}} for q in golden]
    modes_out = {}
    for mode in MODES:
        _cached_query_embedding.cache_clear()  # fair latency: no warm cache from a previous mode
        scored, latencies = [], []
        for q in questions:
            t = time.perf_counter()
            res = search(q["question"], mode=mode, top_k=top_k, collection="demo")  # uploads never change the numbers
            latencies.append((time.perf_counter() - t) * 1000)
            retrieved = [r["key"] for r in res["results"]]
            if q["expected"]:
                s = score_question(q["expected"], retrieved, top_k)
                s["prefix"] = "prefix" in q["tags"]
                scored.append(s)
                q["per_mode"][mode] = {"retrieved": retrieved, "hit": s["hit"], "first_rank": s["first_rank"], "rr": s["rr"]}
            else:
                q["per_mode"][mode] = {"retrieved": retrieved, "hit": None, "first_rank": None, "rr": None}
        prefix_rows = [s for s in scored if s["prefix"]]
        modes_out[mode] = {
            "precision": _mean(scored, "precision"),
            "recall": _mean(scored, "recall"),
            "mrr": _mean(scored, "rr"),
            "avg_latency_ms": round(sum(latencies) / len(latencies), 2),
            "prefix": {
                "precision": _mean(prefix_rows, "precision"),
                "recall": _mean(prefix_rows, "recall"),
                "mrr": _mean(prefix_rows, "rr"),
            },
        }
    return {
        "top_k": top_k,
        "provider": settings.provider,
        "embedding_model": settings.embedding_model,
        "n_questions": len(questions),
        "n_scored": sum(1 for q in questions if q["expected"]),
        "n_prefix": sum(1 for q in questions if q["expected"] and "prefix" in q["tags"]),
        "modes": modes_out,
        "questions": questions,
    }


def print_table(res: dict) -> None:
    k = res["top_k"]
    print(f"provider={res['provider']} embeddings={res['embedding_model']} "
          f"questions={res['n_scored']} scored ({res['n_prefix']} prefix)")
    print(f"| mode | precision@{k} | recall@{k} | MRR | prefix recall@{k} | prefix MRR | avg latency ms |")
    print("|---|---|---|---|---|---|---|")
    for m, v in res["modes"].items():
        print(f"| {m} | {v['precision']:.3f} | {v['recall']:.3f} | {v['mrr']:.3f} | "
              f"{v['prefix']['recall']:.3f} | {v['prefix']['mrr']:.3f} | {v['avg_latency_ms']:.1f} |")


if __name__ == "__main__":
    from app import db

    p = argparse.ArgumentParser()
    p.add_argument("--k", type=int, default=5)
    print_table(run_evals(p.parse_args().k))
    db.close_pool()
