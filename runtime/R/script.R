# Exported (L2) scripts: a standalone R script per ok run that recomputes the
# result from the prepared data (data.parquet + contract.json beside it, made
# by the exported prep.py or copied with `statrails data export`) with the
# pinned packages only. It never sources StatRails code and needs no
# repository files.
#
# render_script(entry, ctx) builds the shared parts, in this order:
#   header -> collation (backup) -> library() -> version guard -> inlined
#   read_contract() + dataset_hash_v2() -> data and hash check -> inlined
#   coerce_columns() -> bound columns with explicit factor levels -> (paired
#   cards) the two paired visits -> missing values, droplevels -> (paired
#   cards) inlined pair_rows() -> preconditions (as comments) -> the tool's own lines
#   (entry$script(ctx), which must create `result`) -> print(result) ->
#   sessionInfo() and .libPaths().
# Each tool file defines script_<tool>(ctx) and registers it with
# register_tool(..., script = script_<tool>). tests/test_export_scripts.py
# checks every golden test's script against the run's outputs.

# An R literal that evaluates back to exactly `x`.
script_lit <- function(x) {
  if (is.null(x)) return("NULL")
  s <- paste(deparse(x), collapse = " ")
  if (!identical(eval(parse(text = s), envir = baseenv()), x)) {
    s <- paste(deparse(x, control = c("keepNA", "keepInteger", "niceNames", "showAttributes", "digits17")),
               collapse = " ")
  }
  s
}

script_formula <- function(lhs, rhs) {
  paste(lhs, "~", if (length(rhs)) paste(rhs, collapse = " + ") else "1")
}

# Replace {{name}} placeholders in a template.
script_fill <- function(template, values) {
  for (name in names(values)) template <- gsub(paste0("{{", name, "}}"), values[[name]], template, fixed = TRUE)
  if (grepl("{{", template, fixed = TRUE)) stop("script template has an unfilled placeholder: ", template)
  sub("^\n", "", template)
}

# Definitions of runtime helper functions, for inlining into a script.
script_helpers <- function(names) {
  unlist(lapply(names, function(name) {
    lines <- deparse(get(name, mode = "function"))
    lhs <- if (make.names(name) == name) name else paste0("`", name, "`")
    c(paste(lhs, "<-", lines[1]), lines[-1])
  }))
}

# Lines that relevel an exposure/group factor the way relevel_reference() does.
script_relevel <- function(ctx, col, reference) {
  if (is.null(col) || is.null(ctx$levels[[col]])) return(character())
  c(sprintf("data[[%s]] <- droplevels(data[[%s]])", script_lit(col), script_lit(col)),
    if (!is.null(reference)) {
      sprintf("data[[%s]] <- stats::relevel(data[[%s]], ref = %s)", script_lit(col), script_lit(col), script_lit(reference))
    })
}

# Lines that compute the binary outcome indicator (TRUE = the outcome_level the
# run used) the way the tool does: the outcome_event() helper, inlined, then
# `<var> <- outcome_event(data[[col]], outcome_level)`. `col` may be a paired
# visit column. Each tool calls this once per indicator it needs.
script_outcome_event <- function(ctx, col, var = "event", helper = TRUE) {
  c(if (helper) script_helpers("outcome_event"),
    sprintf("%s <- outcome_event(data[[%s]], %s)", var, script_lit(col), script_lit(ctx$args$outcome_level)))
}

