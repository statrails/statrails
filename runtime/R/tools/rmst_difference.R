# survival.rmst_difference: implementation of toolkits/survival/rmst_difference.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows the model used>);
# run_request() in common.R checks n_model against n_used.

run_rmst_difference <- function(data, roles, args) {
  g <- data[[roles$group]]
  if (!is.factor(g)) stop_runtime("invalid_roles", "The group role must be a factor.")
  reference <- args$reference %||% levels(g)[1]
  if (!(reference %in% levels(g))) {
    stop_runtime("invalid_arguments", sprintf("Reference '%s' is not a level of %s.", reference, roles$group))
  }
  other <- setdiff(levels(g), reference)
  arm <- as.integer(g != reference)
  fit <- survRM2::rmst2(time = data[[roles$time]], status = data[[roles$event]], arm = arm,
                        tau = args$tau, alpha = 1 - args$conf_level)
  res <- fit$unadjusted.result
  out <- data.frame(
    measure = c("rmst_difference", "rmst_ratio", "rmtl_ratio"),
    comparison = sprintf("%s vs %s", other, reference),
    estimate = unname(res[, 1]),
    lcl = unname(res[, 2]),
    ucl = unname(res[, 3]),
    p_value = unname(res[, 4]),
    rmst_arm1 = unname(fit$RMST.arm1$rmst["Est."]),
    rmst_arm0 = unname(fit$RMST.arm0$rmst["Est."]),
    stringsAsFactors = FALSE
  )
  list(outputs = out, n_model = length(arm))
}

register_tool("survival.rmst_difference", run_rmst_difference, calls = "survRM2::rmst2")
