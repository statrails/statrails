# continuous.kruskal_wallis: implementation of toolkits/continuous/kruskal_wallis.yaml.
# Rank test of equal distributions across 3+ independent groups (chi-square
# approximation, ties corrected). One output row per group; the test columns
# repeat on every row.

kruskal_wallis_table <- function(data, outcome, group) {
  y <- data[[outcome]]
  g <- droplevels(as.factor(data[[group]]))
  fit <- stats::kruskal.test(y, g)
  lv <- levels(g)
  out <- data.frame(
    group = lv,
    n = as.integer(vapply(lv, function(l) sum(g == l), numeric(1))),
    median = vapply(lv, function(l) stats::median(y[g == l]), numeric(1)),
    statistic = unname(fit$statistic), df = unname(fit$parameter), p_value = fit$p.value,
    method = fit$method, stringsAsFactors = FALSE)
  rownames(out) <- NULL
  out
}

run_kruskal_wallis <- function(data, roles, args) {
  list(outputs = kruskal_wallis_table(data, roles$outcome, roles$group), n_model = nrow(data))
}

script_kruskal_wallis <- function(ctx) {
  list(helpers = "kruskal_wallis_table", code = script_fill(r"---(
result <- kruskal_wallis_table(data, {{outcome}}, {{group}}))---",
    list(outcome = script_lit(ctx$roles$outcome), group = script_lit(ctx$roles$group))))
}

register_tool("continuous.kruskal_wallis", run_kruskal_wallis, calls = "stats::kruskal.test", script = script_kruskal_wallis)
