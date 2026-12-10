# continuous.wilcoxon_rank_sum_hl: implementation of toolkits/continuous/wilcoxon_rank_sum_hl.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows used>).

wilcoxon_rank_sum_row <- function(fit, s) {
  data.frame(
    comparison = sprintf("%s vs %s", s$comparison, s$reference),
    estimate = unname(fit$estimate),
    lcl = fit$conf.int[1], ucl = fit$conf.int[2],
    w = unname(fit$statistic), p_value = fit$p.value,
    exact = grepl("exact", fit$method, fixed = TRUE), method = fit$method,
    n_comparison = length(s$x), median_comparison = stats::median(s$x),
    n_reference = length(s$y), median_reference = stats::median(s$y),
    stringsAsFactors = FALSE
  )
}

run_wilcoxon_rank_sum_hl <- function(data, roles, args) {
  check_reference(data, roles$group, args$reference)
  s <- two_group_split(data, roles$outcome, roles$group, args$reference)
  fit <- stats::wilcox.test(s$x, s$y, alternative = args$alternative, conf.int = TRUE, conf.level = args$conf_level)
  list(outputs = wilcoxon_rank_sum_row(fit, s), n_model = length(s$x) + length(s$y))
}

# Exported-script lines (see script.R); must compute what run_wilcoxon_rank_sum_hl does.
script_wilcoxon_rank_sum_hl <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  list(helpers = c("two_group_split", "wilcoxon_rank_sum_row"), code = script_fill(r"---(
# x = the comparison level, y = the reference level; the shift is x - y.
s <- two_group_split(data, {{outcome}}, {{group}}, {{reference}})
fit <- stats::wilcox.test(s$x, s$y, alternative = {{alternative}}, conf.int = TRUE, conf.level = {{conf_level}})
result <- wilcoxon_rank_sum_row(fit, s))---", list(
    outcome = script_lit(r$outcome), group = script_lit(r$group), reference = script_lit(a$reference),
    alternative = script_lit(a$alternative), conf_level = script_lit(a$conf_level))))
}

register_tool("continuous.wilcoxon_rank_sum_hl", run_wilcoxon_rank_sum_hl, calls = "stats::wilcox.test",
              script = script_wilcoxon_rank_sum_hl)
