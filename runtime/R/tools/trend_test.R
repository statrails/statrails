# categorical.trend_test: implementation of toolkits/categorical/trend_test.yaml.
# Cochran-Armitage test for a linear trend in a binary outcome's proportion
# across the ordered levels of `group`.

trend_test_core <- function(data, roles, args) {
  event <- outcome_event(data[[roles$outcome]], args$outcome_level)
  g <- droplevels(data[[roles$group]])
  x <- as.numeric(vapply(levels(g), function(l) sum(event[g == l]), numeric(1)))
  n <- as.numeric(vapply(levels(g), function(l) sum(g == l), numeric(1)))
  scores <- if (is.null(args$scores)) seq_along(n) else as.numeric(args$scores)
  pt <- stats::prop.trend.test(x, n, score = scores)
  # The sign of the trend: positive when the proportion rises with the score.
  s_bar <- sum(n * scores) / sum(n)
  z <- sign(sum(x * (scores - s_bar))) * sqrt(unname(pt$statistic))
  p <- switch(args$alternative,
    two.sided = pt$p.value,
    increasing = stats::pnorm(z, lower.tail = FALSE),
    decreasing = stats::pnorm(z)
  )
  data.frame(n_groups = length(n), n_total = as.integer(sum(n)), events = as.integer(sum(x)),
             statistic = unname(pt$statistic), z = z, df = 1L, p_value = p, alternative = args$alternative,
             scores = paste(format(scores), collapse = ", "), stringsAsFactors = FALSE)
}

run_trend_test <- function(data, roles, args) {
  k <- nlevels(droplevels(data[[roles$group]]))
  if (!is.null(args$scores) && length(args$scores) != k) {
    stop_runtime("invalid_arguments", sprintf("Argument 'scores' needs one value per level of '%s' (%d); got %d.",
                                              roles$group, k, length(args$scores)))
  }
  list(outputs = trend_test_core(data, roles, args), n_model = nrow(data))
}

register_tool("categorical.trend_test", run_trend_test, calls = "stats::prop.trend.test",
              script = function(ctx) cat_script("trend_test_core", "outcome_event", relevel = FALSE)(ctx))
