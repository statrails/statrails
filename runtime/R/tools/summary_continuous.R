# descriptive.summary_continuous: implementation of toolkits/descriptive/summary_continuous.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows passed>); run_request()
# in common.R checks n_model against n_used. Missing values in `variable`
# columns may be present (na_action = available_case): each row reports its
# own n (non-missing) and n_missing.

# One summary row for the values x (missing values allowed).
summary_continuous_row <- function(x, ci = "none", conf_level = 0.95, quantile_type = 7) {
  v <- x[!is.na(x)]
  n <- length(v)
  q <- if (n) stats::quantile(v, c(0.25, 0.5, 0.75), type = quantile_type, names = FALSE) else rep(NA_real_, 3)
  row <- data.frame(n = n, n_missing = sum(is.na(x)),
                    mean = if (n) mean(v) else NA_real_, sd = if (n >= 2) stats::sd(v) else NA_real_,
                    median = q[2], q1 = q[1], q3 = q[3],
                    min = if (n) min(v) else NA_real_, max = if (n) max(v) else NA_real_)
  if (ci == "mean") {
    lim <- if (n >= 2) stats::t.test(v, conf.level = conf_level)$conf.int else c(NA_real_, NA_real_)
    row$lcl <- lim[1]
    row$ucl <- lim[2]
  } else if (ci == "median") {
    # Exact (binomial order-statistic) interval: DescTools' default method.
    lim <- if (n >= 1) DescTools::MedianCI(v, conf.level = conf_level, method = "exact")[2:3] else c(NA_real_, NA_real_)
    row$lcl <- unname(lim[1])
    row$ucl <- unname(lim[2])
  }
  row
}

# Every variable x cell. `variables` are column names in `data`.
summary_continuous_table <- function(data, variables, group = NULL, visit = NULL, ci = "none", conf_level = 0.95,
                                     quantile_type = 7, overall = TRUE) {
  cells <- descriptive_cells(data, group, visit, overall)
  rows <- list()
  for (var in variables) {
    for (cell in cells) {
      lead <- data.frame(variable = var, stringsAsFactors = FALSE)
      if (!is.null(visit)) lead$visit <- cell$visit
      lead$group <- cell$group
      rows[[length(rows) + 1]] <- cbind(lead, summary_continuous_row(data[[var]][cell$rows], ci, conf_level, quantile_type))
    }
  }
  out <- do.call(rbind, rows)
  rownames(out) <- NULL
  out
}

run_summary_continuous <- function(data, roles, args) {
  out <- summary_continuous_table(data, roles$variable, roles$group, roles$visit, args$ci, args$conf_level,
                                  args$quantile_type, isTRUE(args$overall))
  list(outputs = out, n_model = nrow(data))
}

# Exported-script lines (see script.R); must compute what run_summary_continuous does.
script_summary_continuous <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  list(helpers = c("descriptive_cells", "summary_continuous_row", "summary_continuous_table"), code = script_fill(r"---(
result <- summary_continuous_table(data, {{variable}}, group = {{group}}, visit = {{visit}}, ci = {{ci}},
                                   conf_level = {{conf_level}}, quantile_type = {{quantile_type}}, overall = {{overall}}))---",
    list(variable = script_lit(r$variable), group = script_lit(r$group), visit = script_lit(r$visit),
         ci = script_lit(a$ci), conf_level = script_lit(a$conf_level), quantile_type = script_lit(a$quantile_type),
         overall = script_lit(isTRUE(a$overall)))))
}

register_tool("descriptive.summary_continuous", run_summary_continuous,
              calls = list("stats::sd" = NULL, "stats::quantile" = NULL,
                           "stats::t.test" = "ci == 'mean'", "DescTools::MedianCI" = "ci == 'median'"),
              script = script_summary_continuous)
