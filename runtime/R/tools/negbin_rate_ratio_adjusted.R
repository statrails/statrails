# categorical.negbin_rate_ratio_adjusted: implementation of toolkits/categorical/negbin_rate_ratio_adjusted.yaml.
# Rate ratios from a negative binomial (NB2) regression (count_model_core in categorical_helpers.R).

run_negbin_rate_ratio_adjusted <- function(data, roles, args) run_count_model(data, roles, args, "negbin")

register_tool("categorical.negbin_rate_ratio_adjusted", run_negbin_rate_ratio_adjusted, calls = "MASS::glm.nb",
              script = count_model_script("negbin"))
