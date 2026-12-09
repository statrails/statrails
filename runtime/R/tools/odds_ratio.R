# categorical.odds_ratio: implementation of toolkits/categorical/odds_ratio.yaml.
# Unadjusted odds ratio (comparison vs reference) for a binary outcome; with
# strata, the Mantel-Haenszel common OR, the CMH test and Breslow-Day.

odds_ratio_core <- function(data, roles, args) {
  cc <- cat_counts(outcome_event(data[[roles$outcome]], args$outcome_level), data[[roles$group]],
                   if (is.null(roles$strata)) NULL else data[roles$strata])
  exact <- args$method == "conditional_mle"
  bd <- c(statistic = NA_real_, p = NA_real_)
  if (cc$stratified) {
    tabs <- array(unlist(lapply(seq_along(cc$strata), function(k) cat_2x2(cc, k))), c(2, 2, length(cc$strata)))
    mh <- stats::mantelhaen.test(tabs, exact = exact, conf.level = args$conf_level)
    b <- DescTools::BreslowDayTest(tabs)
    bd <- c(statistic = unname(b$statistic), p = b$p.value)
    row <- cat_contrast_row(cc, mh$estimate, mh$conf.int[1], mh$conf.int[2], mh$p.value,
                            if (exact) "conditional_mle_stratified" else "mantel-haenszel")
  } else if (exact) {
    f <- stats::fisher.test(cat_2x2(cc), conf.level = args$conf_level)
    row <- cat_contrast_row(cc, f$estimate, f$conf.int[1], f$conf.int[2], f$p.value, "conditional_mle")
  } else {
    tab <- cat_2x2(cc)
    o <- DescTools::OddsRatio(tab, conf.level = args$conf_level)
    z <- log(o[["odds ratio"]]) / sqrt(sum(1 / tab))
    row <- cat_contrast_row(cc, o[["odds ratio"]], o[["lwr.ci"]], o[["upr.ci"]], 2 * stats::pnorm(-abs(z)), "wald")
  }
  row$breslow_day_statistic <- unname(bd[["statistic"]])
  row$breslow_day_p <- unname(bd[["p"]])
  row
}

run_odds_ratio <- function(data, roles, args) {
  data <- relevel_reference(data, roles$group, args$reference)
  list(outputs = odds_ratio_core(data, roles, args), n_model = nrow(data))
}

register_tool(
  "categorical.odds_ratio", run_odds_ratio,
  calls = list(
    "DescTools::OddsRatio" = "is.null(strata) && method == 'wald'",
    "stats::fisher.test" = "is.null(strata) && method == 'conditional_mle'",
    "stats::mantelhaen.test" = "!is.null(strata)",
    "DescTools::BreslowDayTest" = "!is.null(strata)"
  ),
  script = function(ctx) {
    cat_script("odds_ratio_core", c("outcome_event", "cat_counts", "cat_2x2", "cat_contrast_row"))(ctx)
  }
)