# The missing-value step for `na_action` on a data frame of the bound columns
# `cols`. `available_cols`: the columns whose missing values available_case
# keeps (roles whose na_policy lists it).
script_na_lines <- function(na_action, cols, available_cols = NULL, mi_cols = NULL) {
  if (identical(na_action, "multiple_imputation")) {
    drop_cols <- setdiff(cols, mi_cols)
    return(c(
      "# na_action = multiple_imputation: missing values in the columns of roles whose na_policy",
      sprintf("# lists multiple_imputation (%s) are imputed below. Rows with a missing value in any",
              paste(intersect(cols, mi_cols), collapse = ", ")),
      "# other bound column are dropped, as under complete_case.",
      if (length(drop_cols)) {
        sprintf("data <- data[stats::complete.cases(data[%s]), , drop = FALSE]", script_lit(drop_cols))
      } else {
        "# (no other bound columns)"
      }))
  }
  if (identical(na_action, "complete_case")) {
    return(c("# na_action = complete_case: drop rows with a missing value in a bound column.",
             "data <- data[stats::complete.cases(data), , drop = FALSE]"))
  }
  if (identical(na_action, "available_case")) {
    drop_cols <- setdiff(cols, available_cols)
    return(c(
      "# na_action = available_case: missing values are kept in the columns of roles whose na_policy",
      sprintf("# lists available_case (%s); each summary reports its own n and n_missing. Rows with a",
              paste(intersect(cols, available_cols), collapse = ", ")),
      "# missing value in any other bound column are dropped, as under complete_case.",
      if (length(drop_cols)) {
        sprintf("data <- data[stats::complete.cases(data[%s]), , drop = FALSE]", script_lit(drop_cols))
      } else {
        "# (no other bound columns)"
      }))
  }
  c("# na_action = refuse: the run found no missing values in the bound columns.",
    'if (anyNA(data)) stop("The bound columns have missing values; the run had none.")')
}

# Composition (TK4): the exported-script lines for one run_subtool() call, for
# a composing tool's script_<tool>(ctx). `ctx` is the composing tool's context;
# `roles`, `args` and `na_action` are what the composing tool passed to
# run_subtool(). Returns list(helpers, code): `helpers` are the subtool
# template's helper functions (the composing template collects them), and
# `code` is one R expression, `local({...})`, that takes the current `data`,
# repeats run_subtool's data steps (bound columns, coercion, missing values,
# droplevels) and evaluates to the subtool's `result`. Not rendered
# automatically per call: the composing template decides where each goes.
script_subtool <- function(id, ctx, roles, args = list(), na_action = "refuse") {
  entry <- registered_tool(id)
  if (is.null(entry$script)) stop(sprintf("subtool %s has no script template", id))
  card <- load_card(id, ctx$cards_dir)
  roles <- normalize_roles(roles)
  sub_ctx <- list(card = card, roles = roles, args = resolve_args(card, args), na_action = na_action,
                  levels = ctx$levels[intersect(names(ctx$levels), unique(unlist(roles)))], cards_dir = ctx$cards_dir)
  tool <- entry$script(sub_ctx)
  cols <- unique(unlist(roles))
  available <- unique(unlist(roles[intersect(names(roles), na_policy_roles(card, "available_case"))]))
  droplevel_lines <- unlist(lapply(intersect(c("group", "exposure", "strata"), names(roles)), function(r) {
    sprintf("if (is.factor(data[[%s]])) data[[%s]] <- droplevels(data[[%s]])", script_lit(roles[[r]]),
            script_lit(roles[[r]]), script_lit(roles[[r]]))
  }))
  body <- c(
    sprintf("# %s (card %s), na_action = %s", id, card$version, na_action),
    # The subtool's own roles: templates (e.g. the categorical tools') read `roles`.
    sprintf("roles <- %s", script_lit(roles)),
    sprintf("data <- coerce_columns(data[%s], roles)$data", script_lit(cols)),
    script_na_lines(na_action, cols, available),
    droplevel_lines,
    tool$code,
    "result"
  )
  list(helpers = tool$helpers %||% character(),
       code = paste(c("local({", paste0("  ", unlist(strsplit(paste(body, collapse = "\n"), "\n", fixed = TRUE))), "})"),
                    collapse = "\n"))
}

