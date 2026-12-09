# continuous.ancova_adjusted_mean_difference: implementation of
# toolkits/continuous/ancova_adjusted_mean_difference.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows the model used>).

# One table: an "lsmean" row per group level, then a "contrast" row per
# non-reference level (level - reference). emmeans' data argument is given
# explicitly so it never has to re-find `data` from the lm call.
ancova_table <- function(fit, data, group, conf_level, adjust) {
  em <- emmeans::emmeans(fit, specs = group, data = data)
  ls <- as.data.frame(summary(em, level = conf_level))
  ct <- as.data.frame(summary(emmeans::contrast(em, method = "trt.vs.ctrl", ref = 1, adjust = adjust),
                              infer = c(TRUE, TRUE), level = conf_level))
  rbind(
    data.frame(type = "lsmean", term = as.character(ls[[group]]), estimate = ls$emmean, se = ls$SE,
               df = ls$df, lcl = ls$lower.CL, ucl = ls$upper.CL, t = NA_real_, p_value = NA_real_,
               stringsAsFactors = FALSE),
    data.frame(type = "contrast", term = as.character(ct$contrast),
               estimate = ct$estimate, se = ct$SE, df = ct$df, lcl = ct$lower.CL, ucl = ct$upper.CL,
               t = ct$t.ratio, p_value = ct$p.value, stringsAsFactors = FALSE)
  )
}

run_ancova_adjusted_mean_difference <- function(data, roles, args) {
  data <- relevel_reference(data, roles$group, args$reference)
  f <- stats::as.formula(paste(bt(roles$outcome), "~", paste(bt(c(roles$group, roles$covariate)), collapse = " + ")),
                         env = globalenv())
  fit <- stats::lm(f, data = data)
  out <- ancova_table(fit, data, roles$group, args$conf_level, args$adjust)
  out$adjust <- args$adjust
  out$n_obs <- stats::nobs(fit)
  list(outputs = out, n_model = stats::nobs(fit))
}

# Exported-script lines (see script.R); must compute what the run does.
script_ancova_adjusted_mean_difference <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  list(helpers = c("bt", "ancova_table"),
       code = c(script_relevel(ctx, r$group, a$reference), script_fill(r"---(
fit <- stats::lm({{formula}}, data = data)
# LS means per group (numeric covariates at their mean, factor covariates
# weighted equally), then each group minus the reference level.
result <- ancova_table(fit, data, {{group}}, {{conf_level}}, {{adjust}})
result$adjust <- {{adjust}}
result$n_obs <- stats::nobs(fit))---", list(
    formula = script_formula(bt(r$outcome), bt(c(r$group, r$covariate))), group = script_lit(r$group),
    conf_level = script_lit(a$conf_level), adjust = script_lit(a$adjust)))))
}

register_tool("continuous.ancova_adjusted_mean_difference", run_ancova_adjusted_mean_difference,
              calls = c("stats::lm", "emmeans::emmeans", "emmeans::contrast"),
              script = script_ancova_adjusted_mean_difference)
