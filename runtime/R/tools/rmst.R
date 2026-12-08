# survival.rmst: implementation of toolkits/survival/rmst.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows the model used>);
# run_request() in common.R checks n_model against n_used.

run_rmst <- function(data, roles, args) {
  fit <- km_fit(data, roles, args, conf = FALSE)
  tab <- table_rows(summary(fit, rmean = args$tau)$table)
  q <- stats::qnorm(1 - (1 - args$conf_level) / 2)
  rm <- unname(tab[, "rmean"])
  se <- unname(tab[, "se(rmean)"])
  out <- data.frame(group = rownames(tab), tau = args$tau, rmst = rm, se = se,
                    lcl = rm - q * se, ucl = rm + q * se, stringsAsFactors = FALSE)
  list(outputs = out, n_model = sum(fit$n))
}

register_tool("survival.rmst", run_rmst, calls = "survival::survfit")
