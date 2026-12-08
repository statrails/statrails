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

register_tool("survival.cox_hr_adjusted", run_cox_hr_adjusted, calls = "survival::coxph")
