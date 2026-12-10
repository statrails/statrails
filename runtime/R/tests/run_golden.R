# Golden harness: runs every golden test in every tool card through the same
# entrypoint the worker uses (run_request_json), and compares the response
# with `expected`.
#
#   Rscript runtime/R/tests/run_golden.R [--cards <dir>]
#
# Cards default to $STATRAILS_CARDS, then <repo>/toolkits. Exits non-zero if any
# test fails or any card has no numeric comparison.
#
# `expected` comes in three shapes:
#   (a) a list of keyed rows, matched to output rows by the KEY_FIELDS below;
#   (b) a map whose vector values are output columns, compared element-wise in
#       row (factor-level) order, and whose scalar values must hold in every row;
#   (c) a list of keyless rows (no key field), which must hold in every row.
# Map keys that are response-level fields (status, reason, check, n_missing,
# n_used, n_dropped) are compared with the response itself, exactly. Every
# expected key must be compared; one that can't be found fails the test.

local({
  file_arg <- grep("^--file=", commandArgs(FALSE), value = TRUE)
  here <- if (length(file_arg)) dirname(normalizePath(sub("^--file=", "", file_arg[1]))) else getwd()
  assign("STATRAILS_RUNTIME_DIR", normalizePath(file.path(here, "..")), envir = globalenv())
})
source(file.path(STATRAILS_RUNTIME_DIR, "run_tool.R"))

KEY_FIELDS <- c("group", "term", "measure", "cause", "visit", "variable", "level", "variable1", "variable2", "first", "second", "stat",
                "type", "pattern")
RESPONSE_FIELDS <- c("status", "reason", "check", "n_missing", "n_used", "n_dropped")

parse_cli <- function(args) {
  cards <- NULL
  i <- 1
  while (i <= length(args)) {
    if (args[i] == "--cards" && i < length(args)) {
      cards <- args[i + 1]
      i <- i + 2
    } else {
      stop("Unknown argument: ", args[i])
    }
  }
  normalizePath(cards %||% default_cards_dir(), mustWork = TRUE)
}

build_data <- function(test) {
  data <- eval(parse(text = test$dataset), envir = baseenv())
  data <- as.data.frame(data)
  for (name in names(test$derive)) {
    data[[name]] <- eval(parse(text = test$derive[[name]]), envir = data, enclos = baseenv())
  }
  data
}

# Compares one expected value with what the response gave.
# Returns list(ok, numeric, msg).
compare_value <- function(want, got, tol, label, exact = FALSE) {
  if (is.null(got)) return(list(ok = FALSE, numeric = FALSE, msg = sprintf("%s: missing from response", label)))
  if (is.null(want)) {
    ok <- length(got) == 0 || all(is.na(unlist(got)))
    return(list(ok = ok, numeric = FALSE, msg = sprintf("%s: want null, got %s", label, toString(got))))
  }
  if (is.logical(want) || is.character(want)) {
    ok <- identical(as.character(unlist(got)), as.character(want))
    return(list(ok = ok, numeric = FALSE, msg = sprintf("%s: want %s, got %s", label, toString(want), toString(got))))
  }
  got <- suppressWarnings(as.numeric(unlist(got)))
  if (length(got) != 1 || is.na(got)) {
    return(list(ok = FALSE, numeric = TRUE, msg = sprintf("%s: want %s, got %s", label, want, toString(got))))
  }
  ok <- if (exact) got == want else abs(got - want) <= tol * max(1, abs(want))
  list(ok = ok, numeric = TRUE, msg = sprintf("%s: want %.10g, got %.10g (tol %g)", label, want, got, tol))
}

column <- function(rows, key) lapply(rows, function(r) r[[key]])

compare_response_field <- function(key, want, resp) {
  if (key == "n_missing") {
    got <- resp$n_missing
    res <- lapply(names(want), function(col) compare_value(want[[col]], got[[col]], 0, paste0("n_missing.", col), exact = TRUE))
    return(res)
  }
  list(compare_value(want, resp[[key]], 0, key, exact = TRUE))
}

compare_map <- function(expected, resp, tol) {
  results <- list()
  rows <- resp$outputs
  for (key in names(expected)) {
    want <- expected[[key]]
    if (key %in% RESPONSE_FIELDS) {
      results <- c(results, compare_response_field(key, want, resp))
    } else if (!length(rows) || !all(vapply(rows, function(r) key %in% names(r), logical(1)))) {
      results <- c(results, list(list(ok = FALSE, numeric = FALSE, msg = sprintf("%s: not in response or outputs", key))))
    } else if (length(want) > 1) {
      got <- column(rows, key)
      if (length(got) != length(want)) {
        results <- c(results, list(list(ok = FALSE, numeric = FALSE,
          msg = sprintf("%s: want %d values, got %d rows", key, length(want), length(got)))))
      } else {
        for (i in seq_along(want)) {
          results <- c(results, list(compare_value(want[[i]], got[[i]], tol, sprintf("%s[%d]", key, i))))
        }
      }
    } else {
      got <- column(rows, key)
      for (i in seq_along(got)) {
        results <- c(results, list(compare_value(want, got[[i]], tol, sprintf("%s (row %d)", key, i))))
      }
    }
  }
  results
}

