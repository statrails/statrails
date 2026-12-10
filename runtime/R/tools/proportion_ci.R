# categorical.proportion_ci: implementation of toolkits/categorical/proportion_ci.yaml.
# A proportion and its confidence interval, overall or per level of `group`.

proportion_ci_core <- function(data, roles, args) {
  event <- outcome_event(data[[roles$outcome]], args$outcome_level)
  g <- if (is.null(roles$group)) factor(rep("overall", nrow(data))) else droplevels(data[[roles$group]])
  rows <- lapply(levels(g), function(l) {
    x <- sum(event[g == l])
    n <- sum(g == l)
    ci <- switch(args$method,
      wilson = stats::prop.test(x, n, correct = FALSE, conf.level = args$conf_level)$conf.int,
      `clopper-pearson` = stats::binom.test(x, n, conf.level = args$conf_level)$conf.int,
      DescTools::BinomCI(x, n, conf.level = args$conf_level, method = args$method)[1, c("lwr.ci", "upr.ci")]
    )
    data.frame(group = l, n_total = as.integer(n), events = as.integer(x), proportion = x / n,
               lcl = unname(ci[1]), ucl = unname(ci[2]), method = args$method, stringsAsFactors = FALSE)
  })
  do.call(rbind, rows)
}

run_proportion_ci <- function(data, roles, args) {
  list(outputs = proportion_ci_core(data, roles, args), n_model = nrow(data))
}

register_tool(
  "categorical.proportion_ci", run_proportion_ci,
  calls = list(
    "stats::prop.test" = "method == 'wilson'",
    "stats::binom.test" = "method == 'clopper-pearson'",
    "DescTools::BinomCI" = "method %in% c('agresti-coull', 'jeffreys', 'wald')"
  ),
  script = function(ctx) cat_script("proportion_ci_core", "outcome_event", relevel = FALSE)(ctx)
)
