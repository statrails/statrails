"""Tool search: per-card data-role filter + BM25 over tool-card text.

Module: src/statrails/search.py (moved from search/bm25.py). Used by the
server's search_tools and by evals/retrieval/run_eval.py.

Dependency-free on purpose (only PyYAML and statrails.roletypes), so
tokenization and field choices are easy to inspect. The server uses the title + aliases + description
fields, the best baseline in evals/retrieval.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path

import yaml

from statrails.roletypes import (
    COLUMN_ROLES,
    MULTI_COLUMN_ROLES,
    check_card,
    endpoint_roles,
    n_columns_bounds,
    repeated_measures_applies,
    role_candidates,
)

STOP_WORDS = frozenset(
    """a an the of in to for and or is are be was were it its this that these
    those with by on at as from into than then there what what's whats how
    does do did i my me we our you your can could would should will just
    only need want give get each between some any all not no so if when which
    who whom whose also still once over up""".split()
)

# Card fields that can be indexed. Values are functions card -> text.
FIELD_GETTERS = {
    "title": lambda c: c.get("title", ""),
    "aliases": lambda c: " ".join(c.get("aliases") or []),
    "description": lambda c: c.get("description", ""),
    "estimand": lambda c: (c.get("estimand") or {}).get("summary", ""),
    "when_to_use": lambda c: " ".join(c.get("when_to_use") or []),
    "when_not_to_use": lambda c: " ".join(
        w.get("situation", "") for w in (c.get("when_not_to_use") or [])
    ),
}


def tokenize(text: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    return [t for t in tokens if t not in STOP_WORDS and len(t) > 1]


def load_cards(toolkit_dir: Path) -> dict[str, dict]:
    cards = {}
    for path in sorted(toolkit_dir.glob("*.yaml")):
        card = yaml.safe_load(path.read_text(encoding="utf-8"))
        check_card(card)
        cards[card["id"]] = card
    return cards


# ---------------------------------------------------------------- filtering


def _distinct_match(candidates: dict[str, list[str]]) -> int:
    """Size of a maximum matching of roles to distinct columns (augmenting paths;
    a handful of roles, so speed doesn't matter)."""
    owner: dict[str, str] = {}  # column -> role

    def assign(role: str, seen: set[str]) -> bool:
        for col in candidates[role]:
            if col in seen:
                continue
            seen.add(col)
            if col not in owner or assign(owner[col], seen):
                owner[col] = role
                return True
        return False

    return sum(assign(role, set()) for role in candidates)


def _slots(card: dict, role: str, n: int) -> list[str]:
    """`n` slots for a multi-column role (role#1, role#2, ...), one per column it
    takes in a matching; a single slot named `role` when n is 1."""
    return [role] if n == 1 else [f"{role}#{i}" for i in range(1, n + 1)]


def card_filter_reason(card: dict, signature: dict) -> str | None:
    """Why a dataset (signature) can't run this card, or None if it can.

    A card is eligible iff the dataset does not trigger the repeated_measures
    guard (it marks a visit column the card doesn't use), it marks every
    required column role, every required analysis role has an eligible column
    of an accepted type (roletypes), and the required analysis roles can be
    given distinct columns, since one column can't fill two roles. A
    multi-column role with an `n_columns` min of k needs k distinct columns.
    Optional roles are ignored. Must match evals/retrieval/check_evals.R.
    """
    cols = signature["columns"]
    if repeated_measures_applies(card, cols):
        return ("repeated_measures: the dataset marks a visit column (repeated measurements per subject) "
                "and this tool assumes one row per subject")
    required = list(card["data_roles"]["required"])
    candidates = {role: role_candidates(card, role, cols) for role in required}
    missing = [r for r in required if not candidates[r]]
    if missing:
        return f"needs role(s) the dataset cannot supply: {', '.join(missing)}"
    analysis = {}
    for r, c in candidates.items():
        if r in COLUMN_ROLES:
            continue
        k = n_columns_bounds(card, r)[0] if r in MULTI_COLUMN_ROLES else 1
        for slot in _slots(card, r, k):
            analysis[slot] = c
    if _distinct_match(analysis) < len(analysis):
        pool = sorted({c for cs in analysis.values() for c in cs})
        return (f"needs {len(analysis)} distinct columns for {' + '.join(analysis)}; "
                f"dataset has {len(pool)} eligible ({', '.join(pool)})")
    return None


def endpoint_filter_reason(card: dict, signature: dict, endpoint_columns: list[str]) -> str | None:
    """Why this card can't take `endpoint_columns` (the column(s) a question measures), or None.

    A card passes iff it has no endpoint role (roletypes.ENDPOINT_ROLES; the
    filter then has no opinion), or the named columns can be given distinct
    endpoint roles of the card, each column a candidate for its role
    (role_candidates: marked columns only fill their own column role, and
    analysis roles take unmarked columns of an accepted type). A multi-column
    endpoint role (`variable`) can take several of the columns, up to its
    `n_columns` max. It separates
    survival from non-survival tools; a whole-number column can still fit
    both a numeric and a count outcome. Must match evals/retrieval/check_evals.R.
    """
    roles = endpoint_roles(card)
    if not roles:
        return None
    cols = signature["columns"]
    accepts = {role: set(role_candidates(card, role, cols)) for role in roles}
    # A multi-column endpoint role (`variable`) takes up to its n_columns max columns.
    slots = {}
    for role in roles:
        n = 1
        if role in MULTI_COLUMN_ROLES:
            hi = n_columns_bounds(card, role)[1]
            n = len(endpoint_columns) if hi is None else min(hi, len(endpoint_columns))
        for slot in _slots(card, role, max(n, 1)):
            slots[slot] = role
    candidates = {col: [s for s, r in slots.items() if col in accepts[r]] for col in endpoint_columns}
    if _distinct_match(candidates) < len(endpoint_columns):
        return f"endpoint: {', '.join(endpoint_columns)} can't be this tool's {' + '.join(roles)}"
    return None


def tool_filter_reason(card: dict, signature: dict, endpoint_columns: list[str] | None = None) -> str | None:
    """The data-filter reason, else (when endpoint columns are given) the endpoint reason."""
    reason = card_filter_reason(card, signature)
    if reason is None and endpoint_columns:
        reason = endpoint_filter_reason(card, signature, endpoint_columns)
    return reason


def eligible_tools(cards: dict[str, dict], signature: dict, endpoint_columns: list[str] | None = None) -> list[str]:
    return [t for t, card in cards.items() if tool_filter_reason(card, signature, endpoint_columns) is None]


def filter_reasons(cards: dict[str, dict], signature: dict,
                   endpoint_columns: list[str] | None = None) -> dict[str, str]:
    """Why each ineligible tool was filtered out: tool id -> reason."""
    reasons = {}
    for tool_id, card in cards.items():
        reason = tool_filter_reason(card, signature, endpoint_columns)
        if reason is not None:
            reasons[tool_id] = reason
    return reasons


def signature_from_metadata(metadata: dict) -> dict:
    """Worker dataset metadata -> the filter signature used above.

    Metadata columns carry `name`, `type` (factor, numeric, integer,
    character, logical), an optional column `role` (time, event,
    event_type, subject_id, visit), `integer_valued`, `min` and `max` for numeric columns
    and, for factors, `levels` and/or `n_levels` (metadata leaves `levels`
    out above 50 levels). The signature keeps the column role, the type and
    integer_valued, min and max (what the role-type predicates read) and counts levels.
    """
    columns = []
    for col in metadata["columns"]:
        entry = {"name": col["name"]}
        if col.get("role"):
            entry["role"] = col["role"]
        else:
            entry["type"] = col.get("type")
            for key in ("integer_valued", "min", "max"):
                if col.get(key) is not None:
                    entry[key] = col[key]
            if col.get("levels") is not None:
                entry["levels"] = len(col["levels"])
            elif col.get("n_levels") is not None:
                entry["levels"] = col["n_levels"]
        columns.append(entry)
    return {"description": metadata.get("description", ""), "columns": columns}


# --------------------------------------------------------------------- BM25


class BM25:
    """Okapi BM25 over one document per tool."""

    def __init__(self, docs: dict[str, list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.tf = {d: Counter(toks) for d, toks in docs.items()}
        self.len = {d: len(toks) for d, toks in docs.items()}
        self.avg_len = sum(self.len.values()) / max(len(docs), 1)
        n = len(docs)
        df = Counter(t for toks in docs.values() for t in set(toks))
        # BM25+ style floor keeps idf positive for very common terms.
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def score(self, query: list[str], doc_id: str) -> float:
        tf, dl = self.tf[doc_id], self.len[doc_id]
        s = 0.0
        for t in query:
            f = tf.get(t, 0)
            if f:
                s += self.idf[t] * f * (self.k1 + 1) / (
                    f + self.k1 * (1 - self.b + self.b * dl / self.avg_len)
                )
        return s


class BM25Search:
    """Filter by data roles, then rank eligible tools with BM25."""

    def __init__(self, cards: dict[str, dict], fields: list[str], filter_roles: bool = True):
        self.cards, self.fields, self.filter_roles = cards, fields, filter_roles
        docs = {
            tool_id: tokenize(" ".join(FIELD_GETTERS[f](card) for f in fields))
            for tool_id, card in cards.items()
        }
        self.bm25 = BM25(docs)

    def search(self, question: str, signature: dict,
               endpoint_columns: list[str] | None = None) -> list[tuple[str, float]]:
        """Rank eligible tools. `endpoint_columns` (optional) adds the endpoint filter;
        it applies only with filter_roles (the unfiltered baseline ignores it)."""
        candidates = (
            eligible_tools(self.cards, signature, endpoint_columns) if self.filter_roles else list(self.cards)
        )
        q = tokenize(question)
        scored = [(t, self.bm25.score(q, t)) for t in candidates]
        # Stable tie-break by tool id so runs are deterministic.
        return sorted(scored, key=lambda x: (-x[1], x[0]))
