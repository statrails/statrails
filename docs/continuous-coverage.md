# Continuous & longitudinal toolkit: coverage map

> Status: **draft**, 2026-12-09. Which continuous-outcome tool cards exist,
> which are deferred, and why. Same ground rules as
> [survival-coverage.md](survival-coverage.md): every tool calls a function
> from an open, published R package, and tools split on **estimand + method**
> ([tool-cards.md](tool-cards.md)).

## Settled for this toolkit

- **One owner per estimand.** The mean difference (t-test), the location
  shift (Wilcoxon / Hodges-Lehmann), the adjusted mean difference (ANCOVA)
  and the per-visit mean difference (MMRM) are separate tools. Each card's
  `when_not_to_use` redirects to the others.
- **Paired data is long.** Paired tools bind `subject_id` + `visit` and pick
  two visit levels with `levels`. The platform pairs the rows
  (`data_roles.paired: true`; see [tool-cards.md](tool-cards.md#paired-data)).
  The difference is always the second level minus the first.
- **One sign rule.** Two-group tools take `reference`, and the estimate is
  the other level minus the reference.
- **Welch by default** for `mean_difference` (the R default). Student's
  pooled t-test is `var_equal: true`.
- **Stratification factors are covariates** in the ANCOVA (no separate
  `strata` role), so `n_per_parameter` counts them.
- **MMRM drops missed visits, not subjects.** Missing outcome rows need
  `na_action: complete_case`. The card explains the missing-at-random
  assumption.

## Cards

**Priority:** P1 = built in TK2. P2 = next. P3 = later or out of v0 scope.
The candidates are from `.artifacts/data/coverage/candidate_tools.csv`
(10 `continuous_longitudinal` rows, plus the two `nonparametric_tests`
rows that TK2 builds).

### Built (P1)

| Card | Estimand | Functions | Independent golden test |
| --- | --- | --- | --- |
| `mean_difference` ✅ | Difference in means, 2 independent groups | `stats::t.test` | Welch/Student by formula; `nlme::gls` (varIdent) |
| `wilcoxon_rank_sum_hl` ✅ | Location shift (Hodges-Lehmann), 2 groups | `stats::wilcox.test` | `coin::wilcox_test` exact; median of pairwise differences |
| `paired_mean_difference` ✅ | Mean within-subject change | `stats::t.test(paired = TRUE)` | Student (1908), `datasets::sleep` (published) |
| `wilcoxon_signed_rank` ✅ | Paired location shift (HL pseudomedian) | `stats::wilcox.test(paired = TRUE)` | `coin::wilcoxsign_test` exact; Walsh averages |
| `ancova_adjusted_mean_difference` ✅ | Covariate-adjusted (LS) mean difference | `stats::lm`, `emmeans::emmeans`, `emmeans::contrast` | Normal equations; `nlme::gls` |
| `mmrm_visit_difference` ✅ | LS mean difference at each visit (MMRM) | `mmrm::mmrm`, `emmeans::emmeans` | `nlme::gls` (corSymm + varIdent), 1e-4 |
| `oneway_anova` ✅ (TK4) | Equality of means, 3+ groups (Welch by default; classic F with `var_equal`) | `stats::oneway.test` | NIST StRD SiRstv certified F (published); Welch (1951) by formula; `onewaytests::welch.test` |
| `kruskal_wallis` ✅ (TK4) | Equality of distributions, 3+ groups (rank test) | `stats::kruskal.test` | Hollander & Wolfe mucociliary example (textbook); `coin::kruskal_test` |

All eight are `draft` until the user signs off on the validation report.

Correlation (Pearson / Spearman / Kendall) moved to the descriptive toolkit as `descriptive.correlation` (TK4).

### Deferred

| Candidate | Estimand | Functions | Priority | Note |
| --- | --- | --- | --- | --- |
| `pairwise_mean_comparisons` | All-pairs / many-to-one adjusted contrasts (Tukey, Dunnett; Dunn after Kruskal-Wallis) | `multcomp::glht`, `emmeans::contrast` | P2 | Many-to-one with an approximate Dunnett adjustment is already the ANCOVA's `adjust: dunnettx`. All-pairs (Tukey) is the gap; `oneway_anova` and `kruskal_wallis` give the overall test only. |
| `lmm_slope_difference` | Difference in rate of change (random-slope LMM) | `lme4::lmer`, `lmerTest`, `nlme::lme` | P2 | lme4 changes `Matrix` in the lock file (TK3 noted this); coordinate before adding. |
| `gee_mean_difference` | Population-averaged mean difference (GEE) | `geepack::geeglm` | P3 | |
| `median_regression_difference` | Adjusted median difference | `quantreg::rq` | P3 | |

Related non-parametric candidates not built (same CSV): `kruskal_wallis`
(P2), `probabilistic_index` (P2), `normality_check` (P2, as a precondition
check), `friedman`, `permutation_test` and `bootstrap_ci` (P3).

## Follow-ups found while building

- **Retrieval tokenization.** "t-test" tokenizes to just `test` (the
  single letter is dropped), so the alias adds only a generic word. Every
  toolkit's search would benefit from keeping such terms (`t-test`,
  `F-test`).
- **Retrieval term weights across toolkits** (D13). Adding toolkits
  reorders survival's own tools on the all-cards corpus (recall@1 0.64 →
  0.60). The gate is now: no cross-toolkit rank-1, and each toolkit's own
  recall unchanged. A search-method change (e.g. per-toolkit IDF) is a
  separate piece of work.
- **SAS reference for MMRM.** No SAS PROC MIXED values were available, so
  MMRM is checked against `nlme::gls` only.
