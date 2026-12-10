# StatRails R entrypoint.
#
# CLI:  Rscript runtime/R/run_tool.R < request.json > response.json
#       Rscript runtime/R/run_tool.R --describe    (runtime + tool declarations)
#
# Request JSON: {tool_id, roles, args, na_action, na_options?, data_path, cards_dir?}
# `data_path` is a parquet file prepared by the dataset engine
# (statrails.data); it is read through the contract.json beside it
# (read_contract in canonical.R). The response is the JSON built by
# run_request() in common.R.
#
# When sourced (e.g. by tests/run_golden.R), only the functions are defined;
# callers use run_request_json(req_json, data).

# Factor levels created from text (and so reference levels) follow the
# collation order; fix it to C (byte) order on every platform.
invisible(Sys.setlocale("LC_COLLATE", "C"))

if (!exists("STATRAILS_RUNTIME_DIR")) {
  local({
    file_arg <- grep("^--file=", commandArgs(FALSE), value = TRUE)
    dir <- if (length(file_arg)) dirname(normalizePath(sub("^--file=", "", file_arg[1]))) else getwd()
    assign("STATRAILS_RUNTIME_DIR", dir, envir = globalenv())
  })
}

source(file.path(STATRAILS_RUNTIME_DIR, "common.R"))
source(file.path(STATRAILS_RUNTIME_DIR, "canonical.R"))
source(file.path(STATRAILS_RUNTIME_DIR, "mi.R"))
source(file.path(STATRAILS_RUNTIME_DIR, "script.R"))
for (f in sort(list.files(file.path(STATRAILS_RUNTIME_DIR, "tools"), pattern = "\\.R$", full.names = TRUE))) {
  source(f)
}

read_dataset <- function(path) {
  if (is.null(path) || !file.exists(path)) {
    stop_runtime("data_unavailable", sprintf("Data file not found: %s", path %||% "<none>"))
  }
  contract <- file.path(dirname(path), "contract.json")
  if (!file.exists(contract)) {
    stop_runtime("data_unavailable", sprintf("No contract.json beside the data file %s", path))
  }
  tryCatch(read_contract(path, contract), error = function(e) {
    stop_runtime("data_unavailable", sprintf("The prepared data does not match its contract: %s", conditionMessage(e)))
  })
}

main <- function() {
  if ("--describe" %in% commandArgs(trailingOnly = TRUE)) {
    cat(to_json(describe_runtime()), "\n", sep = "")
    return(invisible())
  }
  input <- paste(readLines(file("stdin"), warn = FALSE), collapse = "\n")
  resp <- tryCatch({
    req <- jsonlite::fromJSON(input, simplifyVector = FALSE)
    data <- read_dataset(req$data_path)
    run_request(req, data)
  }, statrails_stop = function(e) {
    list(status = e$status, reason = e$reason, message = conditionMessage(e))
  }, error = function(e) {
    list(status = "error", reason = "bad_request", message = conditionMessage(e))
  })
  cat(to_json(resp), "\n", sep = "")
}

if (sys.nframe() == 0L) main()
