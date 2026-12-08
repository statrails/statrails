# Prepare a declared dataset for the worker.
#
#   Rscript runtime/R/prepare_dataset.R < spec.json > metadata.json
#
# spec: {id, description, source ("pkg::name"), derive ({column: R expression},
#        applied in order), column_roles ({time|event|event_type: column}),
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

fail <- function(msg) {
  cat(toJSON(list(status = "error", message = msg), auto_unbox = TRUE), "\n")
  quit(status = 1, save = "no")
}

load_source <- function(source) {
  if (!grepl("^[A-Za-z0-9.]+::[A-Za-z0-9._]+$", source)) fail(sprintf("source must be pkg::name, got '%s'", source))
  as.data.frame(eval(parse(text = source), envir = baseenv()))
}

check_role_contracts <- function(data, roles) {
  for (role in names(roles)) {
    col <- roles[[role]]
    if (!(col %in% names(data))) fail(sprintf("column_roles.%s: no column '%s'", role, col))
    x <- data[[col]]
    switch(role,
      time = if (!is.numeric(x) || any(x < 0, na.rm = TRUE)) fail(sprintf("time column '%s' must be numeric and >= 0", col)),
      event = if (!is.integer(x) || !all(x %in% c(0L, 1L, NA))) fail(sprintf("event column '%s' must be integer 0/1 (1 = event)", col)),
      event_type = if (!is.factor(x) || nlevels(x) < 3) fail(sprintf("event_type column '%s' must be a factor: censoring level first, then 2+ event types", col)),
      fail(sprintf("unknown column role '%s'", role))
    )
  }
}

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

main <- function() {
  spec <- fromJSON(paste(readLines(file("stdin"), warn = FALSE), collapse = "\n"), simplifyVector = FALSE)
  data <- load_source(spec$source)
  for (name in names(spec$derive)) {
    data[[name]] <- eval(parse(text = spec$derive[[name]]), envir = data, enclos = baseenv())
  }
  for (name in names(data)) attributes(data[[name]])[setdiff(names(attributes(data[[name]])), c("levels", "class"))] <- NULL
  roles <- spec$column_roles %||% list()
  check_role_contracts(data, roles)

  dir.create(spec$out_dir, recursive = TRUE, showWarnings = FALSE)
  path <- file.path(spec$out_dir, "data.parquet")
  arrow::write_parquet(data, path)
  data <- as.data.frame(arrow::read_parquet(path))

  role_of <- setNames(names(roles), unlist(roles))
  columns <- lapply(names(data), function(name) {
    x <- data[[name]]
    col <- list(name = name, type = column_type(x), role = unname(role_of[name]) %||% NULL,
                n_missing = sum(is.na(x)))
    if (is.factor(x)) col$levels <- as.list(levels(x))
    if (is.numeric(x)) col$integer_valued <- all(is.na(x) | x == round(x))
    col
  })
  meta <- list(
    id = spec$id,
    description = spec$description %||% "",
    source = spec$source,
    n_rows = nrow(data),
    hash = paste0("sha256:", digest::digest(canonical_text(data), algo = "sha256", serialize = FALSE)),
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
