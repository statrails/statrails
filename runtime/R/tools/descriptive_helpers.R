# Helpers shared by the descriptive tools (TK4). Plain R only: exported
# scripts inline them with script_helpers().

# The cells to summarize: per visit (if bound) x group level (if bound), plus
# an "Overall" cell per visit when grouped and `overall` is TRUE. Returns a
# list of list(visit, group, rows). Plain R only, so exported scripts inline it.
descriptive_cells <- function(data, group = NULL, visit = NULL, overall = TRUE) {
  visits <- if (is.null(visit)) list(NULL) else as.list(levels(droplevels(data[[visit]])))
  out <- list()
  for (v in visits) {
    in_v <- if (is.null(v)) rep(TRUE, nrow(data)) else as.character(data[[visit]]) == v
    if (!is.null(group)) {
      for (g in levels(data[[group]])) {
        rows <- which(in_v & as.character(data[[group]]) %in% g)
        if (length(rows)) out[[length(out) + 1]] <- list(visit = v, group = g, rows = rows)
      }
    }
    if (is.null(group) || isTRUE(overall)) out[[length(out) + 1]] <- list(visit = v, group = "Overall", rows = which(in_v))
  }
  out
}

# The levels a categorical variable is counted over: a factor's levels; a
# logical or numeric 0/1 column's sorted distinct values. Plain R only.
categorical_levels <- function(x) {
  if (is.factor(x)) return(levels(x))
  as.character(sort(unique(x[!is.na(x)])))
}

