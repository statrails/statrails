# Categorical toolkit: coverage map

> Status: **draft**, 2026-12-09. Which categorical-outcome tool cards exist
> (binary, count, ordinal), which are deferred, and why. Same ground rules
> as [survival-coverage.md](survival-coverage.md): every tool calls a
> function from an open, published R package, and tools split on
> **estimand + method** ([tool-cards.md](tool-cards.md)).

## Settled for this toolkit

- **One owner per estimand.** The risk difference, risk ratio and odds
  ratio are separate tools, as are their covariate-adjusted versions. An
  adjusted *marginal* risk difference or ratio (g-computation) is a
  different estimand from the *conditional* odds ratio of a logistic
  model, so it is a different tool. Each card's `when_not_to_use`
  redirects to the others.
- **Stratification is an optional `strata` role, not a separate tool.** The
  Mantel-Haenszel odds ratio, CMH test and Breslow-Day test live in
  `odds_ratio`; `risk_ratio` and `risk_difference` give stratified score
  intervals; `association_test` gives the CMH general-association test.
- **Adjusted and unadjusted are separate tools**, as in survival: the rate
  ratios (Poisson, negative binomial) and the proportional-odds OR each
  have `_unadjusted` and `_adjusted`. An `_unadjusted` rate ratio takes no
  `strata`; a stratified rate ratio is adjusted, so the card redirects
  there with the stratum as a covariate.
- **Outcome types are declared and checked.** `binary` (2-level factor,
  logical or numeric 0/1), `count` (whole numbers >= 0) and `ordinal`
  (factor with 3 or more levels, in declared order) are platform role
  types ([tool-cards.md](tool-cards.md)). The worker sends numeric
  `min`/`max` so the server can check them before dispatch.
- **The event level is explicit.** Binary tools take `outcome_level`
  (default: the second level), and the output names it.
- **Score intervals by default.** RD and RR default to `method = scas`
  (ratesci's skewness-corrected asymptotic score; `mn` is
  Miettinen-Nurminen). Each card's argument docs give the SAS equivalent.
- **Conditional calls.** A tool's traced R calls may depend on its
  arguments (e.g. `logistf::logistf` only when `firth: true`,
  `sandwich::vcovHC` only with `robust_se: true`). The audit card lists
  the calls that didn't apply to a run as "not applicable".
- **Model checks warn or redirect, they don't silently switch.** Poisson
  tools test for overdispersion and point to the negative binomial tool;
  logistic models refuse complete separation unless `firth: true`; the
  proportional-odds tools test the assumption per variable and warn.
- **EPV uses the rarer outcome level** (events per variable for binary
  outcomes).
- **One row per subject.** There is no frequency-weight role; published
  tables are expanded to rows (golden tests do this inline).

## Cards

**Priority:** P1 = core, P2 = next, P3 = later or out of v0 scope. The
candidates are from `.artifacts/data/coverage/candidate_tools.csv` (open
sources only). TK3 built P1 + P2 + `trend_test` (P3).

### Built

| Card | Outcome | Estimand | Functions | Independent golden test |
| --- | --- | --- | --- | --- |
| `proportion_ci` | binary | Single proportion (overall or by group) | `stats::prop.test`, `stats::binom.test`, `DescTools::BinomCI` | Newcombe (1998a) published limits; `binom` |
| `risk_difference` | binary | Difference of two proportions | `ratesci::scoreci`, `ratesci::moverci`, `stats::prop.test` | Newcombe (1998b) published examples |
| `risk_ratio` | binary | Ratio of two proportions | `ratesci::scoreci`, `ratesci::moverci`, `DescTools::BinomRatioCI` | Fagerland & Newcombe published limits |
| `odds_ratio` | binary | Odds ratio (Fisher, MH, Breslow-Day) | `DescTools::OddsRatio`, `stats::fisher.test`, `stats::mantelhaen.test`, `DescTools::BreslowDayTest` | `epitools`; `datasets::UCBAdmissions` |
| `association_test` | factor | Independence of two factors (chi-square, Fisher, CMH) | `stats::chisq.test`, `stats::fisher.test`, `stats::mantelhaen.test` | Fisher (1935) tea tasting; Agresti (2007) Table 2.5 |
| `trend_test` | binary | Linear trend across ordered groups (Cochran-Armitage) | `stats::prop.trend.test` | Agresti (2002) Section 3.4.6 |
| `paired_proportions` | binary (paired) | Difference of paired proportions + McNemar | `ratesci::scorepairci`, `stats::mcnemar.test`, `exact2x2::exact2x2` | Agresti (2002) Table 10.1 (presidential approval) |
| `logistic_or_adjusted` | binary | Conditional OR, covariate-adjusted (ML or Firth) | `stats::glm`, `logistf::logistf` | Hosmer & Lemeshow Table 2.2; base-R Firth IRLS |
| `marginal_risk_difference` | binary | Adjusted marginal RD (g-computation) | `stats::glm`, `marginaleffects::avg_comparisons` | Analytic delta method; bootstrap |
| `marginal_risk_ratio` | binary | Adjusted marginal RR (g-computation) | `stats::glm`, `marginaleffects::avg_comparisons` | Analytic delta method; bootstrap |
| `rate_ci` | count | Event rate per person-time | `stats::poisson.test` | Garwood closed form |
| `poisson_rate_ratio_unadjusted` | count | Rate ratio | `stats::glm` (poisson) | Ratio of rates; `glmmTMB` |
| `poisson_rate_ratio_adjusted` | count | Adjusted rate ratio (optional robust SE) | `stats::glm`, `sandwich::vcovHC` | `glmmTMB`; HC0 by hand |
| `negbin_rate_ratio_unadjusted` | count | Rate ratio, overdispersed counts | `MASS::glm.nb` | `glmmTMB` (nbinom2) |
| `negbin_rate_ratio_adjusted` | count | Adjusted rate ratio, overdispersed counts | `MASS::glm.nb` | `glmmTMB` (nbinom2), coefficients and theta |
| `proportional_odds_or_unadjusted` | ordinal | Cumulative OR | `ordinal::clm` | `MASS::polr` |
| `proportional_odds_or_adjusted` | ordinal | Adjusted cumulative OR | `ordinal::clm` | Christensen's `ordinal` tutorial, wine example (published) |

