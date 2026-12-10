# Descriptive toolkit: coverage map

> Status: **draft**, 2026-12-10. Which descriptive tool cards exist, which
> are deferred, and why. Same ground rules as
> [survival-coverage.md](survival-coverage.md): every tool calls a function
> from an open, published R package (or base R), and tools split on
> **estimand + method** ([tool-cards.md](tool-cards.md)).

## Settled for this toolkit

- **Describe, don't compare.** Descriptive tools give summaries, not tests
  or effect estimates. A p-value or a contrast belongs to the testing
  toolkits (continuous, categorical), and each card's `when_not_to_use`
  redirects there.
- **One owner per number.** `baseline_characteristics` ("Table 1") has no
  calls of its own: it composes the summaries, the p-value owners and
  `standardized_mean_difference` through `run_subtool`, so each number
  equals that tool's own output (see "Composition" in
  [tool-cards.md](tool-cards.md)).
- **Baseline p-values are off by default** (`p_values: none`). In a
  randomized trial they test randomization, not balance (CONSORT); SMDs are
  the balance measure.
- **Missing values.** Summaries accept `available_case` (each variable uses
  its own non-missing values and reports `n_missing`); tests and SMDs inside
  the baseline table use that variable's complete cases and report their n.
- **The `variable` role** binds one or more columns to describe; it is not
  an outcome, so the endpoint filter does not apply to it.

## Cards

### Built (P1, TK4)

| Card | Estimand | Functions | Independent golden test |
| --- | --- | --- | --- |
| `summary_continuous` ✅ | n, missing, mean (SD), median [Q1, Q3], min, max; optional CI for the mean or median | `stats::sd`, `stats::quantile`, `stats::t.test` (mean CI), `DescTools::MedianCI` (median CI) | Formulas; a published table; `Hmisc`, `DescTools` |
| `summary_categorical` ✅ | n (%) per level, by group / visit | `base::table` | Formulas and hand counts; `tableone` |
| `correlation` ✅ | Pearson r, Spearman rho, Kendall tau with CI | `stats::cor.test` | Formulas (Fisher z); a published example; `Hmisc::rcorr` |
| `standardized_mean_difference` ✅ | SMD between 2+ groups (Austin; Yang & Dalton for categorical) | `stats::var`, `smd::smd` | Austin 2009 / Yang & Dalton 2012 formulas; `tableone` |
| `shift_table` ✅ | Category at one visit × category at a later visit, by group | `base::table` | Agresti 2×2 (approval ratings); a hand-counted 3×3 by arm |
| `baseline_characteristics` ✅ | "Table 1": the above composed, with optional p-values and SMDs | (subtools only) | `tableone` 0.13.2; Mann-Whitney by formula |

All six are **draft**.

### Wish list (not built)

| Analysis | Why not yet | Nearest built tool |
| --- | --- | --- |
| Missingness summary / pattern | Planned in TK5 (missing data) | — |
| Cohen's d / Hedges' g as an effect size | An effect estimate for an outcome, not a balance measure; needs its own card | `standardized_mean_difference` |
| Intraclass correlation (agreement) | Different estimand from correlation; needs a package choice (e.g. `irr`, `psych`) | `correlation` |
| Stuart-Maxwell / Bowker tests on a shift table | Tests belong to the categorical toolkit | `shift_table` |
| Weighted Table 1 (survey / IPW weights) | Needs weights as a role across all subtools | `baseline_characteristics` |
| Geometric mean and CV | Small; add as `summary_continuous` options | `summary_continuous` |

## Retrieval

`evals/retrieval/descriptive.yaml` holds 35 items. Recall@1 on the
descriptive cards with endpoints is 0.81 (floor 0.76). Two items rank
another toolkit's tool first even with endpoints and are allowed as known
(`KNOWN_CROSS_TOOLKIT`, approved 2026-12-10): d004 ("Mean FEV1 at each visit
by arm" → MMRM) and d007 ("Average age." → t-test). Without endpoints,
survival s002 ("How long do patients typically live? … a single number with
a confidence interval") ranks `baseline_characteristics` first; that ranking
is reported, not gated.
