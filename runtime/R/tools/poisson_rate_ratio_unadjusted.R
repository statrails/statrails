# categorical.poisson_rate_ratio_unadjusted: implementation of toolkits/categorical/poisson_rate_ratio_unadjusted.yaml.
# Rate ratios from a Poisson regression (count_model_core in categorical_helpers.R).

run_poisson_rate_ratio_unadjusted <- function(data, roles, args) run_count_model(data, roles, args, "poisson")

register_tool("categorical.poisson_rate_ratio_unadjusted", run_poisson_rate_ratio_unadjusted, calls = "stats::glm",
              script = count_model_script("poisson"))
