# survival.cs_hr_unadjusted: implementation of toolkits/survival/cs_hr_unadjusted.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows the model used>);
# run_request() in common.R checks n_model against n_used.

run_cs_hr_unadjusted <- function(data, roles, args) {
  data <- relevel_reference(data, roles$exposure, args$reference)
  data$.cause_event <- as.integer(as.character(data[[roles$event_type]]) == args$cause)
  fit <- cox_fit(data, roles, args, bt(roles$exposure), lhs = surv_lhs(roles, "`.cause_event`"))
  out <- cox_table(fit, args$conf_level)
  out <- cbind(out["term"], cause = args$cause, out[-1], stringsAsFactors = FALSE)
  out$p_value <- one_sided_p(out$z, args$alternative)
  out$n_subjects <- as.integer(fit$n)
  out$events <- as.integer(fit$nevent)
  list(outputs = out, n_model = fit$n)
}

register_tool("survival.cs_hr_unadjusted", run_cs_hr_unadjusted, calls = "survival::coxph")
