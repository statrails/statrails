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

# Binary-outcome GLM pieces shared by logistic_or_adjusted and the marginal
# (g-computation) tools. The model is `.outcome_event ~ exposure + covariates`
# with .outcome_event = outcome_event(outcome, outcome_level) (TRUE = event).
cat_logit_data <- function(data, roles, args) {
  data$.outcome_event <- as.integer(outcome_event(data[[roles$outcome]], args$outcome_level))
  data
}

cat_logit_formula <- function(roles) {
  stats::as.formula(paste(".outcome_event ~", paste0("`", c(roles$exposure, roles$covariate), "`", collapse = " + ")),
                    env = globalenv())
}

# TRUE for the model-matrix columns of `X` (intercept dropped) that come
# from the variable `col` of formula `f`.
cat_term_is <- function(X, f, col) {
  labs <- attr(stats::terms(f), "term.labels")
  idx <- which(labs %in% c(col, paste0("`", col, "`")))
  (attr(X, "assign") %in% idx)[-1]
}

# ---------------------------------------------------------------------------
# Runtime-side helpers (not inlined into scripts).

# A script_<tool>(ctx) function for a tool whose computation is `core`: the
# exported script relevels the `relevel` role ("group" if TRUE, a role name,
# or FALSE for none) like the run did, inlines the core and its helpers, and
# calls it with the run's arguments.
cat_script <- function(core, helpers, relevel = TRUE) {
  force(core); force(helpers)
  role <- if (isTRUE(relevel)) "group" else if (is.character(relevel)) relevel else NULL
  function(ctx) {
    code <- c(
      if (!is.null(role)) script_relevel(ctx, ctx$roles[[role]], ctx$args$reference),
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

# ---------------------------------------------------------------------------
# g-computation shared by the marginal tools (plain R: inlined into scripts).
# One row per non-reference exposure level: the average predicted risk with
# every subject set to that level vs. to the reference, contrasted as a
# difference or (args$contrast = "ratio") a ratio with a log-scale interval.
marginal_contrast_core <- function(data, roles, args) {
  d <- cat_logit_data(data, roles, args)
  fit <- stats::glm(cat_logit_formula(roles), family = stats::binomial(), data = d)
  x <- d[[roles$exposure]]
  ref <- levels(x)[1]
  risk <- function(l) {
    cf <- d
    cf[[roles$exposure]] <- factor(rep(l, nrow(d)), levels = levels(x))
    mean(stats::predict(fit, newdata = cf, type = "response"))
  }
  vc <- if (args$vcov == "model") TRUE else args$vcov
  ratio <- args$contrast == "ratio"
  rows <- lapply(levels(x)[-1], function(l) {
    ac <- marginaleffects::avg_comparisons(
      fit, newdata = d, variables = stats::setNames(list(c(ref, l)), roles$exposure),
      comparison = if (ratio) "lnratioavg" else "difference", vcov = vc, conf_level = args$conf_level)
    ac <- as.data.frame(ac)
    tr <- if (ratio) exp else identity
    data.frame(comparison = l, reference = ref, risk_comparison = risk(l), risk_reference = risk(ref),
               estimate = tr(ac$estimate), se = ac$std.error, lcl = tr(ac$conf.low), ucl = tr(ac$conf.high),
               p_value = ac$p.value, scale = if (ratio) "log" else "difference", vcov = args$vcov,
               n_total = nrow(d), events = as.integer(sum(d$.outcome_event)), stringsAsFactors = FALSE)
  })
  do.call(rbind, rows)
}

# ---------------------------------------------------------------------------
# Count models shared by the Poisson and negative binomial rate-ratio tools
# (plain R: inlined into scripts). The model is
#   outcome ~ exposure + covariates [+ offset(log(person_time))]
# fitted by stats::glm (poisson) or MASS::glm.nb; one row per term
# (intercept dropped), exponentiated to rate ratios.
count_model_core <- function(data, roles, args) {
  d <- data
  rhs <- paste0("`", c(roles$exposure, roles$covariate), "`")
  if (!is.null(roles$person_time)) {
    d$.log_person_time <- log(d[[roles$person_time]])
    rhs <- c(rhs, "offset(.log_person_time)")
  }
  f <- stats::as.formula(paste0("`", roles$outcome, "` ~ ", paste(rhs, collapse = " + ")), env = globalenv())
  X <- stats::model.matrix(f, d)
  nb <- args$family == "negbin"
  fit <- if (nb) MASS::glm.nb(f, data = d) else stats::glm(f, family = stats::poisson(), data = d)
  robust <- isTRUE(args$robust_se)
  V <- if (robust) sandwich::vcovHC(fit, type = args$robust_type) else stats::vcov(fit)
  coef <- stats::coef(fit)[-1]
  se <- sqrt(diag(V))[-1]
  ci_type <- if (robust) "wald" else args$ci
  z <- stats::qnorm(1 - (1 - args$conf_level) / 2)
  ci <- if (ci_type == "profile") {
    suppressMessages(stats::confint(fit, level = args$conf_level))[-1, , drop = FALSE]
  } else {
    cbind(coef - z * se, coef + z * se)
  }
  dispersion <- sum(stats::residuals(fit, type = "pearson")^2) / fit$df.residual
  data.frame(
    term = names(coef), is_exposure = cat_term_is(X, f, roles$exposure),
    rate_ratio = exp(unname(coef)), lcl = exp(unname(ci[, 1])), ucl = exp(unname(ci[, 2])),
    coef = unname(coef), se = unname(se), p_value = 2 * stats::pnorm(-abs(unname(coef / se))),
    n_total = nrow(d), events = sum(d[[roles$outcome]]),
    person_time = if (is.null(roles$person_time)) NA_real_ else sum(d[[roles$person_time]]),
    dispersion = dispersion, theta = if (nb) fit$theta else NA_real_, theta_se = if (nb) fit$SE.theta else NA_real_,
    family = args$family, ci = ci_type, vcov = if (robust) args$robust_type else "model",
    stringsAsFactors = FALSE
  )
}

# Runs count_model_core for a tool (relevels the exposure first).
run_count_model <- function(data, roles, args, family) {
  data <- relevel_reference(data, roles$exposure, args$reference)
  list(outputs = count_model_core(data, roles, c(args, list(family = family))), n_model = nrow(data))
}

# script_<tool> for a count-model tool.
count_model_script <- function(family) {
  force(family)
  function(ctx) {
    ctx$args$family <- family
    cat_script("count_model_core", c("%||%", "cat_term_is"), relevel = "exposure")(ctx)
  }
}

# ---------------------------------------------------------------------------
# Proportional-odds (cumulative logit) model shared by the ordinal tools
# (plain R: inlined into scripts). ordinal::clm parametrizes
#   logit P(Y <= j) = theta_j - x'beta,
# so exp(beta) is the odds ratio for a HIGHER outcome category. Rows: one per
# threshold, then one per term. The proportional-odds assumption is checked
# per variable by the likelihood-ratio test of ordinal::nominal_test (against
# a partial-proportional-odds model); a p-value below 0.05 raises an R warning,
# which the run reports.
po_core <- function(data, roles, args) {
  vars <- c(roles$exposure, roles$covariate)
  f <- stats::as.formula(paste0("`", roles$outcome, "` ~ ", paste0("`", vars, "`", collapse = " + ")), env = globalenv())
  fit <- ordinal::clm(f, data = data, link = "logit")
  X <- stats::model.matrix(stats::as.formula(paste("~", paste0("`", vars, "`", collapse = " + "))), data)
  beta <- fit$beta
  th <- fit$alpha
  se <- sqrt(diag(stats::vcov(fit)))
  ci <- if (args$ci == "profile") {
    suppressMessages(stats::confint(fit, level = args$conf_level, type = "profile"))
  } else {
    stats::confint(fit, level = args$conf_level, type = "Wald")[names(beta), , drop = FALSE]
  }
  # ordinal::nominal_test(fit) refits through update() in the caller's
  # frame and returns NAs inside a function, so the same likelihood-ratio
  # test is computed directly: the variable's effect is made threshold-
  # specific (clm's `nominal` argument) and compared with the PO fit.
  po <- function(v) {
    alt <- tryCatch(ordinal::clm(f, nominal = stats::as.formula(paste0("~ `", v, "`"), env = globalenv()),
                                 data = data, link = "logit"), error = function(e) NULL)
    if (is.null(alt)) return(c(NA_real_, NA_real_, NA_real_))
    lrt <- 2 * (as.numeric(alt$logLik) - as.numeric(fit$logLik))
    df <- alt$edf - fit$edf
    c(lrt, df, stats::pchisq(lrt, df, lower.tail = FALSE))
  }
  term_var <- vapply(names(beta), function(t) {
    assign_idx <- attr(X, "assign")[-1][match(t, colnames(X)[-1])]
    vars[assign_idx]
  }, character(1))
  pos <- t(vapply(term_var, po, numeric(3)))
  bad <- unique(term_var[!is.na(pos[, 3]) & pos[, 3] < 0.05])
  if (length(bad)) {
    warning(sprintf("Proportional odds may not hold for %s (nominal_test likelihood-ratio p < 0.05); the common OR averages over thresholds that differ.",
                    paste(bad, collapse = ", ")), call. = FALSE)
  }
  n <- nrow(data)
  thr <- data.frame(term = names(th), kind = "threshold", is_exposure = FALSE, or = NA_real_,
                    lcl = NA_real_, ucl = NA_real_, coef = unname(th), se = unname(se[names(th)]),
                    p_value = NA_real_, po_lrt = NA_real_, po_df = NA_real_, po_p = NA_real_, stringsAsFactors = FALSE)
  trm <- data.frame(term = names(beta), kind = ifelse(term_var == roles$exposure, "exposure", "covariate"),
                    is_exposure = term_var == roles$exposure, or = exp(unname(beta)),
                    lcl = exp(unname(ci[names(beta), 1])), ucl = exp(unname(ci[names(beta), 2])),
                    coef = unname(beta), se = unname(se[names(beta)]),
                    p_value = 2 * stats::pnorm(-abs(unname(beta / se[names(beta)]))),
                    po_lrt = unname(pos[, 1]), po_df = unname(pos[, 2]), po_p = unname(pos[, 3]), stringsAsFactors = FALSE)
  out <- rbind(thr, trm)
  out$n_total <- n
  out$n_levels <- nlevels(droplevels(factor(data[[roles$outcome]])))
  out$ci <- args$ci
  rownames(out) <- NULL
  out
}

run_po <- function(data, roles, args) {
  data <- relevel_reference(data, roles$exposure, args$reference)
  list(outputs = po_core(data, roles, args), n_model = nrow(data))
}
