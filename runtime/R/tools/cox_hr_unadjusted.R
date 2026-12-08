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

# Exported-script lines (see script.R); must compute what run_cox_hr_unadjusted does.
script_cox_hr_unadjusted <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  term <- if (!is.null(ctx$levels[[r$exposure]])) {
    sprintf("result$term <- substring(result$term, nchar(%s) + 1)  # coefficient name minus the column name",
            script_lit(r$exposure))
  } else ""
  list(helpers = c("cox_table", "one_sided_p"), code = c(script_relevel(ctx, r$exposure, a$reference), script_fill(r"---(
fit <- coxph({{formula}}, data = data, ties = {{ties}}, model = TRUE, x = TRUE)
result <- cox_table(fit, {{conf_level}})
{{term}}
s <- summary(fit)
result$p_wald <- one_sided_p(result$z, {{alternative}})
result$p_lrt <- unname(s$logtest["pvalue"])
result$p_score <- unname(s$sctest["pvalue"])
result$n_subjects <- as.integer(fit$n)
result$events <- as.integer(fit$nevent))---", list(
    formula = script_formula(surv_lhs(r), c(bt(r$exposure), strata_term(r))), ties = script_lit(a$ties),
    conf_level = script_lit(a$conf_level), term = term, alternative = script_lit(a$alternative)))))
}

register_tool("survival.cox_hr_unadjusted", run_cox_hr_unadjusted, calls = "survival::coxph",
              script = script_cox_hr_unadjusted)
