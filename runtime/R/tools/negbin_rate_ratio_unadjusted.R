# categorical.negbin_rate_ratio_unadjusted: implementation of toolkits/categorical/negbin_rate_ratio_unadjusted.yaml.
# Rate ratios from a negative binomial (NB2) regression (count_model_core in categorical_helpers.R).

run_negbin_rate_ratio_unadjusted <- function(data, roles, args) run_count_model(data, roles, args, "negbin")

register_tool("categorical.negbin_rate_ratio_unadjusted", run_negbin_rate_ratio_unadjusted, calls = "MASS::glm.nb",
              script = count_model_script("negbin"))
