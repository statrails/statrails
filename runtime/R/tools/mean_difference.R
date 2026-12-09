# continuous.mean_difference: implementation of toolkits/continuous/mean_difference.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows used>); run_request()
# in common.R checks n_model against n_used.

mean_difference_row <- function(fit, s) {
  data.frame(
    comparison = sprintf("%s vs %s", s$comparison, s$reference),
    estimate = unname(fit$estimate[1] - fit$estimate[2]),
    lcl = fit$conf.int[1], ucl = fit$conf.int[2],
    se = unname(fit$stderr), t = unname(fit$statistic), df = unname(fit$parameter),
    p_value = fit$p.value, method = fit$method,
    n_comparison = length(s$x), mean_comparison = mean(s$x), sd_comparison = stats::sd(s$x),
    n_reference = length(s$y), mean_reference = mean(s$y), sd_reference = stats::sd(s$y),
    stringsAsFactors = FALSE
  )
}

run_mean_difference <- function(data, roles, args) {
  check_reference(data, roles$group, args$reference)
  s <- two_group_split(data, roles$outcome, roles$group, args$reference)
  fit <- stats::t.test(s$x, s$y, alternative = args$alternative, var.equal = isTRUE(args$var_equal),
                       conf.level = args$conf_level)
  list(outputs = mean_difference_row(fit, s), n_model = length(s$x) + length(s$y))
}

# Exported-script lines (see script.R); must compute what run_mean_difference does.
script_mean_difference <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  list(helpers = c("two_group_split", "mean_difference_row"), code = script_fill(r"---(
# x = the comparison level, y = the reference level; the estimate is x - y.
s <- two_group_split(data, {{outcome}}, {{group}}, {{reference}})
fit <- stats::t.test(s$x, s$y, alternative = {{alternative}}, var.equal = {{var_equal}},
                     conf.level = {{conf_level}})
result <- mean_difference_row(fit, s))---", list(
    outcome = script_lit(r$outcome), group = script_lit(r$group), reference = script_lit(a$reference),
    alternative = script_lit(a$alternative), var_equal = script_lit(isTRUE(a$var_equal)),
    conf_level = script_lit(a$conf_level))))
}

register_tool("continuous.mean_difference", run_mean_difference, calls = "stats::t.test",
              script = script_mean_difference)
