# categorical.marginal_risk_ratio: implementation of toolkits/categorical/marginal_risk_ratio.yaml.
# Covariate-adjusted marginal risk ratio by g-computation (standardization)
# from a logistic regression; the interval is computed on the log scale.

run_marginal_risk_ratio <- function(data, roles, args) {
  data <- relevel_reference(data, roles$exposure, args$reference)
  list(outputs = marginal_contrast_core(data, roles, c(args, list(contrast = "ratio"))), n_model = nrow(data))
}

register_tool(
  "categorical.marginal_risk_ratio", run_marginal_risk_ratio,
  calls = c("stats::glm", "marginaleffects::avg_comparisons"),
  script = function(ctx) {
    ctx$args$contrast <- "ratio"
    cat_script("marginal_contrast_core",
               c("%||%", "outcome_event", "cat_logit_data", "cat_logit_formula"), relevel = "exposure")(ctx)
  }
)
