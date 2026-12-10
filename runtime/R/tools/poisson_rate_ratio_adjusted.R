# categorical.poisson_rate_ratio_adjusted: implementation of toolkits/categorical/poisson_rate_ratio_adjusted.yaml.
# Rate ratios from a Poisson regression (count_model_core in categorical_helpers.R).

run_poisson_rate_ratio_adjusted <- function(data, roles, args) run_count_model(data, roles, args, "poisson")

register_tool("categorical.poisson_rate_ratio_adjusted", run_poisson_rate_ratio_adjusted, calls = list("stats::glm" = NULL, "sandwich::vcovHC" = "isTRUE(robust_se)"),
              script = count_model_script("poisson"))