All 17 are `draft` until the user signs off on the validation report.
The references are computed offline by
`.artifacts/scripts/categorical_20261209_230000_golden_references.R` in a
scratch environment, so reference-only packages (epitools, binom, glmmTMB,
Exact) stay out of the runtime.

### Wish list (not built)

| Candidate | Estimand | Functions | Note |
| --- | --- | --- | --- |
| Binary GLMM | Conditional OR with random effects | `lme4::glmer`, `glmmTMB` | P3. lme4 changes `Matrix` in the lock file. |
| GEE for binary / count outcomes | Population-averaged OR / RR | `geepack::geeglm` | Unanswerable eval item k054. |
| Zero-inflated / hurdle counts | Rate ratio with excess zeros | `pscl`, `glmmTMB` | P3. Unanswerable eval item k052. |
| Multinomial logistic | Relative risk ratios, unordered outcome | `nnet::multinom` | P3. Unanswerable eval item k053. |
| Frequency-weight role | Analyses on aggregated tables (one row per cell) | (platform) | Data is one row per subject for now. |
| Barnard's test | Unconditional exact test, 2x2 | `exact2x2::uncondExact2x2`, `Exact` | Unanswerable eval item k051. |
| One-sided / non-inferiority margins | NI or superiority tests for RD, RR, OR | `ratesci::scoreci(delta = )` | Unanswerable eval item k050. |
| Cramér's V and other effect sizes | Association strength | `DescTools::CramerV` | Unanswerable eval item k049; may belong to the descriptive toolkit. |

## Datasets

`src/statrails/worker/datasets.yaml` registers three teaching datasets:

- `birthwt` (MASS::birthwt), binary: `low`, `smoke`, `race`, `ht`, `ui` as
  labelled factors, plus `ftv_cat` (0, 1, 2+ visits), an ordered grouping
  for trend tests.
- `quine` (MASS::quine), count: `Days` absent, overdispersed.
- `wine` (ordinal::wine), ordinal: 5-level bitterness `rating`.

## Retrieval

`evals/retrieval/categorical.yaml`: 61 items (55 answerable, 6
unanswerable). Every answerable item carries an `endpoint:`. The set includes
confusables within the toolkit (OR vs RR vs RD, marginal vs conditional,
chi-square vs trend, Poisson vs negative binomial, binary vs ordinal) and
across toolkits (k046 "proportion alive at 12 months" belongs to survival;
k047/k048 to continuous). Measured 2026-12-09
(`results/20261209-categorical-bm25.json`):

| Corpus | recall@1 | recall@3 |
| --- | --- | --- |
| Categorical cards only, with endpoints (gated: floor 0.66) | 0.71 | 0.89 |
| All toolkits, with endpoints | 0.71 | 0.95 |
| All toolkits, no endpoints | 0.64 | 0.91 |

Cross-toolkit rank-1 with endpoints: 0. Most misses are adjusted vs
unadjusted pairs (both near the top). The ranker can't use whether the
question names covariates.

**Known limit:** a whole-number column with `min >= 0` (e.g. age in years)
is a candidate for count outcomes as well as numeric ones, so an endpoint
like `[AGE]` does not separate continuous from count tools (item k047).
