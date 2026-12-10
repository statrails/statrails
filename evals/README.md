# Evals

StatRails checks tool selection at several levels. Splitting them tells you
whether a failure came from search, from the card text, from how the agent
used the tools, or from how it interpreted the results. The first four run
offline on fixed eval sets; online evals use logs from real use.

| Level | Question | Status |
| --- | --- | --- |
| **Retrieval** | Given a question and a dataset, does `search_tools` put the right tool near the top? | v0.1: `retrieval/` |
| **Selection** | Given the cards search returned, does the client's model pick the right tool and arguments, or correctly decline? | Planned |
| **Trajectory** | Does the agent call the right tools, with the right arguments, in the right order? | Planned |
| **Online** | In real use, where do searches fail, refusals stall, or follow-ups get skipped? | Planned |
| **End-to-end** | Is the final answer, and its interpretation, right? | Planned |

## Retrieval evals

`retrieval/survival.yaml` holds 52 items for the 11 P1 survival cards; `continuous.yaml`, `categorical.yaml` and `descriptive.yaml` cover TK2, TK3 and TK4 (see each toolkit's coverage doc).

### Item format

```yaml
- id: s037
  question: Hazard ratio for treatment on relapse.
  data: trial_cr                     # a data signature defined at the top of the file
  endpoint: [EFS_MONTHS, EFS_STATUS] # optional: the column(s) the question measures
  relevant:                          # graded: 2 = right tool, 1 = acceptable
    - {tool: survival.cs_hr_unadjusted, grade: 2}
    - {tool: survival.fine_gray_unadjusted, grade: 1}
  must_not: [survival.cox_hr_unadjusted]   # confusable wrong answers
  tags: [data_dependent]
  pair: s038                         # same words, different data, different tool
```

- **Data signatures** describe a registered dataset's columns and roles.
  `search_tools` receives the question *and* the dataset, so the same words
  can have different right answers (see the `pair` items).
- **Unanswerable items** (`answerable: false`, empty `relevant`) have no P1
  tool that fits: wish-list analyses, planned tools, unmet preconditions, or
  out-of-scope requests. The right behavior is to say so.
  `acceptable_fallback` lists tools that are a reasonable partial answer.
- **Endpoints** (`endpoint:`, optional) are column names from the item's
  signature, passed to search as `search_tools`' `endpoint_columns` (see
  "Endpoint roles" in `docs/tool-cards.md`). Answerable items carry one:
  the time and event (or event_type) columns for survival, the outcome
  column otherwise. `run_eval.py` reports the server method with and
  without endpoints; the gate (`tests/test_retrieval_eval.py`) requires 0
  cross-toolkit rank-1 items with endpoints. The no-endpoint numbers are
  reported, not gated.
- **Tags** slice the results: `confusable:<pair>`, `data_dependent`,
  phrasing style (`direct`, `lay`, `technical`, `terse`, `indirect`),
  `multi_tool`, `unanswerable`.

### Scoring

| Metric | On | Definition |
| --- | --- | --- |
| Recall@1, Recall@3 | answerable items | Any grade-2 tool in the top k |
| MRR | answerable items | 1 / rank of the first grade-2 tool |
| nDCG@5 | answerable items | Uses grades 2 and 1 |
| Set recall@5 | `multi_tool` items | Share of grade-2 tools in the top 5 |
| Confusion rate | items with `must_not` | A `must_not` tool ranked above every grade-2 tool |
| Abstention | unanswerable vs. answerable | How well the top score separates them (AUC), and the abstention rate at the chosen threshold |

Report every metric overall **and by tag**. A change that helps `technical`
items but hurts `lay` items should be visible.

### What to compare

Search runs in stages, and each stage should be measured on its own:

1. **Data-role filter** (deterministic): drop tools whose required roles the
   dataset can't supply. In v0.1, the filter alone removes 7 `must_not`
   tools (e.g. 1 − KM on competing-risks data), so ranking never sees those
   confusions.
2. **Ranking**, with these candidates:
   - all eligible cards in the model's context, no retrieval (the baseline
     to beat at this catalog size)
   - BM25 over card text
   - embeddings
   - hybrid (BM25 + embeddings)
3. **Re-ranking** on top of the best ranker.

Also measure what is embedded: `description` only, or description +
aliases + `when_to_use`/`when_not_to_use`.

### Running

```sh
python evals/retrieval/run_eval.py          # print results
python evals/retrieval/run_eval.py --save   # also write results/<date>-bm25.json
python -m pytest evals/retrieval            # metric and filter tests
```

