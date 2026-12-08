# survival.cuminc_at_t: implementation of toolkits/survival/cuminc_at_t.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows the model used>);
# run_request() in common.R checks n_model against n_used.

run_cuminc_at_t <- function(data, roles, args) {
  rhs <- if (!is.null(roles$group)) bt(roles$group) else character()
  fit <- survfit(make_formula(surv_lhs(roles), rhs), data = data, conf.int = args$conf_level)
  s <- summary(fit, times = args$times, extend = FALSE)
  j <- match(args$cause, fit$states)
  group <- if (is.null(s$strata)) rep("overall", length(s$time)) else strata_labels(as.character(s$strata))
  n_risk <- if (is.matrix(s$n.risk)) s$n.risk[, 1] else s$n.risk
  out <- data.frame(group = group, cause = args$cause, time = s$time,
                    n_risk = as.integer(n_risk),
                    estimate = unname(s$pstate[, j]),
                    lcl = unname(s$lower[, j]),
                    ucl = unname(s$upper[, j]),
                    stringsAsFactors = FALSE)
  list(outputs = out, n_model = sum(fit$n))
}

# Exported-script lines (see script.R); must compute what run_cuminc_at_t does.
script_cuminc_at_t <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  list(helpers = "strata_labels", code = script_fill(r"---(
# Aalen-Johansen estimate (multi-state survfit on the event_type factor).
fit <- survfit({{formula}}, data = data, conf.int = {{conf_level}})
s <- summary(fit, times = {{times}}, extend = FALSE)
j <- match({{cause}}, fit$states)
group <- if (is.null(s$strata)) rep("overall", length(s$time)) else strata_labels(as.character(s$strata))
n_risk <- if (is.matrix(s$n.risk)) s$n.risk[, 1] else s$n.risk
result <- data.frame(group = group, cause = {{cause}}, time = s$time,
                     n_risk = as.integer(n_risk),
                     estimate = unname(s$pstate[, j]),
                     lcl = unname(s$lower[, j]),
                     ucl = unname(s$upper[, j]),
                     stringsAsFactors = FALSE))---", list(
    formula = script_formula(surv_lhs(r), if (!is.null(r$group)) bt(r$group) else character()),
    conf_level = script_lit(a$conf_level), times = script_lit(a$times), cause = script_lit(a$cause))))
}

register_tool("survival.cuminc_at_t", run_cuminc_at_t, calls = "survival::survfit", script = script_cuminc_at_t)
