# Prepare a declared dataset for the worker.
#
#   Rscript runtime/R/prepare_dataset.R < spec.json > metadata.json
#
# spec: {id, description, source ("pkg::name" or an R expression), derive ({column: R expression},
#        applied in order), column_roles ({time|event|event_type|subject_id|visit: column}),
#        out_dir}
#
# Writes <out_dir>/data.parquet and <out_dir>/metadata.json, and prints the
# metadata. Metadata holds no row-level values: column names, types, levels,
# column roles, n_missing, row count and a sha256 over a canonical
# serialization of the prepared data (read back from the parquet file, so the
# hash covers exactly what the tools see and does not depend on parquet bytes).

# Same collation as run_tool.R: C (byte) order on every platform.
invisible(Sys.setlocale("LC_COLLATE", "C"))

suppressPackageStartupMessages({
  library(jsonlite)
})

# canonical.R defines column_type, canonical_text, dataset_hash. A caller that
# sources this file for its functions (tests) sources canonical.R first.
if (!exists("column_type")) local({
  file_arg <- grep("^--file=", commandArgs(FALSE), value = TRUE)
  here <- if (length(file_arg)) dirname(normalizePath(sub("^--file=", "", file_arg[1]))) else getwd()
  sys.source(file.path(here, "canonical.R"), envir = globalenv())
})

fail <- function(msg) {
  cat(toJSON(list(status = "error", message = msg), auto_unbox = TRUE), "\n")
  quit(status = 1, save = "no")
}

# `source` is a package dataset ("pkg::name") or an inline R expression that
# builds the data (e.g. a published 2x2 table expanded with rep()); both are
# evaluated in baseenv, and exported scripts repeat it verbatim. An inline
# source runs arbitrary R, as derive steps already do, so it is trusted to
# the same degree as the datasets file. (Pending Tucker's sign-off.)
load_source <- function(source) {
  if (!is.character(source) || length(source) != 1L || !nzchar(trimws(source))) {
    fail("source must be pkg::name or an R expression")
  }
  data <- tryCatch(eval(parse(text = source), envir = baseenv()),
                   error = function(e) fail(sprintf("source '%s' failed: %s", source, conditionMessage(e))))
  if (!is.data.frame(data) && !is.table(data) && !is.matrix(data)) {
    fail(sprintf("source '%s' is not a data frame (got %s)", source, class(data)[1]))
  }
  as.data.frame(data)
}

# Contracts for the columns a dataset marks with a column role.
#   time        numeric, >= 0
#   event       integer 0/1 (1 = event)
#   event_type  factor: censoring level first, then 2+ event types
#   subject_id  no missing values; one row per subject, or one row per
#               (subject, visit) when the dataset also marks visit
#   visit       factor (level order = time order), no missing values
check_role_contracts <- function(data, roles) {
  for (role in names(roles)) {
    col <- roles[[role]]
    if (!(col %in% names(data))) fail(sprintf("column_roles.%s: no column '%s'", role, col))
    x <- data[[col]]
    switch(role,
      time = if (!is.numeric(x) || any(x < 0, na.rm = TRUE)) fail(sprintf("time column '%s' must be numeric and >= 0", col)),
      event = if (!is.integer(x) || !all(x %in% c(0L, 1L, NA))) fail(sprintf("event column '%s' must be integer 0/1 (1 = event)", col)),
      event_type = if (!is.factor(x) || nlevels(x) < 3) fail(sprintf("event_type column '%s' must be a factor: censoring level first, then 2+ event types", col)),
      subject_id = if (anyNA(x)) fail(sprintf("subject_id column '%s' has %d missing value(s)", col, sum(is.na(x)))),
      visit = {
        if (!is.factor(x)) fail(sprintf("visit column '%s' must be a factor whose level order is the time order; it is %s", col, class(x)[1]))
        if (anyNA(x)) fail(sprintf("visit column '%s' has %d missing value(s)", col, sum(is.na(x))))
      },
      fail(sprintf("unknown column role '%s'", role))
    )
  }
  if (!is.null(roles$subject_id)) {
    key <- if (!is.null(roles$visit)) data[c(roles$subject_id, roles$visit)] else data[roles$subject_id]
    n_dup <- sum(duplicated(key))
    if (n_dup) {
      fail(if (!is.null(roles$visit)) {
        sprintf("subject_id '%s' and visit '%s': %d duplicated (subject, visit) row(s); each subject has at most one row per visit",
                roles$subject_id, roles$visit, n_dup)
      } else {
        sprintf("subject_id '%s': %d duplicated value(s); without a visit column each subject has one row", roles$subject_id, n_dup)
      })
    }
  }
}

MAX_LISTED_LEVELS <- 50

# Column labels: the spec's `labels:` map, else a "label" attribute (as set
# by haven or Hmisc). Returns a named list (name -> label) of labelled columns.
column_labels <- function(data, spec_labels) {
  unknown <- setdiff(names(spec_labels), names(data))
  if (length(unknown)) fail(sprintf("labels: no column named %s", paste(unknown, collapse = ", ")))
  out <- list()
  for (name in names(data)) {
    label <- spec_labels[[name]] %||% attr(data[[name]], "label", exact = TRUE)
    if (is.character(label) && length(label) == 1 && !is.na(label) && nzchar(label)) out[[name]] <- enc2utf8(label)
  }
  out
}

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

main <- function() {
  spec <- fromJSON(paste(readLines(file("stdin"), warn = FALSE), collapse = "\n"), simplifyVector = FALSE)
  data <- load_source(spec$source)
  for (name in names(spec$derive)) {
    data[[name]] <- eval(parse(text = spec$derive[[name]]), envir = data, enclos = baseenv())
  }
  labels <- column_labels(data, spec$labels)  # before the attributes are stripped
  for (name in names(data)) attributes(data[[name]])[setdiff(names(attributes(data[[name]])), c("levels", "class"))] <- NULL
  roles <- spec$column_roles %||% list()
  check_role_contracts(data, roles)

  dir.create(spec$out_dir, recursive = TRUE, showWarnings = FALSE)
  path <- file.path(spec$out_dir, "data.parquet")
  arrow::write_parquet(data, path)
  data <- as.data.frame(arrow::read_parquet(path))

  role_of <- setNames(names(roles), unlist(roles))
  columns <- lapply(names(data), function(name) {
    column_metadata(name, data[[name]], role = unname(role_of[name]) %||% NULL, label = labels[[name]])
  })
  meta <- list(
    id = spec$id,
    description = spec$description %||% "",
    source = spec$source,
    n_rows = nrow(data),
    hash = dataset_hash(data),
    columns = columns,
    prepared_with = list(R = paste(R.version$major, R.version$minor, sep = "."),
                         arrow = as.character(utils::packageVersion("arrow")))
  )
  json <- toJSON(meta, auto_unbox = TRUE, null = "null", digits = NA, pretty = TRUE)
  writeLines(json, file.path(spec$out_dir, "metadata.json"))
  cat(json, "\n")
}

`%||%` <- function(a, b) if (is.null(a) || (length(a) == 1 && is.na(a))) b else a

if (sys.nframe() == 0L) main()
