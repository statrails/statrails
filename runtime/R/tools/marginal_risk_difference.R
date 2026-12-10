# categorical.marginal_risk_difference: implementation of toolkits/categorical/marginal_risk_difference.yaml.
# Covariate-adjusted marginal risk difference by g-computation (standardization)
# from a logistic regression, with a delta-method interval.

run_marginal_risk_difference <- function(data, roles, args) {
  data <- relevel_reference(data, roles$exposure, args$reference)
  list(outputs = marginal_contrast_core(data, roles, c(args, list(contrast = "difference"))), n_model = nrow(data))
}

register_tool(
  "categorical.marginal_risk_difference", run_marginal_risk_difference,
  calls = c("stats::glm", "marginaleffects::avg_comparisons"),
  script = function(ctx) {
    ctx$args$contrast <- "difference"
    cat_script("marginal_contrast_core",
               c("%||%", "outcome_event", "cat_logit_data", "cat_logit_formula"), relevel = "exposure")(ctx)
  }
)
