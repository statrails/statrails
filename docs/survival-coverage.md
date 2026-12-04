# Survival toolkit: coverage map

> Status: **draft**, 2026-12-04. Proposes which survival tool cards to write,
> and in what order.

## Ground rules

- **Every tool calls a function from an open, published R or Python
  package** (e.g. `survival`, `survRM2`, `cmprsk`, `lifelines`). StatRails
  does not ship its own statistical implementations for now.
- An analysis with no such package function goes on the [wish list](#wish-list)
  instead of becoming a tool.
- Tools follow the granularity rule in [tool-cards.md](tool-cards.md): split
  on **estimand + method**; sidedness, stratification, test variant and
  overall-vs-by-group are arguments or optional roles.

## Settled for this toolkit

- **Adjustment splits tools in every hazard-ratio family** (Cox, competing
  risks, recurrent events), so each comes as an `_unadjusted` / `_adjusted`
  pair. Adjusted HRs are conditional estimands.
- **A numeric predictor uses the same Cox card as a group comparison.** The
  interpretation guide covers both "vs. reference" and "per 1-unit
  increase".
- **No automatic binning of numeric predictors.** KM curves, log-rank tests
  and similar tools need a grouping column. If the user wants groups from a
  numeric variable (e.g. age quartiles), that is a declared, logged
  derivation, never a cutpoint chosen silently by the tool.
- **1 − KM is not cumulative incidence when competing events exist.**
  `km_survival_at_t` has a `scale` argument for 1 − S(t), but redirects to
  `cuminc_at_t` when competing events are present.

## Proposed cards

**Priority:** **P1**: write now (the first retrieval eval set is built on
these). **P2**: next. **P3**: later or out of v0 scope. ✅ = drafted.

### Kaplan-Meier and descriptive

| Card | Estimand | Function | Priority |
| --- | --- | --- | --- |
| `km_median` ✅ | Median survival time | `survival::survfit` | P1 |
| `km_survival_at_t` ✅ | S(t) at a landmark time (or 1 − S(t) via `scale`) | `summary(survfit, times=)` | P1 |
| `rmst` ✅ | Restricted mean survival time up to τ | `survival::survfit` (`rmean`) | P1 |
| `rmst_difference` ✅ | Difference / ratio of RMST between 2 groups | `survRM2::rmst2` | P1 |
| `followup_median` | Median follow-up (reverse KM) | `survival::survfit` with reversed censoring | P2 |

### Tests of curve equality

| Card | Estimand | Function | Priority |
| --- | --- | --- | --- |
| `logrank` ✅ | Equality of survival curves | `survival::survdiff` | P1 |
| `weighted_logrank` | Equality, weighting early or late events (Fleming-Harrington) | `survival::survdiff(rho=)`; package for full G(ρ,γ) to confirm | P3 |
| `maxcombo` | Equality, robust to non-proportional hazards | package to confirm (`nph`, `simtrial`) | P3 |

### Cox models

| Card | Estimand | Function | Priority |
| --- | --- | --- | --- |
| `cox_hr_unadjusted` ✅ | Marginal HR (vs. reference, or per unit) | `survival::coxph` | P1 |
| `cox_hr_adjusted` ✅ | Conditional (covariate-adjusted) HR | `survival::coxph` | P1 |
| `ph_check` ✅ | Evidence against proportional hazards | `survival::cox.zph` | P1 |
| `cox_subgroup_interaction` | Treatment × subgroup interaction | `survival::coxph` with interaction | P2 |
| `cox_concordance` | Harrell's C (discrimination) | `survival::concordance` | P2 |
| `cox_model_comparison` | Nested LRT / AIC between Cox models | `anova.coxph`, `stats::AIC` | P3 |

### Competing risks

| Card | Estimand | Function | Priority |
| --- | --- | --- | --- |
| `cuminc_at_t` ✅ | Cumulative incidence of a cause at t (Aalen-Johansen) | `survival::survfit` with a multi-state event | P1 |
| `fine_gray_unadjusted` ✅ | Subdistribution HR | `survival::finegray` + `coxph` | P1 |
| `cs_hr_unadjusted` ✅ | Cause-specific HR | `survival::coxph` (other causes censored) | P1 |
| `gray_test` | Equality of cumulative incidence curves | `cmprsk::cuminc` | P2 |
| `fine_gray_adjusted` | Adjusted subdistribution HR | `survival::finegray` + `coxph` | P2 |
| `cs_hr_adjusted` | Adjusted cause-specific HR | `survival::coxph` | P2 |
| `cr_median` | Time at which the CIF reaches 0.5 | package function to confirm; else wish list | P3 |
| `cr_rmtl` | Restricted mean time lost to a cause | package function to confirm; else wish list | P3 |

### Recurrent events

| Card | Estimand | Function | Priority |
| --- | --- | --- | --- |
| `recurrent_lwyy_unadjusted` / `_adjusted` | Marginal rate ratio (Lin-Wei-Yang-Ying) | `survival::coxph` with `cluster(id)` | P2 |
| `recurrent_ag_unadjusted` / `_adjusted` | Intensity ratio (Andersen-Gill) | `survival::coxph`, counting-process data | P3 |

### Also worth adding

| Card | Estimand | Function | Priority |
| --- | --- | --- | --- |
| `aft_model` | Time ratio (accelerated failure time; Weibull, log-normal) | `survival::survreg` | P2 |
| `cox_time_varying_effect` | HR that changes over time | `survival::coxph` with `tt()` or step functions | P2 (natural follow-up to a failed `ph_check`) |
| `landmark_survival` | Survival conditional on being event-free at a landmark | `survival::survfit` on the landmark set | P3 |
| `event_rate_person_time` | Events per person-time | `stats::glm` (Poisson, offset) | P3 |
| `interval_censored_survival` | Survival with interval-censored times | `icenReg` | P3 |
| `mediation_survival` | Natural direct / indirect effects | package to confirm | Out of v0 (causal toolkit) |

## Wish list

Analyses worth having that **no open package function covers** (or none has
been confirmed yet). They stay here until a suitable package exists or we
decide to write and validate our own implementation.

| Analysis | Why it's wanted | Blocker |
| --- | --- | --- |
| Difference in KM medians, with CI | Commonly requested alongside medians in trial reports | No standard package function; would need a bootstrap or a published variance formula implemented by us |

Candidates move here from the tables above if their "package to confirm"
turns out to have no answer.

## Why these P1 cards

The 11 P1 cards (all drafted) cover the core of a typical
oncology efficacy analysis, and they include the pairs agents most often
confuse. Those pairs are what make a retrieval eval informative:

| Confusable pair | The question that separates them |
| --- | --- |
| `logrank` vs. `cox_hr_unadjusted` | A p-value only, or the size of the effect? |
| `cox_hr_unadjusted` vs. `cox_hr_adjusted` | Is the HR conditional on covariates? |
| `km_median` vs. `rmst` | Is the median reached? Are hazards proportional? |
| `rmst` vs. `rmst_difference` | Describing one curve, or comparing two? |
| `km_survival_at_t` (`scale = failure`) vs. `cuminc_at_t` | Are there competing events? |
| `fine_gray_unadjusted` vs. `cs_hr_unadjusted` | Prediction of absolute risk, or the effect on one cause's hazard? |
| `cox_hr_*` vs. `ph_check` | Estimating the effect, or checking the model? |
