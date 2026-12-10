# The R source stage of dataset preparation (statrails.data.sources).
#
#   Rscript runtime/R/load_source.R request.json
#
# request: {source, derive, script, out_parquet, out_sidecar}
#   source   "pkg::name" or an inline R expression, evaluated in baseenv
#   derive   {column: R expression}, applied in order with the columns in scope
#            (legacy; only with `source`)
#   script   instead of `source`: a prep.R file. It runs in its own directory
#            and its value (the last expression) must be a data frame.
#
# Writes <out_parquet> with plain values (factors as their level text) and
# <out_sidecar>, a JSON file holding what parquet would lose:
#   {"levels": {column: {"levels": [...], "ordered": bool}},
#    "labels": {column: label}}            (labels from a "label" attribute)
# The Python engine applies the levels as `levels_source: source`. It does no
# checks and builds no metadata: that is the engine's job.
#
# An inline source or a prep.R script runs arbitrary R, as R derive steps do,
# so it is trusted to the same degree as the datasets file.

invisible(Sys.setlocale("LC_COLLATE", "C"))

fail <- function(msg) {
  cat(msg, "\n", file = stderr())
  quit(status = 1, save = "no")
}

as_frame <- function(data, what) {
  if (!is.data.frame(data) && !is.table(data) && !is.matrix(data)) {
    fail(sprintf("%s is not a data frame (got %s)", what, class(data)[1]))
  }
  as.data.frame(data)
}

load_source <- function(source) {
  if (!is.character(source) || length(source) != 1L || !nzchar(trimws(source))) {
    fail("source must be pkg::name or an R expression")
  }
  data <- tryCatch(eval(parse(text = source), envir = baseenv()),
                   error = function(e) fail(sprintf("source '%s' failed: %s", source, conditionMessage(e))))
  as_frame(data, sprintf("source '%s'", source))
}

run_script <- function(script) {
  if (!file.exists(script)) fail(sprintf("source script not found: %s", basename(script)))
  old <- setwd(dirname(normalizePath(script)))
  on.exit(setwd(old))
  data <- tryCatch(source(basename(script), local = new.env(parent = globalenv()))$value,
                   error = function(e) fail(sprintf("source script %s failed: %s", basename(script), conditionMessage(e))))
  as_frame(data, sprintf("the value of %s", basename(script)))
}

# Plain values plus the sidecar: factors become text (levels kept aside),
# labels are kept aside, every other attribute but class/tzone is dropped.
write_plain <- function(data, out_parquet, out_sidecar) {
  levels <- list()
  labels <- list()
  for (name in names(data)) {
    x <- data[[name]]
    label <- attr(x, "label", exact = TRUE)
    if (is.character(label) && length(label) == 1 && !is.na(label) && nzchar(label)) labels[[name]] <- enc2utf8(label)
    if (is.factor(x)) {
      levels[[name]] <- list(levels = as.list(enc2utf8(levels(x))), ordered = is.ordered(x))
      x <- as.character(x)
    }
    attributes(x)[setdiff(names(attributes(x)), c("class", "tzone"))] <- NULL
    data[[name]] <- x
  }
  arrow::write_parquet(data, out_parquet)
  side <- list(levels = if (length(levels)) levels else structure(list(), names = character()),
               labels = if (length(labels)) labels else structure(list(), names = character()))
  writeLines(jsonlite::toJSON(side, auto_unbox = TRUE, null = "null"), out_sidecar, useBytes = TRUE)
}

main <- function() {
  args <- commandArgs(trailingOnly = TRUE)
  req <- jsonlite::fromJSON(paste(readLines(args[1], warn = FALSE, encoding = "UTF-8"), collapse = "\n"),
                            simplifyVector = FALSE)
  data <- if (!is.null(req$script)) run_script(req$script) else load_source(req$source)
  for (name in names(req$derive)) {
    data[[name]] <- tryCatch(eval(parse(text = req$derive[[name]]), envir = data, enclos = baseenv()),
                             error = function(e) fail(sprintf("derive %s = %s failed: %s", name, req$derive[[name]], conditionMessage(e))))
  }
  write_plain(data, req$out_parquet, req$out_sidecar)
}

if (sys.nframe() == 0L) main()
