# survival.cox_hr_unadjusted: implementation of toolkits/survival/cox_hr_unadjusted.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows the model used>);
# run_request() in common.R checks n_model against n_used.

run_cox_hr_unadjusted <- function(data, roles, args) {
  data <- relevel_reference(data, roles$exposure, args$reference)
  fit <- cox_fit(data, roles, args, bt(roles$exposure))
  out <- cox_table(fit, args$conf_level)
  if (is.factor(data[[roles$exposure]])) {
    out$term <- substring(out$term, nchar(roles$exposure) + 1)
  }
  s <- summary(fit)
  out$p_wald <- one_sided_p(out$z, args$alternative)
  out$p_lrt <- unname(s$logtest["pvalue"])
  out$p_score <- unname(s$sctest["pvalue"])
  out$n_subjects <- as.integer(fit$n)
  out$events <- as.integer(fit$nevent)
  list(outputs = out, n_model = fit$n)
}

register_tool("survival.cox_hr_unadjusted", run_cox_hr_unadjusted, calls = "survival::coxph")
