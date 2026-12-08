"""Score tool-search methods on a retrieval eval set.

Run from the repo root:
    python evals/retrieval/run_eval.py
    python evals/retrieval/run_eval.py --save   # also write results/<date>-bm25.json

Metrics follow evals/README.md.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))  # works without `pip install -e .`
from statrails.search import BM25Search, eligible_tools, load_cards  # noqa: E402

EVAL_FILE = ROOT / "evals" / "retrieval" / "survival.yaml"
TOOLKIT_DIR = ROOT / "toolkits" / "survival"

FIELD_SETS = {
    "desc": ["description"],
    "title+aliases+desc": ["title", "aliases", "description"],
    "+estimand+when_to_use": ["title", "aliases", "description", "estimand", "when_to_use"],
    "+when_not_to_use": [
        "title", "aliases", "description", "estimand", "when_to_use", "when_not_to_use",
    ],
}

PHRASING_TAGS = ["direct", "technical", "lay", "terse", "indirect", "data_dependent"]


# ------------------------------------------------------------------ metrics


def grades(item: dict) -> dict[str, int]:
    return {r["tool"]: r["grade"] for r in item.get("relevant") or []}


def is_answerable(item: dict) -> bool:
    return item.get("answerable", True) is not False and bool(item.get("relevant"))


def first_hit_rank(ranked: list[str], g: dict[str, int]) -> int | None:
    for i, t in enumerate(ranked, 1):
        if g.get(t) == 2:
            return i
    return None


def ndcg_at(ranked: list[str], g: dict[str, int], k: int) -> float:
    dcg = sum(g.get(t, 0) / math.log2(i + 1) for i, t in enumerate(ranked[:k], 1))
    ideal = sorted(g.values(), reverse=True)[:k]
    idcg = sum(v / math.log2(i + 1) for i, v in enumerate(ideal, 1))
    return dcg / idcg if idcg else 0.0


def confused(ranked: list[str], item: dict) -> bool | None:
    """A must_not tool ranked above every grade-2 tool (or at #1 if unanswerable)."""
    bad = set(item.get("must_not") or [])
    if not bad:
        return None
    g = grades(item)
    hit = first_hit_rank(ranked, g)
    limit = hit if hit is not None else 2  # unanswerable: only rank 1 counts
    return any(t in bad for t in ranked[: limit - 1])


def auc(pos: list[float], neg: list[float]) -> float:
    """P(score of a random answerable item > score of a random unanswerable one)."""
    if not pos or not neg:
        return float("nan")
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def random_recall_at(k: int, n: int, n_good: int) -> float:
    """Exact recall@k for a uniformly random order of n candidates with n_good hits."""
    if n_good == 0:
        return 0.0
    k = min(k, n)
    return 1 - math.comb(n - n_good, k) / math.comb(n, k)


# ------------------------------------------------------------------ running


def evaluate(search, items, signatures) -> dict:
    rows = []
    for it in items:
        results = search(it["question"], signatures[it["data"]])
        ranked = [t for t, _ in results]
        top_score = results[0][1] if results else 0.0
        g = grades(it)
        rank = first_hit_rank(ranked, g)
        rows.append(
            {
                "id": it["id"],
                "answerable": is_answerable(it),
                "multi": "multi_tool" in (it.get("tags") or []),
                "tags": it.get("tags") or [],
                "ranked": ranked[:5],
                "top_score": round(top_score, 4),
                "rank": rank,
                "r1": rank == 1,
                "r3": rank is not None and rank <= 3,
                "mrr": 1 / rank if rank else 0.0,
                "ndcg5": ndcg_at(ranked, g, 5),
                "set_r5": (
                    sum(1 for t, v in g.items() if v == 2 and t in ranked[:5])
                    / sum(1 for v in g.values() if v == 2)
                    if g else None
                ),
                "confused": confused(ranked, it),
            }
        )
    return summarize(rows)


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else float("nan")


def summarize(rows: list[dict]) -> dict:
    ans = [r for r in rows if r["answerable"] and not r["multi"]]
    multi = [r for r in rows if r["multi"]]
    conf = [r for r in rows if r["confused"] is not None]
    summary = {
        "n_single": len(ans),
        "recall@1": mean(r["r1"] for r in ans),
        "recall@3": mean(r["r3"] for r in ans),
        "mrr": mean(r["mrr"] for r in ans),
        "ndcg@5": mean(r["ndcg5"] for r in ans),
        "set_recall@5": mean(r["set_r5"] for r in multi),
        "confusion_rate": mean(r["confused"] for r in conf),
        "n_confusable": len(conf),
        "abstention_auc": auc(
            [r["top_score"] for r in rows if r["answerable"]],
            [r["top_score"] for r in rows if not r["answerable"]],
        ),
        "by_tag": {
            tag: {
                "n": len(sub),
                "recall@1": mean(r["r1"] for r in sub),
                "recall@3": mean(r["r3"] for r in sub),
            }
            for tag in PHRASING_TAGS
            if (sub := [r for r in ans if tag in r["tags"]])
        },
        "misses_at_1": [
            {"id": r["id"], "rank": r["rank"], "top": r["ranked"][:3]}
            for r in ans
            if not r["r1"]
        ],
        "confusions": [
            {"id": r["id"], "top": r["ranked"][:3]} for r in conf if r["confused"]
        ],
    }
    return summary


def random_baseline(items, signatures, cards) -> dict:
    ans = [it for it in items if is_answerable(it) and "multi_tool" not in (it.get("tags") or [])]
    r1, r3 = [], []
    for it in ans:
        n = len(eligible_tools(cards, signatures[it["data"]]))
        good = sum(1 for v in grades(it).values() if v == 2)
        r1.append(random_recall_at(1, n, good))
        r3.append(random_recall_at(3, n, good))
    return {"recall@1": mean(r1), "recall@3": mean(r3)}


def fmt(x) -> str:
    return "  -  " if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:.2f}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--save", action="store_true", help="write a JSON results file")
    ap.add_argument("--detail", default="+estimand+when_to_use", help="field set to print misses for")
    args = ap.parse_args()

    ev = yaml.safe_load(EVAL_FILE.read_text(encoding="utf-8"))
    items, sigs = ev["items"], ev["signatures"]
    cards = load_cards(TOOLKIT_DIR)

    results = {"random (filter only)": random_baseline(items, sigs, cards)}
    for name, fields in FIELD_SETS.items():
        results[f"bm25 {name}"] = evaluate(BM25Search(cards, fields).search, items, sigs)
    results["bm25 +estimand+when_to_use, no filter"] = evaluate(
        BM25Search(cards, FIELD_SETS["+estimand+when_to_use"], filter_roles=False).search,
        items, sigs,
    )

    cols = ["recall@1", "recall@3", "mrr", "ndcg@5", "set_recall@5", "confusion_rate", "abstention_auc"]
    print(f"{len(items)} items; {cards.__len__()} cards\n")
    print(f"{'method':<42}" + "".join(f"{c:>15}" for c in cols))
    for name, s in results.items():
        print(f"{name:<42}" + "".join(f"{fmt(s.get(c)):>15}" for c in cols))

    detail = results[f"bm25 {args.detail}"]
    print(f"\nrecall@1 by phrasing (bm25 {args.detail}):")
    for tag, s in detail["by_tag"].items():
        print(f"  {tag:<16} n={s['n']:<3} r@1={fmt(s['recall@1'])}  r@3={fmt(s['recall@3'])}")
    print(f"\nmisses at rank 1 (bm25 {args.detail}):")
    for m in detail["misses_at_1"]:
        print(f"  {m['id']}  rank={m['rank']}  top3={[t.replace('survival.', '') for t in m['top']]}")
    print(f"\nconfusions (bm25 {args.detail}):")
    for c in detail["confusions"]:
        print(f"  {c['id']}  top3={[t.replace('survival.', '') for t in c['top']]}")

    if args.save:
        out = ROOT / "evals" / "retrieval" / "results" / f"{date.today():%Y%m%d}-bm25.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"\nwrote {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
