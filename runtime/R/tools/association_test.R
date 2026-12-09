# categorical.association_test: implementation of toolkits/categorical/association_test.yaml.
# Test of independence between a categorical outcome and a grouping factor
# (chi-square or Fisher's exact; CMH general association with strata).

association_test_core <- function(data, roles, args) {
  y <- droplevels(factor(data[[roles$outcome]]))
  g <- droplevels(data[[roles$group]])
  if (!is.null(roles$strata)) {
    s <- interaction(data[roles$strata], drop = TRUE, sep = "/")
    h <- stats::mantelhaen.test(table(g, y, s), correct = args$correct)
    test <- "cmh"
  } else {
    test <- assoc_choose_test(args$test, y, g)
    tab <- table(g, y)
    h <- if (test == "chisq") stats::chisq.test(tab, correct = args$correct) else stats::fisher.test(tab)
  }
  data.frame(test = test, statistic = if (is.null(h$statistic)) NA_real_ else unname(h$statistic),
             df = if (is.null(h$parameter)) NA_real_ else unname(h$parameter),
             p_value = h$p.value, n_total = nrow(data), n_outcome_levels = nlevels(y), n_groups = nlevels(g),
             method = h$method, stringsAsFactors = FALSE)
}

run_association_test <- function(data, roles, args) {
  list(outputs = association_test_core(data, roles, args), n_model = nrow(data))
}

register_tool(
  "categorical.association_test", run_association_test,
  calls = list(
    "stats::chisq.test" = "is.null(strata) && assoc_choose_test(test, outcome, group) == 'chisq'",
    "stats::fisher.test" = "is.null(strata) && assoc_choose_test(test, outcome, group) == 'fisher'",
    "stats::mantelhaen.test" = "!is.null(strata)"
  ),
  script = function(ctx) cat_script("association_test_core", "assoc_choose_test", relevel = FALSE)(ctx)
)
