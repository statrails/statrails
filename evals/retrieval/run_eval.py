"""Score tool-search methods on the retrieval eval sets.

Run from the repo root:
    python evals/retrieval/run_eval.py                    # every evals/retrieval/<toolkit>.yaml
    python evals/retrieval/run_eval.py --eval survival    # one eval file
    python evals/retrieval/run_eval.py --save             # also write results/<date>-<toolkit>-bm25.json

Each eval file is ranked against every toolkit's cards, as the server's
search_tools does (the "all toolkits" table). The file's own toolkit alone
is reported too ("<toolkit> cards only"), so a change in a toolkit's
numbers can be told apart from confusion with other toolkits' cards.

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
from statrails.paths import load_cards as load_all_cards  # noqa: E402
from statrails.search import BM25Search, eligible_tools  # noqa: E402

EVAL_DIR = ROOT / "evals" / "retrieval"
TOOLKITS_DIR = ROOT / "toolkits"
MAIN_METHOD = "title+aliases+desc"  # the field set the server uses
NO_ENDPOINTS = ", no endpoints"
WITH_ENDPOINTS = ", with endpoints"  # items' `endpoint:` passed as search_tools' endpoint_columns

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


def evaluate(search, items, signatures, use_endpoint: bool = False) -> dict:
    """Score one search method. With use_endpoint, each item's `endpoint:` columns
    (if any) are passed to the search, as Claude would pass endpoint_columns."""
    rows = []
    for it in items:
        if use_endpoint:
            results = search(it["question"], signatures[it["data"]], it.get("endpoint"))
        else:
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


def run_methods(items, sigs, cards) -> dict:
    results = {"random (filter only)": random_baseline(items, sigs, cards)}
    for name, fields in FIELD_SETS.items():
        results[f"bm25 {name}"] = evaluate(BM25Search(cards, fields).search, items, sigs)
    results[f"bm25 {MAIN_METHOD}{WITH_ENDPOINTS}"] = evaluate(
        BM25Search(cards, FIELD_SETS[MAIN_METHOD]).search, items, sigs, use_endpoint=True,
    )
    results["bm25 +estimand+when_to_use, no filter"] = evaluate(
        BM25Search(cards, FIELD_SETS["+estimand+when_to_use"], filter_roles=False).search,
        items, sigs,
    )
    return results


def cross_toolkit_top1(items, sigs, cards, toolkit: str, use_endpoint: bool = False) -> list[tuple[str, str]]:
    """Answerable items whose rank-1 tool (server method, all cards) is from a toolkit with no grade-2 tool for the item.

    With use_endpoint, each item's `endpoint:` columns go to the search
    (the gated path); without, the no-endpoint fallback (reported only).

    This is the cross-toolkit harm a gate should catch (e.g. a t-test for a
    survival question). Recall on the all-cards corpus also moves when other
    toolkits' cards shift BM25 term weights among this toolkit's own tools, so
    it is reported but not gated on.
    """
    search = BM25Search(cards, FIELD_SETS[MAIN_METHOD]).search
    out = []
    for it in items:
        if not is_answerable(it):
            continue
        # The item's own toolkit(s): those of its grade-2 tools. A file's
        # cross-toolkit items (e.g. "proportion alive at 12 months" in the
        # categorical file, whose right answer is a survival tool) are
        # judged against their target toolkit, not the file's.
        expected = {r["tool"].split(".")[0] for r in it["relevant"] if r["grade"] == 2} or {toolkit}
        ranked = search(it["question"], sigs[it["data"]], it.get("endpoint") if use_endpoint else None)
        if ranked and ranked[0][0].split(".")[0] not in expected:
            out.append((it["id"], ranked[0][0]))
    return out


def short(tool_id: str) -> str:
    return tool_id.split(".", 1)[-1]


def report(eval_path: Path, all_cards: dict, detail_name: str, save: bool) -> None:
    toolkit = eval_path.stem
    ev = yaml.safe_load(eval_path.read_text(encoding="utf-8"))
    items, sigs = ev["items"], ev["signatures"]
    own = {t: c for t, c in all_cards.items() if t.split(".")[0] == toolkit}
    results = run_methods(items, sigs, all_cards)

    cols = ["recall@1", "recall@3", "mrr", "ndcg@5", "set_recall@5", "confusion_rate", "abstention_auc"]
    print(f"== {eval_path.name}: {len(items)} items; {len(all_cards)} cards (all toolkits)\n")
    print(f"{'method':<42}" + "".join(f"{c:>15}" for c in cols))
    for name, s in results.items():
        print(f"{name:<42}" + "".join(f"{fmt(s.get(c)):>15}" for c in cols))

    own_search = BM25Search(own, FIELD_SETS[MAIN_METHOD]).search
    own_main = evaluate(own_search, items, sigs)
    own_ep = evaluate(own_search, items, sigs, use_endpoint=True)
    print(f"\n{toolkit} cards only ({len(own)} cards): bm25 {MAIN_METHOD} "
          f"recall@1 {fmt(own_main['recall@1'])}  recall@3 {fmt(own_main['recall@3'])}")
    print(f"{toolkit} cards only ({len(own)} cards): bm25 {MAIN_METHOD}{WITH_ENDPOINTS} "
          f"recall@1 {fmt(own_ep['recall@1'])}  recall@3 {fmt(own_ep['recall@3'])}")
    n_ep = sum(1 for it in items if it.get("endpoint"))
    print(f"items with an endpoint: {n_ep} of {len(items)}")
    cross = {}
    for label, use in ((NO_ENDPOINTS, False), (WITH_ENDPOINTS, True)):
        cross[label] = cross_toolkit_top1(items, sigs, all_cards, toolkit, use_endpoint=use)
        print(f"cross-toolkit rank-1 (bm25 {MAIN_METHOD}{label}): {len(cross[label])}"
              + (f"  {[f'{i}: {t}' for i, t in cross[label]]}" if cross[label] else ""))

    detail = results[f"bm25 {detail_name}"]
    print(f"\nrecall@1 by phrasing (bm25 {detail_name}):")
    for tag, s in detail["by_tag"].items():
        print(f"  {tag:<16} n={s['n']:<3} r@1={fmt(s['recall@1'])}  r@3={fmt(s['recall@3'])}")
    print(f"\nmisses at rank 1 (bm25 {detail_name}):")
    for m in detail["misses_at_1"]:
        print(f"  {m['id']}  rank={m['rank']}  top3={[short(t) for t in m['top']]}")
    print(f"\nconfusions (bm25 {detail_name}):")
    for c in detail["confusions"]:
        print(f"  {c['id']}  top3={[short(t) for t in c['top']]}")

    if save:
        out = EVAL_DIR / "results" / f"{date.today():%Y%m%d}-{toolkit}-bm25.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        payload = {"corpus": "all toolkits", "n_cards": len(all_cards), **results,
                   f"{toolkit} cards only: bm25 {MAIN_METHOD}": own_main,
                   f"{toolkit} cards only: bm25 {MAIN_METHOD}{WITH_ENDPOINTS}": own_ep,
                   "cross_toolkit_top1": [list(c) for c in cross[NO_ENDPOINTS]],
                   "cross_toolkit_top1_with_endpoints": [list(c) for c in cross[WITH_ENDPOINTS]]}
        out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"\nwrote {out.relative_to(ROOT)}")
    print()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", action="append", help="eval file stem (e.g. survival); default: all")
    ap.add_argument("--save", action="store_true", help="write a JSON results file per eval file")
    ap.add_argument("--detail", default="+estimand+when_to_use", help="field set to print misses for")
    args = ap.parse_args()

    all_cards = load_all_cards(TOOLKITS_DIR)
    paths = [EVAL_DIR / f"{e}.yaml" for e in args.eval] if args.eval else sorted(EVAL_DIR.glob("*.yaml"))
    for path in paths:
        report(path, all_cards, args.detail, args.save)


if __name__ == "__main__":
    main()
