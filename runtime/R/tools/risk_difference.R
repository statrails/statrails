# categorical.risk_difference: implementation of toolkits/categorical/risk_difference.yaml.
# p(comparison) - p(reference) for a binary outcome, optionally stratified.

risk_difference_core <- function(data, roles, args) {
  cc <- cat_counts(outcome_event(data[[roles$outcome]], args$outcome_level), data[[roles$group]],
                   if (is.null(roles$strata)) NULL else data[roles$strata])
  m <- args$method
  if (m %in% c("scas", "mn")) {
    r <- cat_score_ci(cc, "RD", m, args$conf_level, args$weighting)
    return(cat_contrast_row(cc, r$estimate, r$lcl, r$ucl, r$p_value, m))
  }
  if (m == "newcombe") {
    e <- ratesci::moverci(cc$x1, cc$n1, cc$x0, cc$n0, level = args$conf_level, contrast = "RD", type = "wilson")$estimates
    return(cat_contrast_row(cc, e[1, "est"], e[1, "lower"], e[1, "upper"], NA_real_, m))
  }
  pt <- stats::prop.test(c(cc$x1, cc$x0), c(cc$n1, cc$n0), correct = FALSE, conf.level = args$conf_level)
  cat_contrast_row(cc, cc$x1 / cc$n1 - cc$x0 / cc$n0, pt$conf.int[1], pt$conf.int[2], pt$p.value, m)
}

run_risk_difference <- function(data, roles, args) {
  cat_require_unstratified(roles, args$method, c("scas", "mn"))
  data <- relevel_reference(data, roles$group, args$reference)
  list(outputs = risk_difference_core(data, roles, args), n_model = nrow(data))
}

register_tool(
  "categorical.risk_difference", run_risk_difference,
  calls = list(
    "ratesci::scoreci" = "method %in% c('scas', 'mn')",
    "ratesci::moverci" = "method == 'newcombe'",
    "stats::prop.test" = "method == 'wald'"
  ),
  script = function(ctx) {
    cat_script("risk_difference_core", c("outcome_event", "cat_counts", "cat_contrast_row", "cat_score_ci"))(ctx)
  }
)
