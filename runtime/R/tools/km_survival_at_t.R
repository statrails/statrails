# survival.km_survival_at_t: implementation of toolkits/survival/km_survival_at_t.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows the model used>);
# run_request() in common.R checks n_model against n_used.

run_km_survival_at_t <- function(data, roles, args) {
  fit <- km_fit(data, roles, args)
  s <- summary(fit, times = args$times, extend = FALSE)
  group <- if (is.null(s$strata)) rep("overall", length(s$time)) else strata_labels(as.character(s$strata))
  est <- s$surv
  lcl <- s$lower
  ucl <- s$upper
  if (args$scale == "failure") {
    est <- 1 - s$surv
    lcl <- 1 - s$upper
    ucl <- 1 - s$lower
  }
  out <- data.frame(group = group, time = s$time, n_risk = as.integer(s$n.risk),
                    estimate = est, se = s$std.err, lcl = lcl, ucl = ucl,
                    stringsAsFactors = FALSE)
  list(outputs = out, n_model = sum(fit$n))
}

register_tool("survival.km_survival_at_t", run_km_survival_at_t, calls = "survival::survfit")
