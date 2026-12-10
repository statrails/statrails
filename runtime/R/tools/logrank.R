# survival.logrank: implementation of toolkits/survival/logrank.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows the model used>);
# run_request() in common.R checks n_model against n_used.

run_logrank <- function(data, roles, args) {
  f <- make_formula(surv_lhs(roles), c(bt(roles$group), strata_term(roles)))
  fit <- survdiff(f, data = data)
  obs <- if (is.matrix(fit$obs)) rowSums(fit$obs) else fit$obs
  expd <- if (is.matrix(fit$exp)) rowSums(fit$exp) else fit$exp
  k <- length(fit$n)
  if (args$alternative == "two.sided") {
    stat <- fit$chisq
    p <- fit$pvalue
  } else {
    stat <- (obs[2] - expd[2]) / sqrt(fit$var[2, 2])
    p <- one_sided_p(stat, args$alternative)
  }
  out <- data.frame(
    group = strata_labels(names(fit$n)),
    n_subjects = as.integer(fit$n),
    observed = as.integer(obs),
    expected = unname(expd),
    statistic = unname(stat),
    df = as.integer(k - 1),
    p_value = unname(p),
    stringsAsFactors = FALSE
  )
  list(outputs = out, n_model = sum(fit$n))
}

# Exported-script lines (see script.R); must compute what run_logrank does.
script_logrank <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  test <- if (a$alternative == "two.sided") r"---(
stat <- fit$chisq
p <- fit$pvalue)---" else script_fill(r"---(
# One-sided: z for the second group's observed minus expected events.
stat <- (obs[2] - expd[2]) / sqrt(fit$var[2, 2])
p <- one_sided_p(stat, {{alternative}}))---", list(alternative = script_lit(a$alternative)))
  list(helpers = c("strata_labels", if (a$alternative != "two.sided") "one_sided_p"), code = script_fill(r"---(
fit <- survdiff({{formula}}, data = data)
obs <- if (is.matrix(fit$obs)) rowSums(fit$obs) else fit$obs
expd <- if (is.matrix(fit$exp)) rowSums(fit$exp) else fit$exp
{{test}}
result <- data.frame(
  group = strata_labels(names(fit$n)),
  n_subjects = as.integer(fit$n),
  observed = as.integer(obs),
  expected = unname(expd),
  statistic = unname(stat),
  df = as.integer(length(fit$n) - 1),
  p_value = unname(p),
  stringsAsFactors = FALSE
))---", list(formula = script_formula(surv_lhs(r), c(bt(r$group), strata_term(r))), test = sub("^\n", "", test))))
}

register_tool("survival.logrank", run_logrank, calls = "survival::survdiff", script = script_logrank)
