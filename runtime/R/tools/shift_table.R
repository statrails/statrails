# descriptive.shift_table: implementation of toolkits/descriptive/shift_table.yaml.
# Paired categorical outcome at two visits (one row per subject after the
# platform pairing step, with the outcome at each visit in the columns named
# by the two visit levels, and the group column when bound): counts of
# category at the first visit x category at the second.

# Long shift table: one row per group x first category x second category,
# every combination of the outcome's levels (zero counts included).
# percent_base = "baseline_row": percent of the subjects in that first-visit
# category; "total": percent of all pairs in the group. Plain R only.
shift_table_counts <- function(data, levels, outcome_levels, group = NULL, percent_base = "baseline_row") {
  cells <- if (is.null(group)) {
    list(list(group = "Overall", rows = seq_len(nrow(data))))
  } else {
    gl <- levels(droplevels(as.factor(data[[group]])))
    lapply(gl, function(g) list(group = g, rows = which(as.character(data[[group]]) == g)))
  }
  out <- list()
  for (cell in cells) {
    first <- factor(as.character(data[[levels[1]]][cell$rows]), outcome_levels)
    second <- factor(as.character(data[[levels[2]]][cell$rows]), outcome_levels)
    tab <- base::table(first, second)
    n <- sum(tab)
    for (i in seq_along(outcome_levels)) {
      row_total <- sum(tab[i, ])
      for (j in seq_along(outcome_levels)) {
        count <- tab[i, j]
        base <- if (percent_base == "total") n else row_total
        out[[length(out) + 1]] <- data.frame(
          group = cell$group, first = outcome_levels[i], second = outcome_levels[j],
          count = as.integer(count), percent = if (base > 0) 100 * count / base else NA_real_,
          n_first = as.integer(row_total), n_pairs = as.integer(n), stringsAsFactors = FALSE)
      }
    }
  }
  res <- do.call(rbind, out)
  rownames(res) <- NULL
  res
}

# The outcome levels in order: the factor's levels when the column is a
# factor (taken from either paired column), else the sorted distinct values.
shift_outcome_levels <- function(data, levels) {
  a <- data[[levels[1]]]
  if (is.factor(a)) return(levels(a))
  as.character(sort(unique(c(a, data[[levels[2]]]))))
}

run_shift_table <- function(data, roles, args) {
  lv <- args$levels
  out <- shift_table_counts(data, lv, shift_outcome_levels(data, lv), roles$group, args$percent_base)
  list(outputs = out, n_model = nrow(data))
}

script_shift_table <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  list(helpers = c("shift_outcome_levels", "shift_table_counts"), code = script_fill(r"---(
result <- shift_table_counts(data, {{levels}}, shift_outcome_levels(data, {{levels}}), group = {{group}},
                             percent_base = {{percent_base}}))---",
    list(levels = script_lit(a$levels), group = script_lit(r$group), percent_base = script_lit(a$percent_base))))
}

register_tool("descriptive.shift_table", run_shift_table, calls = "base::table", script = script_shift_table)
