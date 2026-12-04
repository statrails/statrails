# Evals

StatRails checks tool selection at three levels. Splitting them tells you
whether a failure came from search, from how the agent used the tools, or
from how it interpreted the results.

| Level | Question | Status |
| --- | --- | --- |
| **Retrieval** | Given a question and a dataset, does `search_tools` put the right tool near the top? | v0.1: `retrieval/` |
| **Trajectory** | Does the agent call the right tools, with the right arguments, in the right order? | Planned |
| **End-to-end** | Is the final answer, and its interpretation, right? | Planned |

## Retrieval evals

`retrieval/survival.yaml` holds 52 items for the 11 P1 survival cards.

### Item format

```yaml
- id: s037
  question: Hazard ratio for treatment on relapse.
  data: trial_cr                     # a data signature defined at the top of the file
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
item's data, at least 3 grade-2 items per tool, and valid `pair` links. It
also prints coverage by tool and tag, the `must_not` tools the data filter
removes, and vocabulary overlap. Run it whenever a card or item changes.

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