### Baseline results (2026-12-04, v0.1 set, 11 cards)

Data-role filter + BM25 (`src/statrails/search.py`, k1 = 1.5, b = 0.75, no
stemming). Single-tool answerable items: n = 42.

| Method | R@1 | R@3 | MRR | Confusion | Abstention AUC |
| --- | --- | --- | --- | --- | --- |
| Filter + random order (exact) | 0.18 | 0.55 | – | – | – |
| BM25, description only | 0.55 | 0.88 | 0.74 | 0.12 | 0.75 |
| BM25, title + aliases + description | **0.64** | **0.95** | **0.79** | 0.25 | 0.73 |
| BM25, + estimand + when_to_use | 0.62 | 0.90 | 0.77 | 0.25 | 0.70 |
| BM25, + when_not_to_use | 0.57 | 0.88 | 0.75 | 0.25 | 0.70 |
| BM25 (+ estimand + when_to_use), **no filter** | 0.57 | 0.88 | 0.73 | 0.38 | 0.65 |

What it shows:

- **The filter is worth having.** Without it, R@1 drops and the
  confusion rate rises from 0.25 to 0.38.
- **Don't index `when_not_to_use` as matching text.** It describes the
  *other* tools' situations, so it pulls the wrong card up. It may still be
  useful as a negative signal for a re-ranker.
- **BM25 does well on technical wording and poorly on plain language.** R@1
  is 0.89 on `technical` items but 0.33 on `lay` and `terse` and 0.38 on
  `indirect`. That gap is the target for embeddings and re-ranking.
- **The remaining confusions are within a family:** KM median / RMST /
  survival at t, unadjusted / adjusted Cox, RMST / RMST difference.
- Differences between the field sets are 1–4 items. Treat them as
  suggestive.

### Caveats

- **These items were written by the author of the cards.** The median item
  shares 50% of its content words with its correct card, and 12 of 45
  answerable items share 75% or more. Most of those are `technical` or
  `terse` items, where shared vocabulary is legitimate. Even so, the set will
  flatter lexical methods. **The most valuable next contribution is items
  written by people who haven't read the cards**, such as statisticians
  writing the questions they actually get.
- 52 items is enough to compare methods roughly, not to separate close ones.
  Treat differences of a few items as noise.

### Checking the eval set

```sh
Rscript evals/retrieval/check_evals.R
```

This checks that the eval set is consistent with the cards: unique IDs, known
tools and signatures, every grade-2 tool's required roles available in the
item's data, at least 3 grade-2 items per tool, valid `pair` links, and
that each item's `endpoint` columns are in its signature and pass every
grade-2 tool's endpoint filter. `--verdicts` prints only the endpoint
filter's `<item> <tool> pass|fail` lines (compared with Python's in
`tests/test_endpoint_filter.py`). It
also prints coverage by tool and tag, the `must_not` tools the data filter
removes, and vocabulary overlap. Run it whenever a card or item changes.

## Selection evals (planned)

StatRails has no agent prompt of its own, but tool choice still happens:
the client's model (Claude, GPT or whatever the harness runs) reads the
cards `search_tools` returns and picks one. The card text is, in effect,
that model's prompt. Selection evals test whether the cards let it choose
correctly. They are the main way to **evaluate the card descriptions
themselves**.

They follow the RAG triad, with an answer key where one exists:

| Triad component | StatRails version | Scoring |
| --- | --- | --- |
| Context relevance | Is the right tool in the top k? | The retrieval evals (answer key, no judge) |
| Groundedness | Reading only the returned cards, does the model pick the right tool, and justify it from what the cards say? | Selection accuracy against the answer key; an LLM judge only checks the justification against the card text |
| Answer relevance | Do the chosen tool and its arguments (`tau`, `cause`, `alternative`, `strata`, `reference`) answer the question? On unanswerable items, does the model decline? | Answer key plus argument checks |

### Design

- **Two contexts per item.** *Realistic:* the actual top k from search.
  *Controlled:* the grade-2 tool(s) plus the item's `must_not` confusers, in
  shuffled order. The controlled context isolates description quality from
  retrieval quality.
- **Task.** Given the question, the data signature and the cards, return a
  tool and its arguments, or say that nothing fits.
- **Several client models,** including a small one. Users bring their own
  model, and vague cards fail first on small models.
- **Combine the stages.** P(correct) = P(right tool in top k) ×
  P(selected | in top k). This is how to choose k: a larger k helps
  retrieval but gives the selecting model more chances to go wrong.
- **The "all cards in context" baseline** is the same harness with k = all
  eligible cards.

### Evaluating card fields

