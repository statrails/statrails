# Dataset hash: sha256 over a canonical text serialization of the data.
# It covers column names, column types, factor levels and every value, so it
# changes if the source data or a derivation changes, and it does not depend on
# file formats or locale. Values use 17 significant digits, so equal hashes
# mean equal doubles.

column_type <- function(x) {
  if (is.factor(x)) "factor"
  else if (is.integer(x)) "integer"
  else if (is.numeric(x)) "numeric"
  else if (is.logical(x)) "logical"
  else "character"
}

canonical_text <- function(data) {
  cols <- lapply(names(data), function(name) {
    x <- data[[name]]
    type <- column_type(x)
    header <- paste(name, type, if (is.factor(x)) paste(levels(x), collapse = "|") else "", sep = "\t")
    vals <- if (is.factor(x) || is.character(x)) {
      as.character(x)
    } else if (is.numeric(x) && !is.integer(x)) {
      sprintf("%.17g", x)
    } else {
      as.character(x)
    }
    vals[is.na(x)] <- "NA"
    paste(c(header, vals), collapse = "\n")
  })
  paste(c(sprintf("rows\t%d", nrow(data)), unlist(cols)), collapse = "\n")
}

dataset_hash <- function(data) {
  paste0("sha256:", digest::digest(canonical_text(data), algo = "sha256", serialize = FALSE))
}
