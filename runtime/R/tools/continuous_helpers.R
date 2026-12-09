# Helpers shared by the continuous toolkit's tools. Plain R only (no
# stop_runtime), so exported scripts can inline them with script_helpers().

# The outcome split by a 2-level group: x = the comparison level, y = the
# reference level (default: the first level). Every estimate is x - y, i.e.
# comparison - reference.
two_group_split <- function(data, outcome, group, reference) {
  g <- droplevels(data[[group]])
  lv <- levels(g)
  if (length(lv) != 2) stop(sprintf("Group '%s' must have exactly 2 levels; it has %d.", group, length(lv)), call. = FALSE)
  ref <- if (is.null(reference)) lv[1] else reference
  cmp <- setdiff(lv, ref)
  y <- data[[outcome]]
  list(x = y[g == cmp], y = y[g == ref], comparison = cmp, reference = ref)
}

# stop_runtime() when `reference` is given but is not a level of the group.
check_reference <- function(data, group, reference) {
  lv <- levels(droplevels(data[[group]]))
  if (!is.null(reference) && !(reference %in% lv)) {
    stop_runtime("invalid_arguments", sprintf("Reference '%s' is not a level of %s (levels: %s).",
                                              reference, group, paste(lv, collapse = ", ")))
  }
  invisible(reference)
}