compare_rows <- function(expected, resp, tol) {
  results <- list()
  rows <- resp$outputs
  for (want_row in expected) {
    keys <- intersect(names(want_row), KEY_FIELDS)
    if (length(keys)) {
      match <- Filter(function(r) all(vapply(keys, function(k) identical(as.character(r[[k]]), as.character(want_row[[k]])), logical(1))), rows)
      label <- paste(sprintf("%s=%s", keys, unlist(want_row[keys])), collapse = ",")
      if (length(match) != 1) {
        results <- c(results, list(list(ok = FALSE, numeric = FALSE,
          msg = sprintf("[%s]: %d matching output rows (want 1)", label, length(match)))))
        next
      }
      targets <- match
    } else {
      label <- "keyless"
      targets <- rows
      if (!length(targets)) {
        results <- c(results, list(list(ok = FALSE, numeric = FALSE, msg = "[keyless]: no output rows")))
        next
      }
    }
    for (k in setdiff(names(want_row), keys)) {
      for (i in seq_along(targets)) {
        results <- c(results, list(compare_value(want_row[[k]], targets[[i]][[k]], tol, sprintf("[%s] %s", label, k))))
      }
    }
  }
  results
}

run_test <- function(card, test, cards_dir) {
  data <- build_data(test)
  req <- list(tool_id = card$id, roles = test$roles, args = test$args %||% setNames(list(), character()),
              na_action = test$na_action %||% "refuse")
  if (!is.null(test$na_options)) req$na_options <- test$na_options
  resp_json <- run_request_json(to_json(req), data, cards_dir)
  resp <- jsonlite::fromJSON(resp_json, simplifyVector = FALSE)
  tol <- test$tolerance %||% 1e-6
  expected <- test$expected
  results <- list()
  if (is.null(names(expected))) {
    results <- c(results, list(compare_value("ok", resp$status, 0, "status")))
    results <- c(results, compare_rows(expected, resp, tol))
  } else {
    if (!("status" %in% names(expected))) {
      results <- c(results, list(compare_value("ok", resp$status, 0, "status")))
    }
    results <- c(results, compare_map(expected, resp, tol))
  }
  if (!identical(resp$status, "ok") && !identical(resp$status, expected$status)) {
    results <- c(results, list(list(ok = FALSE, numeric = FALSE,
      msg = sprintf("response %s/%s: %s", resp$status, resp$reason %||% "", resp$message %||% ""))))
  }
  # An ok result must come from the declared package functions (register_tool).
  if (identical(resp$status, "ok") && !isTRUE(resp$implementation$verified)) {
    results <- c(results, list(list(ok = FALSE, numeric = FALSE,
      msg = "implementation not verified: the declared package functions were not all called")))
  }
  list(
    ok = all(vapply(results, function(r) isTRUE(r$ok), logical(1))),
    n_numeric = sum(vapply(results, function(r) isTRUE(r$numeric), logical(1))),
    n_compared = length(results),
    failures = Filter(function(r) !isTRUE(r$ok), results)
  )
}

main_golden <- function() {
  cards_dir <- parse_cli(commandArgs(trailingOnly = TRUE))
  files <- sort(list.files(cards_dir, pattern = "\\.ya?ml$", recursive = TRUE, full.names = TRUE))
  cat(sprintf("Golden tests: %d card(s) in %s\n\n", length(files), cards_dir))
  n_fail <- 0L
  n_tests <- 0L
  vacuous <- character()
  for (f in files) {
    card <- yaml::read_yaml(f)
    card_numeric <- 0L
    for (test in card$golden_tests) {
      n_tests <- n_tests + 1L
      res <- tryCatch(run_test(card, test, cards_dir), error = function(e) {
        list(ok = FALSE, n_numeric = 0L, n_compared = 0L,
             failures = list(list(msg = paste("harness error:", conditionMessage(e)))))
      })
      card_numeric <- card_numeric + res$n_numeric
      cat(sprintf("%s  %s :: %s (%d compared, %d numeric)\n", if (res$ok) "PASS" else "FAIL",
                  card$id, test$name, res$n_compared, res$n_numeric))
      if (!res$ok) {
        n_fail <- n_fail + 1L
        for (fl in res$failures) cat("      ", fl$msg, "\n", sep = "")
      }
    }
    if (card_numeric == 0L) vacuous <- c(vacuous, card$id)
  }
  cat(sprintf("\n%d test(s), %d failed.\n", n_tests, n_fail))
  if (length(vacuous)) {
    cat(sprintf("Cards with no numeric comparison: %s\n", paste(vacuous, collapse = ", ")))
  }
  quit(status = if (n_fail > 0 || length(vacuous) > 0) 1L else 0L, save = "no")
}

if (sys.nframe() == 0L) main_golden()
