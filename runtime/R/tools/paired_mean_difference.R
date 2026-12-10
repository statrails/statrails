# continuous.paired_mean_difference: implementation of toolkits/continuous/paired_mean_difference.yaml.
# Paired card: run_request() has already paired the long data (one row per
# subject; the outcome at each visit level in columns named by the levels).
# Returns list(outputs = <data.frame>, n_model = <pairs>).

paired_mean_difference_row <- function(fit, first, second, levels) {
  d <- second - first
  data.frame(
    comparison = sprintf("%s - %s", levels[2], levels[1]),
    estimate = unname(fit$estimate), lcl = fit$conf.int[1], ucl = fit$conf.int[2],
    se = unname(fit$stderr), t = unname(fit$statistic), df = unname(fit$parameter), p_value = fit$p.value,
    method = fit$method, n_pairs = length(d),
    mean_first = mean(first), mean_second = mean(second), sd_difference = stats::sd(d),
    stringsAsFactors = FALSE
  )
}

run_paired_mean_difference <- function(data, roles, args) {
  first <- data[[args$levels[1]]]
  second <- data[[args$levels[2]]]
  fit <- stats::t.test(second, first, paired = TRUE, alternative = args$alternative, conf.level = args$conf_level)
  list(outputs = paired_mean_difference_row(fit, first, second, args$levels), n_model = nrow(data))
}

# Exported-script lines (see script.R); must compute what run_paired_mean_difference does.
script_paired_mean_difference <- function(ctx) {
  a <- ctx$args
  list(helpers = "paired_mean_difference_row", code = script_fill(r"---(
# The difference is {{second}} - {{first}} (later minus earlier).
first <- data[[{{first_lit}}]]
second <- data[[{{second_lit}}]]
fit <- stats::t.test(second, first, paired = TRUE, alternative = {{alternative}}, conf.level = {{conf_level}})
result <- paired_mean_difference_row(fit, first, second, {{levels}}))---", list(
    first = a$levels[1], second = a$levels[2], first_lit = script_lit(a$levels[1]),
    second_lit = script_lit(a$levels[2]), alternative = script_lit(a$alternative),
    conf_level = script_lit(a$conf_level), levels = script_lit(a$levels))))
}

register_tool("continuous.paired_mean_difference", run_paired_mean_difference, calls = "stats::t.test",
              script = script_paired_mean_difference)
