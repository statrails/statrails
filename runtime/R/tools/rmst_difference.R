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

# Exported-script lines (see script.R); must compute what run_rmst_difference does.
script_rmst_difference <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  lv <- ctx$levels[[r$group]]
  reference <- a$reference %||% lv[1]
  list(helpers = character(), code = script_fill(r"---(
# arm = 1 for {{other}}, 0 for the reference {{reference}}.
arm <- as.integer(data[[{{group}}]] != {{reference_lit}})
fit <- survRM2::rmst2(time = data[[{{time}}]], status = data[[{{event}}]], arm = arm,
                      tau = {{tau}}, alpha = 1 - {{conf_level}})
res <- fit$unadjusted.result
result <- data.frame(
  measure = c("rmst_difference", "rmst_ratio", "rmtl_ratio"),
  comparison = {{comparison}},
  estimate = unname(res[, 1]),
  lcl = unname(res[, 2]),
  ucl = unname(res[, 3]),
  p_value = unname(res[, 4]),
  rmst_arm1 = unname(fit$RMST.arm1$rmst["Est."]),
  rmst_arm0 = unname(fit$RMST.arm0$rmst["Est."]),
  stringsAsFactors = FALSE
))---", list(
    other = paste(setdiff(lv, reference), collapse = ", "), reference = reference,
    group = script_lit(r$group), reference_lit = script_lit(reference), time = script_lit(r$time),
    event = script_lit(r$event), tau = script_lit(a$tau), conf_level = script_lit(a$conf_level),
    comparison = script_lit(sprintf("%s vs %s", setdiff(lv, reference), reference)))))
}

register_tool("survival.rmst_difference", run_rmst_difference, calls = "survRM2::rmst2",
              script = script_rmst_difference)
