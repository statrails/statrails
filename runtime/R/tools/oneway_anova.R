# continuous.oneway_anova: implementation of toolkits/continuous/oneway_anova.yaml.
# Overall test of equal means across 3+ independent groups: Welch's ANOVA by
# default (var_equal = false), the classic F test with var_equal = true.
# One output row per group; the test columns repeat on every row.

# stats::oneway.test has only a formula interface and checks
# length(as.character(formula)) == 3. formula.tools (loaded with logistf)
# registers an as.character.formula method that returns one string, which
# breaks that check for the rest of the R process. Set that method aside for
# the call and put it back afterwards. Plain R only.
oneway_test_plain <- function(y, g, var_equal) {
  tbl <- get(".__S3MethodsTable__.", envir = baseenv())
  if (exists("as.character.formula", envir = tbl, inherits = FALSE)) {
    saved <- get("as.character.formula", envir = tbl, inherits = FALSE)
    rm("as.character.formula", envir = tbl)
    on.exit(assign("as.character.formula", saved, envir = tbl), add = TRUE)
  }
  stats::oneway.test(y ~ g, var.equal = isTRUE(var_equal))
}

oneway_anova_table <- function(data, outcome, group, var_equal = FALSE) {
  y <- data[[outcome]]
  g <- droplevels(as.factor(data[[group]]))
  fit <- oneway_test_plain(y, g, var_equal)
  lv <- levels(g)
  out <- data.frame(
    group = lv,
    n = as.integer(vapply(lv, function(l) sum(g == l), numeric(1))),
    mean = vapply(lv, function(l) mean(y[g == l]), numeric(1)),
    sd = vapply(lv, function(l) stats::sd(y[g == l]), numeric(1)),
    statistic = unname(fit$statistic), df1 = unname(fit$parameter[1]), df2 = unname(fit$parameter[2]),
    p_value = fit$p.value, method = fit$method, stringsAsFactors = FALSE)
  rownames(out) <- NULL
  out
}

run_oneway_anova <- function(data, roles, args) {
  list(outputs = oneway_anova_table(data, roles$outcome, roles$group, args$var_equal), n_model = nrow(data))
}

script_oneway_anova <- function(ctx) {
  list(helpers = c("oneway_test_plain", "oneway_anova_table"), code = script_fill(r"---(
result <- oneway_anova_table(data, {{outcome}}, {{group}}, var_equal = {{var_equal}}))---",
    list(outcome = script_lit(ctx$roles$outcome), group = script_lit(ctx$roles$group),
         var_equal = script_lit(isTRUE(ctx$args$var_equal)))))
}

register_tool("continuous.oneway_anova", run_oneway_anova, calls = "stats::oneway.test", script = script_oneway_anova)
