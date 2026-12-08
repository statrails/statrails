# survival.cox_hr_adjusted: implementation of toolkits/survival/cox_hr_adjusted.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows the model used>);
# run_request() in common.R checks n_model against n_used.

run_cox_hr_adjusted <- function(data, roles, args) {
  data <- relevel_reference(data, roles$exposure, args$reference)
  fit <- cox_fit(data, roles, args, bt(c(roles$exposure, roles$covariate)))
  out <- cox_table(fit, args$conf_level)
  is_exp <- term_rows(fit, roles$exposure)
  out <- cbind(out["term"], is_exposure = is_exp, out[-1])
  p_two <- one_sided_p(out$z, "two.sided")
  out$p_value <- ifelse(is_exp, one_sided_p(out$z, args$alternative), p_two)
  out$n_subjects <- as.integer(fit$n)
  out$events <- as.integer(fit$nevent)
  out$lrt_global <- unname(summary(fit)$logtest["test"])
  list(outputs = out, n_model = fit$n)
}

# Exported-script lines (see script.R); must compute what run_cox_hr_adjusted does.
script_cox_hr_adjusted <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  list(helpers = c("%||%", "bt", "cox_table", "one_sided_p", "term_rows"),
       code = c(script_relevel(ctx, r$exposure, a$reference), script_fill(r"---(
fit <- coxph({{formula}}, data = data, ties = {{ties}}, model = TRUE, x = TRUE)
result <- cox_table(fit, {{conf_level}})
is_exp <- term_rows(fit, {{exposure}})
result <- cbind(result["term"], is_exposure = is_exp, result[-1])
# The exposure's p-value follows `alternative`; covariates are two-sided.
result$p_value <- ifelse(is_exp, one_sided_p(result$z, {{alternative}}), one_sided_p(result$z, "two.sided"))
result$n_subjects <- as.integer(fit$n)
result$events <- as.integer(fit$nevent)
result$lrt_global <- unname(summary(fit)$logtest["test"]))---", list(
    formula = script_formula(surv_lhs(r), c(bt(c(r$exposure, r$covariate)), strata_term(r))),
    ties = script_lit(a$ties), conf_level = script_lit(a$conf_level), exposure = script_lit(r$exposure),
    alternative = script_lit(a$alternative)))))
}

register_tool("survival.cox_hr_adjusted", run_cox_hr_adjusted, calls = "survival::coxph",
              script = script_cox_hr_adjusted)
