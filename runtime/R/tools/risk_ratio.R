# categorical.risk_ratio: implementation of toolkits/categorical/risk_ratio.yaml.
# p(comparison) / p(reference) for a binary outcome, optionally stratified.

risk_ratio_core <- function(data, roles, args) {
  cc <- cat_counts(outcome_event(data[[roles$outcome]], args$outcome_level), data[[roles$group]],
                   if (is.null(roles$strata)) NULL else data[roles$strata])
  m <- args$method
  if (m %in% c("scas", "mn")) {
    r <- cat_score_ci(cc, "RR", m, args$conf_level, args$weighting)
    return(cat_contrast_row(cc, r$estimate, r$lcl, r$ucl, r$p_value, m))
  }
  if (m == "mover") {
    e <- ratesci::moverci(cc$x1, cc$n1, cc$x0, cc$n0, level = args$conf_level, contrast = "RR", type = "wilson")$estimates
    return(cat_contrast_row(cc, e[1, "est"], e[1, "lower"], e[1, "upper"], NA_real_, m))
  }
  k <- DescTools::BinomRatioCI(cc$x1, cc$n1, cc$x0, cc$n0, conf.level = args$conf_level, method = "katz.log")
  cat_contrast_row(cc, k[1, "est"], k[1, "lwr.ci"], k[1, "upr.ci"], NA_real_, m)
}

run_risk_ratio <- function(data, roles, args) {
  cat_require_unstratified(roles, args$method, c("scas", "mn"))
  data <- relevel_reference(data, roles$group, args$reference)
  list(outputs = risk_ratio_core(data, roles, args), n_model = nrow(data))
}

register_tool(
  "categorical.risk_ratio", run_risk_ratio,
  calls = list(
    "ratesci::scoreci" = "method %in% c('scas', 'mn')",
    "ratesci::moverci" = "method == 'mover'",
    "DescTools::BinomRatioCI" = "method == 'katz'"
  ),
  script = function(ctx) {
    cat_script("risk_ratio_core", c("outcome_event", "cat_counts", "cat_contrast_row", "cat_score_ci"))(ctx)
  }
)