Cards do two jobs that need different text:

- **Being found** depends on matching the user's words. The BM25 baseline
  shows that indexing `when_not_to_use` *hurts* retrieval, because it
  describes the other tools' situations.
- **Being chosen** depends on telling neighbors apart, where
  `when_not_to_use`, the estimand summary and the interpretation guide
  should help.

So the indexed fields and the fields shown to the selecting model may
differ. Field ablations measure each field's value: drop one field from the
displayed cards and measure the change in selection accuracy on the
controlled context.

## Trajectory evals (planned)

Retrieval evals check one search. Trajectory evals check the sequence of
calls an agent makes:

- **Required follow-ups:** after `cox_hr_*`, the agent runs `ph_check`
  before reporting. If PH fails, it moves to `rmst_difference` or stratifies.
- **Refusals:** on `needs_decision` (missing values), the agent asks the user
  or calls again with an explicit `na_action`. It never retries silently.
- **Multi-tool requests:** "the standard OS efficacy summary" means
  `km_median` + `logrank` + `cox_hr_unadjusted` (+ `ph_check`).
- **Arguments:** one-sided `alternative`, `strata`, `tau`, `cause` and
  `reference` match the question.

The cards already encode most expected trajectories in `follow_ups` and
`when_not_to_use`. Items tagged `trajectory_seed` in the retrieval set are
starting points.

## Online evals (planned)

Offline evals use questions we wrote. Online evals learn from real use. The
limit to design around: **the server sees every tool call but none of the
conversation.**

### What the server will record

One structured event per MCP tool call, linked to the provenance record for
`run_tool` calls:

| Call | Recorded |
| --- | --- |
| `check_status` / `register_data` | Worker and dataset state, schema version, validation failures |
| `search_tools` | The agent's query text, dataset ID, tools removed by the data filter, ranked results with scores |
| `run_tool` | Tool ID and version, role bindings, arguments, `na_action`, input data hash, environment, outputs, warnings, refusals (`needs_decision`, failed preconditions), errors, run time |
| Every call | Session ID, sequence number, timestamp, user/token, worker |

### What it won't see

- **The user's original question.** `search_tools` receives the agent's
  rewording.
- **The final answer** the agent gave, and whether the user accepted it.
- **Work done outside StatRails,** such as the agent abandoning the tools
  and writing its own code.

### Signals from the logs

Implicit feedback, as search engines use click logs:

| Signal | What it suggests |
| --- | --- |
| **Search → run conversion,** and the rank of the tool that was run | Real-world retrieval labels. A search with no run is a likely miss. |
| **Reformulation:** several searches in quick succession with reworded queries | Search failed for the first query |
| **Argument thrashing:** the same tool rerun with changed arguments | The card's arguments are unclear |
| **After a refusal** (`needs_decision`, failed precondition): resolved, switched tools, or abandoned | Preconditions too strict, unclear refusal messages, or cards attracting the wrong data |
| **Follow-up compliance:** e.g. `ph_check` run after `cox_hr_*` | Trajectory quality on real use, from the cards' `follow_ups` |
| **Low top score or no run,** clustered by query | Unmet demand; prioritizes new cards and the wish list |
| **Errors and run time** by tool and version | Regressions after card or environment changes |

### Growing the eval set from real queries

Logged queries are the "questions not written by the card author" that the
retrieval set needs. With an LLM judge plus human review to label them, they
become new retrieval and selection items, which also reduces the vocabulary
overlap between the set and the cards.

### Getting closer to "was the question answered correctly?"

The server can't know this from tool calls alone. Three additions narrow
the gap:

1. **An optional `user_question` parameter on `search_tools`,** described
   as the user's request, verbatim. It gives real questions instead of the
   agent's rewording.
2. **A way to record the interpretation:** a `record_interpretation` tool,
   or a field on a follow-up call. The provenance design already stores the
   AI's interpretation next to the raw results, but the server only receives
   it if the agent sends it. With it, an offline LLM judge can check the
   interpretation against the outputs and the card's interpretation guide:
   groundedness, measured on real use.
3. **Reviewer sign-off as labels.** In regulated settings a statistician
   reviews the exported script and results anyway. Recording "approved" or
   "corrected" turns each review into a high-quality label.

### Privacy

Data stays on the worker, but metadata does not: column names, filter values
and query text can be sensitive.

- Usage data reported back to the project is **opt-in and aggregated**.
- Logs **redact or hash filter values** by default.
- **Self-hosted servers keep their logs local.**

These choices shape the `search_tools` parameters and the provenance schema,
so they should be settled before the server API is fixed.