# Multiple imputation (TK5): impute with mice, run the tool's lines on each
# completed dataset, pool with Rubin's rules (mi.R helpers, inlined).
script_mi_lines <- function(mi, cols, code, args) {
  body <- unlist(strsplit(paste(code, collapse = "\n"), "\n", fixed = TRUE))
  c(script_helpers(c("mi_impute", "mi_complete", "mi_pool")),
    sprintf("# Multiple imputation: m = %d completed datasets from mice (seed %d), the analysis on each,", mi$m, mi$seed),
    "# then the estimates pooled with Rubin's rules (Barnard-Rubin df).",
    sprintf("mi <- mi_impute(data, m = %dL, seed = %dL)", mi$m, mi$seed),
    "results <- lapply(seq_len(mi$imp$m), function(i) {",
    sprintf("  data <- mi_complete(mi, i, %s)", script_lit(cols)),
    paste0("  ", body),
    "  result",
    "})",
    sprintf("block <- %s", script_lit(mi$block)),
    sprintf("args <- %s", script_lit(args)),
    "result <- mi_pool(results, block, args)$outputs")
}

script_section <- function(title) {
  paste0("\n# ---- ", title, " ", strrep("-", max(3, 72 - nchar(title))))
}

render_script <- function(entry, ctx) {
  tool <- entry$script(ctx)
  # Packages of the calls that applied to the run (all declared calls if not given).
  calls <- ctx$calls %||% entry$calls
  pkgs <- unique(c("survival", vapply(calls, function(call) split_call(call)$pkg, character(1)),
                   "arrow", "jsonlite", "digest"))
  pins <- c(R = paste(R.version$major, R.version$minor, sep = "."),
            vapply(pkgs, function(p) as.character(utils::packageVersion(p)), character(1)))
  ds <- ctx$dataset
  cols <- unique(unlist(ctx$roles))

  factor_lines <- vapply(names(ctx$levels), function(col) {
    sprintf("data[[%s]] <- factor(data[[%s]], levels = %s)", script_lit(col), script_lit(col), script_lit(ctx$levels[[col]]))
  }, character(1))
  droplevel_lines <- unlist(lapply(c("group", "exposure", "strata"), function(r) {
    vapply(Filter(function(col) !is.null(ctx$levels[[col]]), ctx$roles[[r]] %||% character()), function(col) {
      sprintf("data[[%s]] <- droplevels(data[[%s]])", script_lit(col), script_lit(col))
    }, character(1))
  }))
  na_lines <- script_na_lines(ctx$na_action, cols, ctx$available_case_cols, ctx$mi_cols)
  mi <- ctx$mi
  aux <- mi$auxiliary %||% character()
  pr <- ctx$paired
  select_lines <- if (!is.null(pr)) {
    sprintf("data <- data[as.character(data[[%s]]) %%in%% %s, , drop = FALSE]  # the two paired visits",
            script_lit(pr$visit), script_lit(pr$levels))
  }
  pair_lines <- if (!is.null(pr)) {
    c(script_helpers("pair_rows"),
      "# One row per subject: the outcome at each paired visit, in columns named by the visit levels.",
      if (is.null(pr$group)) {
        sprintf("data <- pair_rows(data, %s, %s, %s, %s)$data", script_lit(pr$subject), script_lit(pr$visit),
                script_lit(pr$outcome), script_lit(pr$levels))
      } else {
        c("# The group column is carried; a subject's group must be the same at both visits.",
          sprintf("data <- pair_rows(data, %s, %s, %s, %s, group = %s)$data", script_lit(pr$subject), script_lit(pr$visit),
                  script_lit(pr$outcome), script_lit(pr$levels), script_lit(pr$group)))
      })
  }
  check_lines <- vapply(ctx$checks, function(ch) {
    detail <- if (!is.null(ch$detail) && nzchar(ch$detail)) paste0(" (", ch$detail, ")") else ""
    sprintf("#   %s: %s%s", ch$check, ch$status, detail)
  }, character(1))

  lines <- c(
    "# StatRails exported run: recomputes one result from the prepared data.",
    sprintf("# run:       %s", ctx$run_id %||% "(not recorded)"),
    sprintf("# tool:      %s (card %s)", ctx$card$id, ctx$card$version),
    sprintf("# dataset:   %s (%s)", ds$id %||% "", ds$hash),
    if (!is.null(ds$status)) sprintf("# status:    %s registration%s", ds$status,
                                     if (identical(ds$status, "draft")) " (not confirmed by a person)" else ""),
    sprintf("# pixi.lock: %s", ctx$lockfile_sha256 %||% "(R was not run from a pixi environment)"),
    "# Data:      data.parquet and contract.json in this directory. Make them with",
    "#            prep.py (python prep.py [SOURCE]), or, without Python, copy them",
    sprintf("#            from the worker: statrails data export %s <this directory>", ds$id %||% "<dataset>"),
    "# Run with:  pixi run Rscript script.R   (from this directory)",
    "# Needs only the R packages loaded below, at the versions pinned in the version",
    "# guard. It does not use StatRails.",
    "",
    '# Factor levels are written out below; C collation is only a backup.',
    'invisible(Sys.setlocale("LC_COLLATE", "C"))',
    "",
    sprintf("suppressPackageStartupMessages(library(%s))", pkgs),
    script_section("version guard: stop if R or a package differs from the run"),
    sprintf("pins <- %s", script_lit(pins)),
    "local({",
    '  got <- c(R = paste(R.version$major, R.version$minor, sep = "."),',
    '           vapply(names(pins)[-1], function(p) as.character(utils::packageVersion(p)), character(1)))',
    "  bad <- names(pins)[got[names(pins)] != pins]",
    "  if (length(bad)) {",
    '    stop("Version mismatch with the run: ",',
    '         paste(sprintf("%s %s (the run used %s)", bad, got[bad], pins[bad]), collapse = "; "), call. = FALSE)',
    "  }",
    "})",
    script_section("prepared data, read under the data contract"),
    script_helpers(c("column_type", "read_contract", "hash_s", "hash_tokens", "canonical_text_v2", "dataset_hash_v2")),
    'data <- read_contract("data.parquet", "contract.json")',
    script_section("hash check: the data must be the data the run used"),
    sprintf("if (!identical(dataset_hash_v2(data), %s)) {", script_lit(ds$hash)),
    sprintf('  stop("Data hash mismatch: got ", dataset_hash_v2(data), ", the run used %s. ",', ds$hash),
    '       "data.parquet differs from the data the run used.", call. = FALSE)',
    "}",
    script_section("bound columns"),
    script_helpers("coerce_columns"),
    sprintf("roles <- %s", script_lit(ctx$roles)),
    "data <- coerce_columns(data, roles)$data",
    sprintf("data <- data[%s]", script_lit(c(cols, aux))),
    if (length(aux)) sprintf("# %s: auxiliary column(s), used only as predictors in the imputation model.", paste(aux, collapse = ", ")),
    if (length(factor_lines)) "# Factor levels in the order the run used (the first is the reference unless releveled below).",
    unname(factor_lines),
    select_lines,
    script_section("missing values"),
    na_lines,
    unname(droplevel_lines),
    if (!is.null(pr)) script_section("pairing"),
    pair_lines,
    # complete_visit_grid (TK5): the tool's lines add the absent subject x
    # visit rows, so the rows here are n_used minus those.
    if (length(ctx$n_rows_added) && ctx$n_rows_added > 0) {
      sprintf("stopifnot(nrow(data) == %dL)  # n_used in the run (%d) minus the %d subject x visit row(s) added below (%d dropped)",
              as.integer(ctx$n_used - ctx$n_rows_added), as.integer(ctx$n_used), as.integer(ctx$n_rows_added),
              as.integer(ctx$n_dropped %||% 0L))
    } else {
      sprintf("stopifnot(nrow(data) == %dL)  # n_used in the run (%d dropped)", as.integer(ctx$n_used), as.integer(ctx$n_dropped %||% 0L))
    },
    script_section("preconditions (checked by the run)"),
    if (length(check_lines)) unname(check_lines) else "#   (none)",
    script_section("analysis"),
    if (length(tool$helpers)) script_helpers(tool$helpers),
    if (is.null(mi)) tool$code else script_mi_lines(mi, cols, tool$code, ctx$args),
    "",
    "print(result)",
    script_section("environment"),
    "print(sessionInfo())",
    "print(.libPaths())"
  )
  paste(c(lines, ""), collapse = "\n")
}
