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

register_tool("survival.cuminc_at_t", run_cuminc_at_t, calls = "survival::survfit")
