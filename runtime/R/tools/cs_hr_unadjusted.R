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

# Exported-script lines (see script.R); must compute what run_cs_hr_unadjusted does.
script_cs_hr_unadjusted <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  list(helpers = c("cox_table", "one_sided_p"), code = c(script_relevel(ctx, r$exposure, a$reference), script_fill(r"---(
# Cause-specific hazard: the cause of interest is the event; other causes censor.
data$.cause_event <- as.integer(as.character(data[[{{event_type}}]]) == {{cause}})
fit <- coxph({{formula}}, data = data, ties = {{ties}}, model = TRUE, x = TRUE)
result <- cox_table(fit, {{conf_level}})
result <- cbind(result["term"], cause = {{cause}}, result[-1], stringsAsFactors = FALSE)
result$p_value <- one_sided_p(result$z, {{alternative}})
result$n_subjects <- as.integer(fit$n)
result$events <- as.integer(fit$nevent))---", list(
    event_type = script_lit(r$event_type), cause = script_lit(a$cause),
    formula = script_formula(surv_lhs(r, "`.cause_event`"), c(bt(r$exposure), strata_term(r))),
    ties = script_lit(a$ties), conf_level = script_lit(a$conf_level), alternative = script_lit(a$alternative)))))
}

register_tool("survival.cs_hr_unadjusted", run_cs_hr_unadjusted, calls = "survival::coxph",
              script = script_cs_hr_unadjusted)
