# Shared helpers for the categorical toolkit (toolkits/categorical/).
#
# Every helper here is plain R (no StatRails runtime calls such as
# stop_runtime), so exported scripts can inline it with script_helpers().
# Each tool's computation lives in a <tool>_core(data, roles, args) function
# that both the run (run_<tool>) and the exported script call, so the two
# cannot drift apart. run_<tool> does the argument checks that need
# stop_runtime before calling the core.

# Event counts per stratum for a binary outcome and a 2-level group. The
# comparison is the group's second level, the reference its first (after
# relevel_reference). Without strata there is one stratum, "overall".
cat_counts <- function(event, group, strata = NULL) {
  lv <- levels(group)
  s <- if (is.null(strata)) factor(rep("overall", length(event))) else interaction(strata, drop = TRUE, sep = "/")
  k <- levels(s)
  one <- rep(1, length(event))
  tally <- function(l, w) as.numeric(vapply(k, function(j) sum(w[group == l & s == j]), numeric(1)))
  list(reference = lv[1], comparison = lv[2], strata = k, stratified = !is.null(strata),
       x1 = tally(lv[2], event), n1 = tally(lv[2], one), x0 = tally(lv[1], event), n0 = tally(lv[1], one))
}

# The 2x2 table of one stratum: rows comparison, reference; columns event, no event.
cat_2x2 <- function(cc, k = 1) {
  matrix(c(cc$x1[k], cc$x0[k], cc$n1[k] - cc$x1[k], cc$n0[k] - cc$x0[k]), 2,
         dimnames = list(group = c(cc$comparison, cc$reference), outcome = c("event", "no_event")))
}

# One output row for a two-group contrast (RD, RR, OR).
cat_contrast_row <- function(cc, estimate, lcl, ucl, p_value, method) {
  data.frame(
    comparison = cc$comparison, reference = cc$reference,
    n_comparison = as.integer(sum(cc$n1)), events_comparison = as.integer(sum(cc$x1)),
    p_comparison = sum(cc$x1) / sum(cc$n1),
    n_reference = as.integer(sum(cc$n0)), events_reference = as.integer(sum(cc$x0)),
    p_reference = sum(cc$x0) / sum(cc$n0),
    estimate = unname(estimate), lcl = unname(lcl), ucl = unname(ucl), p_value = unname(p_value),
    method = method, n_strata = length(cc$strata),
    stringsAsFactors = FALSE
  )
}

# Score intervals (SCAS or Miettinen-Nurminen) for RD or RR via ratesci,
# stratified when the counts are. Returns list(estimate, lcl, ucl, p_value).
cat_score_ci <- function(cc, contrast, method, conf_level, weighting) {
  skew <- method == "scas"
  rr_tang <- if (contrast == "RR" && method == "mn") FALSE else NULL
  r <- if (cc$stratified) {
    ratesci::scoreci(x1 = cc$x1, n1 = cc$n1, x2 = cc$x0, n2 = cc$n0, contrast = contrast, level = conf_level,
                     skew = skew, rr_tang = rr_tang, stratified = TRUE, weighting = weighting)
  } else {
    ratesci::scoreci(x1 = cc$x1, n1 = cc$n1, x2 = cc$x0, n2 = cc$n0, contrast = contrast, level = conf_level,
                     skew = skew, rr_tang = rr_tang)
  }
  e <- r$estimates
  list(estimate = e[1, "est"], lcl = e[1, "lower"], ucl = e[1, "upper"], p_value = r$pval[1, "pval2sided"])
}

# association_test: the test `auto` picks. Chi-square when Cochran's rule
# holds for the outcome x group table (every expected count >= 1, at most 20%
# below 5), else Fisher's exact test. Also used in the tool's call conditions.
assoc_choose_test <- function(test, outcome, group) {
  if (test != "auto") return(test)
  tab <- table(droplevels(factor(outcome)), droplevels(factor(group)))
  expct <- outer(rowSums(tab), colSums(tab)) / sum(tab)
  if (all(expct >= 1) && mean(expct < 5) <= 0.2) "chisq" else "fisher"
}

# ---------------------------------------------------------------------------
# Runtime-side helpers (not inlined into scripts).

# A script_<tool>(ctx) function for a tool whose computation is `core`: the
# exported script relevels the group like the run did (if `relevel` is TRUE),
# inlines the core and its helpers, and calls it with the run's arguments.
cat_script <- function(core, helpers, relevel = TRUE) {
  force(core); force(helpers); force(relevel)
  function(ctx) {
    code <- c(
      if (relevel) script_relevel(ctx, ctx$roles$group, ctx$args$reference),
      sprintf("args <- %s", script_lit(ctx$args)),
      sprintf("result <- %s(data, roles, args)", core)
    )
    list(helpers = c(helpers, core), code = paste(code, collapse = "\n"))
  }
}

# Refuses a method that cannot be stratified when strata are bound.
cat_require_unstratified <- function(roles, method, allowed) {
  if (!is.null(roles$strata) && !(method %in% allowed)) {
    stop_runtime("invalid_arguments", sprintf(
      "method = '%s' cannot be stratified; with strata use method %s.", method, paste(sprintf("'%s'", allowed), collapse = " or ")))
  }
}
