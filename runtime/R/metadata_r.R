# column_metadata(): one column's metadata entry, computed in R.
#
# Dataset metadata is built by the Python engine (statrails.data.metadata);
# this R version of the same rules is kept for tests that check the
# binary/count min/max rules on R vectors (tests/test_categorical_platform.py).
# Needs column_type() from canonical.R.

MAX_LISTED_LEVELS <- 50

# One column's metadata entry. `integer_valued`, `min` and `max` are what the
# integer_valued, binary and count role types read on the server (ROLE_TYPES
# in common.R applies the same rules to the vector).
column_metadata <- function(name, x, role = NULL, label = NULL) {
  col <- list(name = name, type = column_type(x), role = role, label = label, n_missing = sum(is.na(x)))
  if (is.factor(x)) {
    # The level cap only limits what metadata lists; it never limits bindings.
    col$n_levels <- nlevels(x)
    if (nlevels(x) <= MAX_LISTED_LEVELS) col$levels <- as.list(levels(x)) else col$levels_truncated <- TRUE
  }
  if (is.numeric(x)) {
    col$integer_valued <- all(is.na(x) | x == round(x))
    # min/max of the non-missing values, for the binary and count role types.
    # Left out when there is none or one is infinite (JSON has no Inf).
    v <- x[!is.na(x)]
    if (length(v) && all(is.finite(v))) {
      col$min <- min(v)
      col$max <- max(v)
    }
  }
  col
}
