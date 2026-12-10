# continuous.wilcoxon_signed_rank: implementation of toolkits/continuous/wilcoxon_signed_rank.yaml.
# Paired card: run_request() has already paired the long data. Uses the
# vector form of wilcox.test (the formula form with paired = TRUE is
# deprecated since R 4.4). Returns list(outputs = <data.frame>, n_model = <pairs>).

wilcoxon_signed_rank_row <- function(fit, first, second, levels) {
  d <- second - first
  data.frame(
    comparison = sprintf("%s - %s", levels[2], levels[1]),
    estimate = unname(fit$estimate), lcl = fit$conf.int[1], ucl = fit$conf.int[2],
    v = unname(fit$statistic), p_value = fit$p.value,
    exact = grepl("exact", fit$method, fixed = TRUE), method = fit$method,
    n_pairs = length(d), n_zero = sum(d == 0), median_difference = stats::median(d),
    stringsAsFactors = FALSE
  )
}

run_wilcoxon_signed_rank <- function(data, roles, args) {
  first <- data[[args$levels[1]]]
  second <- data[[args$levels[2]]]
  fit <- stats::wilcox.test(second, first, paired = TRUE, alternative = args$alternative, conf.int = TRUE,
                            conf.level = args$conf_level)
  list(outputs = wilcoxon_signed_rank_row(fit, first, second, args$levels), n_model = nrow(data))
}

# Exported-script lines (see script.R); must compute what run_wilcoxon_signed_rank does.
script_wilcoxon_signed_rank <- function(ctx) {
  a <- ctx$args
  list(helpers = "wilcoxon_signed_rank_row", code = script_fill(r"---(
# The difference is {{second}} - {{first}} (later minus earlier).
first <- data[[{{first_lit}}]]
second <- data[[{{second_lit}}]]
fit <- stats::wilcox.test(second, first, paired = TRUE, alternative = {{alternative}}, conf.int = TRUE,
                          conf.level = {{conf_level}})
result <- wilcoxon_signed_rank_row(fit, first, second, {{levels}}))---", list(
    first = a$levels[1], second = a$levels[2], first_lit = script_lit(a$levels[1]),
    second_lit = script_lit(a$levels[2]), alternative = script_lit(a$alternative),
    conf_level = script_lit(a$conf_level), levels = script_lit(a$levels))))
}

register_tool("continuous.wilcoxon_signed_rank", run_wilcoxon_signed_rank, calls = "stats::wilcox.test",
              script = script_wilcoxon_signed_rank)
