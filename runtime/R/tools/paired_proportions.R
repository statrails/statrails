# categorical.paired_proportions: implementation of toolkits/categorical/paired_proportions.yaml.
# Paired binary outcome at two visits (one row per subject after the platform
# pairing step): difference in proportions, second level minus first, and
# McNemar's test.

paired_proportions_core <- function(data, roles, args) {
  lv <- args$levels
  e1 <- outcome_event(data[[lv[1]]], args$outcome_level)
  e2 <- outcome_event(data[[lv[2]]], args$outcome_level)
  both <- sum(e1 & e2); first_only <- sum(e1 & !e2); second_only <- sum(!e1 & e2); neither <- sum(!e1 & !e2)
  # Rows: first visit (event, no event); columns: second visit (event, no event).
  m <- matrix(c(both, second_only, first_only, neither), 2)
  # ratesci counts (a, b, c, d): b = event at "condition 1" only; condition 1 is
  # the second visit, so the contrast is p(second) - p(first).
  sp <- ratesci::scorepairci(c(both, second_only, first_only, neither), contrast = "RD",
                             level = args$conf_level, skew = args$method == "scas")
  mc <- stats::mcnemar.test(m, correct = args$correct)
  # exact2x2::mcnemar.exact() is this call; it finds exact2x2() via do.call in the
  # caller's frame, so it fails unless the package is attached.
  p_exact <- if (isTRUE(args$exact)) exact2x2::exact2x2(m, paired = TRUE, alternative = "two.sided", tsmethod = "central")$p.value else NA_real_
  n <- nrow(data)
  data.frame(first = lv[1], second = lv[2], n_pairs = n, both = as.integer(both), first_only = as.integer(first_only),
             second_only = as.integer(second_only), neither = as.integer(neither),
             p_first = (both + first_only) / n, p_second = (both + second_only) / n,
             estimate = unname(sp$estimates[1, "est"]), lcl = unname(sp$estimates[1, "lower"]),
             ucl = unname(sp$estimates[1, "upper"]), mcnemar_statistic = unname(mc$statistic),
             p_value = mc$p.value, p_exact = p_exact, method = args$method, stringsAsFactors = FALSE)
}

run_paired_proportions <- function(data, roles, args) {
  list(outputs = paired_proportions_core(data, roles, args), n_model = nrow(data))
}

register_tool(
  "categorical.paired_proportions", run_paired_proportions,
  calls = list("ratesci::scorepairci" = NULL, "stats::mcnemar.test" = NULL, "exact2x2::exact2x2" = "isTRUE(exact)"),
  script = function(ctx) cat_script("paired_proportions_core", "outcome_event", relevel = FALSE)(ctx)
)
