# descriptive.summary_categorical: implementation of toolkits/descriptive/summary_categorical.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows passed>). Missing values
# in `variable` columns may be present (na_action = available_case).

# Counts and percentages of each level of x (missing values allowed).
# denominator = "non_missing": percent of the non-missing values;
# "all": percent of all values, with a "Missing" row.
summary_categorical_rows <- function(x, lv, denominator = "non_missing") {
  counts <- as.vector(base::table(factor(as.character(x), levels = lv)))
  n <- sum(!is.na(x))
  n_missing <- sum(is.na(x))
  level <- lv
  if (denominator == "all") {
    counts <- c(counts, n_missing)
    level <- c(lv, "Missing")
  }
  denom <- if (denominator == "all") n + n_missing else n
  data.frame(level = level, count = as.integer(counts), percent = if (denom > 0) 100 * counts / denom else NA_real_,
             n = n, n_missing = n_missing, stringsAsFactors = FALSE)
}

summary_categorical_table <- function(data, variables, group = NULL, visit = NULL, denominator = "non_missing",
                                      overall = TRUE) {
  cells <- descriptive_cells(data, group, visit, overall)
  rows <- list()
  for (var in variables) {
    lv <- categorical_levels(data[[var]])
    for (cell in cells) {
      lead <- data.frame(variable = var, stringsAsFactors = FALSE)
      if (!is.null(visit)) lead$visit <- cell$visit
      lead$group <- cell$group
      rows[[length(rows) + 1]] <- cbind(lead, summary_categorical_rows(data[[var]][cell$rows], lv, denominator),
                                        row.names = NULL)
    }
  }
  out <- do.call(rbind, rows)
  rownames(out) <- NULL
  out
}

run_summary_categorical <- function(data, roles, args) {
  out <- summary_categorical_table(data, roles$variable, roles$group, roles$visit, args$denominator, isTRUE(args$overall))
  list(outputs = out, n_model = nrow(data))
}

script_summary_categorical <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  list(helpers = c("descriptive_cells", "categorical_levels", "summary_categorical_rows", "summary_categorical_table"),
       code = script_fill(r"---(
result <- summary_categorical_table(data, {{variable}}, group = {{group}}, visit = {{visit}},
                                    denominator = {{denominator}}, overall = {{overall}}))---",
    list(variable = script_lit(r$variable), group = script_lit(r$group), visit = script_lit(r$visit),
         denominator = script_lit(a$denominator), overall = script_lit(isTRUE(a$overall)))))
}

register_tool("descriptive.summary_categorical", run_summary_categorical, calls = "base::table",
              script = script_summary_categorical)
