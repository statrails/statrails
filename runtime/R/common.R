# StatRails R runtime: shared request handling.
#
# run_request(req, data) applies the card's argument rules, role types,
# na_policy, pairing (paired cards) and preconditions, calls the tool's registered function with its declared
# package functions traced, checks the row count and builds the response list. run_request_json() wraps it with JSON in/out; both the CLI
# entrypoint (run_tool.R) and the golden harness call run_request_json().

suppressPackageStartupMessages({
  library(survival)
  library(jsonlite)
  library(yaml)
})

COLUMN_ROLES <- c("time", "event", "event_type", "subject_id", "visit")
# Analysis roles that take one or more columns. `variable` (TK4) is the
# columns a descriptive tool summarizes; it has no default type.
MULTI_ROLES <- c("covariate", "strata", "variable")
# available_case (TK4): missing values in a role whose na_policy lists it are
# kept and passed to the tool; every other bound role is handled as under
# complete_case (see apply_na_policy). multiple_imputation (TK5): missing
# values in roles whose na_policy lists it are imputed (mice) and the owner
# tool's results pooled with Rubin's rules (see mi.R); other roles follow
# complete_case.
NA_ACTIONS <- c(
  "refuse", "complete_case",
  "available_case",
  "multiple_imputation"
)

`%||%` <- function(a, b) if (is.null(a)) b else a

# ---------------------------------------------------------------------------
# Role types
#
# Named column types an analysis role accepts, as predicates on a vector. They
# mirror src/statrails/roletypes.py, which applies the same rules to column
# metadata (tests/test_roletypes.py checks the two agree). `integer_valued` is
# a numeric vector whose non-missing values are whole numbers, whatever its
# storage; it is not R's integer class.

#
# The categorical types (TK3) need at least one non-missing value, all finite,
# when numeric, matching the server, which reads them from the metadata's
# min/max (absent for an all-missing column or one with an infinite value):
#   binary   a factor with exactly 2 levels, a logical, or numeric 0/1
#   count    whole numbers >= 0
#   ordinal  a factor with 3 or more levels (their declared order is the order)
ROLE_TYPES <- list(
  numeric = function(x) is.numeric(x),
  integer_valued = function(x) is.numeric(x) && all(is.na(x) | x == round(x)),
  factor = function(x) is.factor(x),
  binary = function(x) {
    (is.factor(x) && nlevels(x) == 2L) || is.logical(x) ||
      (is.numeric(x) && any(!is.na(x)) && all(x[!is.na(x)] %in% c(0, 1)))  # 0/1 values are finite
  },
  count = function(x) {
    v <- x[!is.na(x)]
    is.numeric(x) && length(v) > 0 && all(is.finite(v)) && all(v == round(v)) && all(v >= 0)
  },
  ordinal = function(x) is.factor(x) && nlevels(x) >= 3L
)
TYPE_PHRASES <- c(
  numeric = "a numeric column", integer_valued = "an integer-valued numeric column", factor = "a factor",
  binary = "a binary column (a 2-level factor, a logical, or numeric 0/1)",
  count = "a count column (whole numbers >= 0)",
  ordinal = "an ordinal factor (3 or more levels, in their declared order)"
)
ROLE_DEFAULT_TYPES <- list(
  group = "factor",
  strata = c("factor", "integer_valued"),
  exposure = c("factor", "numeric"),
  covariate = c("factor", "numeric"),
  person_time = "numeric"
)

# The types `role` accepts on this card: data_roles.types, else the default.
# NULL for column roles (they have dataset contracts instead).
role_types <- function(card, role) {
  if (role %in% COLUMN_ROLES) return(NULL)
  types <- unlist(card$data_roles$types[[role]]) %||% ROLE_DEFAULT_TYPES[[role]]
  if (is.null(types)) {
    stop_runtime("invalid_card", sprintf("Card %s: role '%s' has no default type and no data_roles.types entry.", card$id, role))
  }
  unknown <- setdiff(types, names(ROLE_TYPES))
  if (length(unknown)) {
    stop_runtime("invalid_card", sprintf("Card %s: unknown role type '%s' for role '%s'.", card$id, unknown[1], role))
  }
  types
}

# Every bound analysis-role column has a type its role accepts. Runs after
# coerce_columns(), so a character group column, already converted to a
# factor there, passes.
check_role_types <- function(card, roles, data) {
  for (r in names(roles)) {
    types <- role_types(card, r)
    if (is.null(types)) next
    for (col in roles[[r]]) {
      x <- data[[col]]
      if (!any(vapply(types, function(t) isTRUE(ROLE_TYPES[[t]](x)), logical(1)))) {
        stop_runtime("invalid_roles", sprintf("Role '%s' needs %s; column '%s' is %s.", r,
                                              paste(TYPE_PHRASES[types], collapse = " or "), col, class(x)[1]))
      }
    }
  }
  invisible(TRUE)
}

# ---------------------------------------------------------------------------
# Tool registry
#
# Each runtime/R/tools/<tool>.R ends with register_tool(): the tool id, the
# function that computes it, and `calls`, the package functions ("pkg::fn")
# that compute its reported estimate. run_request() traces those functions
# while the tool function runs and refuses the result if one was not called.

TOOL_REGISTRY <- new.env(parent = emptyenv())

#
# `calls` is either a character vector (every call is required on every run)
# or a named list pkg::fn -> condition, where the condition is NULL (always
# required) or a string holding an R expression over the tool's args and
# roles (see call_applies). A conditional call is required exactly when its
# condition is TRUE for the run, so a tool whose branches call different
# functions (e.g. by `method`, or only with `strata`) can declare all of them.
#
# `subtools` (TK4, composition): the registered tools this tool runs with
# run_subtool(), as a character vector of tool IDs or a named list
# id -> condition with the same semantics as `calls`. A composing tool may
# declare no calls of its own (`calls = NULL`) only when it declares subtools.
register_tool <- function(id, fn, calls = NULL, script = NULL, replace = FALSE, subtools = NULL) {
  stopifnot(is.character(id), length(id) == 1L, is.function(fn))
  parsed <- parse_conditional(calls, id, "calls")
  calls <- parsed$names
  when <- parsed$when
  subs <- parse_conditional(subtools, id, "subtools")
  if (!length(calls) && !length(subs$names)) {
    stop(sprintf("register_tool(%s): declare calls (or subtools, for a composing tool)", id))
  }
  bad <- calls[!grepl("^[A-Za-z][A-Za-z0-9.]*::[A-Za-z.][A-Za-z0-9._]*$", calls)]
  if (length(bad)) stop(sprintf("register_tool(%s): calls must be pkg::fn, got %s", id, paste(bad, collapse = ", ")))
  if (anyDuplicated(calls)) stop(sprintf("register_tool(%s): a call is declared twice", id))
  bad <- subs$names[!grepl("^[a-z0-9_]+[.][a-z0-9_]+$", subs$names)]
  if (length(bad)) stop(sprintf("register_tool(%s): subtools must be tool IDs, got %s", id, paste(bad, collapse = ", ")))
  if (anyDuplicated(subs$names)) stop(sprintf("register_tool(%s): a subtool is declared twice", id))
  if (id %in% subs$names) stop(sprintf("register_tool(%s): a tool cannot be its own subtool", id))
  if (!replace && exists(id, envir = TOOL_REGISTRY, inherits = FALSE)) {
    stop(sprintf("register_tool(%s): the tool is already registered", id))
  }
  assign(id, list(id = id, fn = fn, calls = unique(calls), when = when, script = script,
                  subtools = subs$names, subtool_when = subs$when), envir = TOOL_REGISTRY)
  invisible(NULL)
}

# `calls` / `subtools` as given to register_tool -> list(names, when), where
# `when` holds the conditions of the conditional entries only.
parse_conditional <- function(x, id, what) {
  if (is.null(x) || !length(x)) return(list(names = character(), when = list()))
  if (!is.list(x)) {
    if (!is.character(x)) stop(sprintf("register_tool(%s): %s must be a character vector or a named list", id, what))
    return(list(names = x, when = list()))
  }
  if (is.null(names(x)) || any(!nzchar(names(x)))) {
    stop(sprintf("register_tool(%s): a %s list must be named (name -> condition)", id, what))
  }
  when <- lapply(x, function(cond) {
    if (is.null(cond)) return(NULL)
    if (!is.character(cond) || length(cond) != 1L) {
      stop(sprintf("register_tool(%s): a %s condition must be NULL or one string of R code", id, what))
    }
    parse(text = cond)  # fails here, at registration, if the condition doesn't parse
    cond
  })
  list(names = names(x), when = Filter(Negate(is.null), when))
}

# Which declared calls are required for this run: TRUE for unconditional
# calls, else the value of the call's condition. The condition is evaluated in
# an environment with every role the card uses (the bound column's vector, or
# NULL when the role isn't bound) and every resolved argument; its parent is
# the global environment, so tool helper functions can be used.
call_applies <- function(entry, card, roles, data, args) {
  conditions_hold(entry$id, entry$calls, entry$when, card, roles, data, args)
}

# The same for declared subtools: which must have run (run_request checks).
subtool_applies <- function(entry, card, roles, data, args) {
  conditions_hold(entry$id, entry$subtools %||% character(), entry$subtool_when %||% list(), card, roles, data, args)
}

conditions_hold <- function(id, names, when, card, roles, data, args) {
  if (!length(names)) return(logical())
  env <- new.env(parent = globalenv())
  card_roles <- unique(c(unlist(card$data_roles$required), unlist(card$data_roles$optional)))
  for (r in card_roles) assign(r, role_vector(roles, data, r), envir = env)
  for (a in names(args)) assign(a, args[[a]], envir = env)
  stats::setNames(vapply(names, function(name) {
    cond <- when[[name]]
    if (is.null(cond)) return(TRUE)
    val <- tryCatch(eval(parse(text = cond), envir = env), error = function(e) {
      stop_runtime("invalid_tool", sprintf("%s: the condition for %s failed: %s", id, name, conditionMessage(e)))
    })
    if (!is.logical(val) || length(val) != 1L || is.na(val)) {
      stop_runtime("invalid_tool", sprintf("%s: the condition for %s is not TRUE or FALSE.", id, name))
    }
    val
  }, logical(1)), names)
}

registered_tool <- function(id) {
  if (!exists(id, envir = TOOL_REGISTRY, inherits = FALSE)) {
    stop_runtime("not_implemented", sprintf("No R implementation is registered for %s.", id))
  }
  get(id, envir = TOOL_REGISTRY, inherits = FALSE)
}

split_call <- function(call) list(pkg = sub("::.*$", "", call), fn = sub("^.*::", "", call))

# Where to trace pkg::fn so that every call path is seen: the attached package
# environment (unqualified calls after library(), which also updates the
# namespace copy), or the namespace when the package is not attached
# (pkg::fn calls). Tracing only the namespace misses unqualified calls.
trace_where <- function(pkg) {
  env_name <- paste0("package:", pkg)
  if (env_name %in% search()) as.environment(env_name) else asNamespace(pkg)
}

# Run the tool function with its declared functions traced. The trace window
# is the tool function only (preconditions run before it), and every traced
# function is untraced on exit, also when the tool throws.
#
# RUN_SCOPE$traced holds the calls traced by every enclosing call_traced()
# (a composing tool and its subtools nest), so run_subtool() can refuse a
# subtool whose declared calls the parent already traces.
call_traced <- function(entry, data, roles, args) {
  seen <- new.env(parent = emptyenv())
  traced <- character()
  outer <- RUN_SCOPE$traced %||% character()
  RUN_SCOPE$traced <- c(outer, entry$calls)
  on.exit(RUN_SCOPE$traced <- outer, add = TRUE)
  on.exit(for (call in traced) {
    p <- split_call(call)
    suppressMessages(untrace(p$fn, where = trace_where(p$pkg)))
  }, add = TRUE)
  for (call in entry$calls) {
    p <- split_call(call)
    loadNamespace(p$pkg)
    assign(call, FALSE, envir = seen)
    suppressMessages(invisible(trace(p$fn, where = trace_where(p$pkg), print = FALSE,
                                     tracer = bquote(assign(.(call), TRUE, envir = .(seen))))))
    traced <- c(traced, call)
  }
  out <- entry$fn(data, roles, args)
  called <- vapply(entry$calls, function(call) get(call, envir = seen), logical(1))
  list(out = out, called = called)
}

# ---------------------------------------------------------------------------
# Composition (TK4; contract in docs/tool-cards.md > Composition)
#
# A composing tool runs other registered tools in-process with run_subtool().
# RUN_SCOPE is the state of the run in progress: the cards directory, the
# calls currently traced, the subtools the running tool(s) declared, and the
# records of the subtool calls made so far. run_request() opens and closes it.

RUN_SCOPE <- new.env(parent = emptyenv())

open_run_scope <- function(cards_dir, na_action = "refuse") {
  RUN_SCOPE$active <- TRUE
  RUN_SCOPE$cards_dir <- cards_dir
  RUN_SCOPE$na_action <- na_action
  RUN_SCOPE$traced <- character()
  RUN_SCOPE$declared <- character()
  RUN_SCOPE$records <- list()
}

close_run_scope <- function() {
  for (k in ls(RUN_SCOPE)) rm(list = k, envir = RUN_SCOPE)
}

# The running request's na_action, for a composing tool to pass to its
# summarizing subtools (see docs/tool-cards.md, Composition).
run_na_action <- function() {
  RUN_SCOPE$na_action %||% "refuse"
}

# Runs registered tool `id` on `data` (a data.frame holding the bound columns)
# as run_request would, without rendering a script or provenance: its card
# (cached), validate_roles + check_role_types, its own na_policy with the
# na_action the composing tool chose, droplevels, its own preconditions, its
# declared calls traced and verified, and the n_model check.
#
# Returns list(outputs = data.frame, record = list(tool_id, card_version,
# calls, checks, n_used, n_dropped, n_calls, warnings)). A refusal or error
# inside becomes the parent's response, with `subtool: <id>`.
run_subtool <- function(id, data, roles, args = list(), na_action = "refuse") {
  if (!isTRUE(RUN_SCOPE$active)) stop("run_subtool() can only be used inside a tool run (run_request).", call. = FALSE)
  tryCatch({
    if (!(id %in% RUN_SCOPE$declared)) {
      stop_runtime("invalid_tool", sprintf("%s is not a declared subtool of the running tool (declared: %s).",
                                           id, paste(RUN_SCOPE$declared, collapse = ", ")))
    }
    card <- load_card(id, RUN_SCOPE$cards_dir)
    roles <- normalize_roles(roles)
    data <- as.data.frame(data)
    validate_roles(card, roles, data)
    args <- resolve_args(card, args)
    co <- coerce_columns(data, roles)
    check_role_types(card, roles, co$data)
    data <- co$data[unique(unlist(roles))]
    if (identical(na_action, "multiple_imputation")) {
      stop_runtime("invalid_tool", sprintf("run_subtool(%s): na_action 'multiple_imputation' is for run_tool calls only; a composing tool passes complete data.", id))
    }
    na <- apply_na_policy(card, roles, data, na_action)
    data <- na$data
    for (r in c("group", "exposure", "strata")) {
      col <- roles[[r]]
      if (!is.null(col) && is.factor(data[[col]])) data[[col]] <- droplevels(data[[col]])
    }
    pre <- run_preconditions(card, roles, data, args)
    entry <- registered_tool(id)
    overlap <- intersect(entry$calls, RUN_SCOPE$traced)
    if (length(overlap)) {
      stop_runtime("invalid_tool", sprintf(
        "Subtool %s declares %s, which the running tool already traces; their declared calls must be disjoint.",
        id, paste(overlap, collapse = ", ")))
    }
    required <- call_applies(entry, card, roles, data, args)
    outer_declared <- RUN_SCOPE$declared
    n_records <- length(RUN_SCOPE$records)
    RUN_SCOPE$declared <- entry$subtools %||% character()
    traced <- tryCatch(call_traced(entry, data, roles, args), finally = RUN_SCOPE$declared <- outer_declared)
    if (!all(traced$called[required])) {
      stop_runtime("implementation_mismatch", sprintf(
        "%s declares %s, but the tool function did not call %s. The result was not returned.",
        id, paste(entry$calls[required], collapse = ", "),
        paste(entry$calls[required & !traced$called], collapse = ", ")))
    }
    check_subtools_ran(entry, card, roles, data, args, RUN_SCOPE$records[seq_len(length(RUN_SCOPE$records) - n_records) + n_records])
    out <- traced$out
    if (!identical(as.integer(out$n_model), as.integer(nrow(data)))) {
      stop_runtime("row_count_mismatch", sprintf(
        "Subtool %s used %s rows but %d were passed after missing-value handling.",
        id, paste(out$n_model, collapse = "/"), nrow(data)))
    }
    record <- list(tool_id = id, card_version = card$version, roles = roles, calls = as.list(entry$calls[required]),
                   checks = pre$checks, n_used = nrow(data), n_dropped = as.integer(na$n_dropped), n_calls = 1L,
                   warnings = c(coercion_warnings(co$coerced, data, args), pre$warnings))
    RUN_SCOPE$records <- c(RUN_SCOPE$records, list(record))
    list(outputs = out$outputs, record = record)
  }, error = function(e) {
    # One handler: tryCatch nests its handlers, so a condition re-raised by a
    # statrails_stop handler would be caught again by a sibling error handler.
    if (!inherits(e, "statrails_stop")) stop_runtime("r_error", conditionMessage(e), extra = list(subtool = id))
    if (is.null(e$extra$subtool)) e$extra$subtool <- id
    stop(e)
  })
}

# Every declared subtool whose condition holds must have run (records: the
# subtool calls made while this tool ran).
check_subtools_ran <- function(entry, card, roles, data, args, records) {
  required <- subtool_applies(entry, card, roles, data, args)
  if (!length(required)) return(invisible(TRUE))
  ran <- vapply(records, function(r) r$tool_id, character(1))
  missed <- entry$subtools[required & !(entry$subtools %in% ran)]
  if (length(missed)) {
    stop_runtime("implementation_mismatch", sprintf(
      "%s declares subtool(s) %s for this run, but did not run %s. The result was not returned.",
      entry$id, paste(entry$subtools[required], collapse = ", "), paste(missed, collapse = ", ")))
  }
  invisible(TRUE)
}

# Subtool records -> implementation.subtools: one entry per tool ID in order of
# first use, with the union of its applied calls and n_calls summed.
collapse_subtool_records <- function(records) {
  ids <- unique(vapply(records, function(r) r$tool_id, character(1)))
  lapply(ids, function(id) {
    rs <- Filter(function(r) identical(r$tool_id, id), records)
    list(tool_id = id, card_version = rs[[1]]$card_version,
         calls = as.list(unique(unlist(lapply(rs, function(r) unlist(r$calls))))),
         n_calls = sum(vapply(rs, function(r) as.integer(r$n_calls), integer(1))))
  })
}

# What `run_tool.R --describe` prints: the runtime, and for each registered
# tool its declared calls, the versions of the declaring packages and their
# citation() text.
describe_runtime <- function() {
  ids <- sort(ls(TOOL_REGISTRY))
  tools <- lapply(stats::setNames(ids, ids), function(id) {
    entry <- get(id, envir = TOOL_REGISTRY)
    calls <- entry$calls
    pkgs <- unique(vapply(calls, function(call) split_call(call)$pkg, character(1)))
    pkgs <- stats::setNames(pkgs, pkgs)
    # A package missing from this library (possible on an unmanaged runtime)
    # is reported with a null version and citation instead of failing the
    # whole description; the tool then fails when run.
    installed <- vapply(pkgs, function(p) nzchar(system.file(package = p)), logical(1))
    out <- list(
      calls = I(calls),
      packages = lapply(pkgs, function(p) if (installed[[p]]) as.character(utils::packageVersion(p))),
      citations = lapply(pkgs, function(p) {
        if (installed[[p]]) paste(format(utils::citation(p), style = "text"), collapse = "\n\n")
      })
    )
    if (!all(installed)) out$missing_packages <- I(unname(pkgs[!installed]))
    # Conditional calls only (call -> R condition); unconditional calls are always required.
    if (length(entry$when)) out$conditions <- entry$when
    # Composing tools: the subtools they run, and the conditional ones' conditions.
    if (length(entry$subtools)) {
      out$subtools <- I(entry$subtools)
      if (length(entry$subtool_when)) out$subtool_conditions <- entry$subtool_when
    }
    out
  })
  list(
    runtime = "r",
    r_version = paste(R.version$major, R.version$minor, sep = "."),
    lib_paths = I(.libPaths()),
    collate = Sys.getlocale("LC_COLLATE"),
    utf8 = isTRUE(l10n_info()[["UTF-8"]]),
    tools = tools
  )
}

loaded_namespace_versions <- function() {
  ns <- sort(loadedNamespaces())
  # Canonical R version form (3.8.6, as packageVersion() gives it), not the
  # DESCRIPTION spelling (3.8-6).
  lapply(stats::setNames(ns, ns), function(p) {
    v <- getNamespaceVersion(p)
    tryCatch(as.character(numeric_version(v)), error = function(e) as.character(v))
  })
}

# ---------------------------------------------------------------------------
# Cards

default_cards_dir <- function() {
  env <- Sys.getenv("STATRAILS_CARDS", "")
  if (nzchar(env)) return(env)
  normalizePath(file.path(STATRAILS_RUNTIME_DIR, "..", "..", "toolkits"), mustWork = FALSE)
}

# Cards are cached per process, keyed on (normalized cards_dir, tool_id), so a
# composing tool that runs a subtool many times reads its card once. A cached
# card is re-read when its file's modification time or size changes.
CARD_CACHE <- new.env(parent = emptyenv())

load_card <- function(tool_id, cards_dir = NULL) {
  cards_dir <- cards_dir %||% default_cards_dir()
  parts <- strsplit(tool_id, ".", fixed = TRUE)[[1]]
  if (length(parts) != 2 || !all(grepl("^[a-z0-9_]+$", parts))) {
    stop_runtime("unknown_tool", sprintf("Tool id '%s' is not of the form <toolkit>.<tool>.", tool_id))
  }
  path <- file.path(cards_dir, parts[1], paste0(parts[2], ".yaml"))
  if (!file.exists(path)) {
    stop_runtime("unknown_tool", sprintf("No card for tool '%s' in %s.", tool_id, cards_dir))
  }
  key <- paste(normalizePath(cards_dir, winslash = "/", mustWork = FALSE), tool_id, sep = "\n")
  info <- file.info(path)[c("mtime", "size")]
  hit <- CARD_CACHE[[key]]
  if (!is.null(hit) && identical(hit$info, info)) return(hit$card)
  card <- yaml::read_yaml(path)
  if (!identical(card$id, tool_id)) {
    stop_runtime("unknown_tool", sprintf("Card %s has id '%s', expected '%s'.", path, card$id, tool_id))
  }
  check_mi_block(card)
  assign(key, list(card = card, info = info), envir = CARD_CACHE)
  card
}

# A condition carrying a status and reason, turned into a response by run_request().
stop_runtime <- function(reason, message, status = "error", extra = list()) {
  cond <- structure(
    class = c("statrails_stop", "error", "condition"),
    list(message = message, call = NULL, status = status, reason = reason, extra = extra)
  )
  stop(cond)
}

# ---------------------------------------------------------------------------
# Roles and arguments

normalize_roles <- function(roles) {
  out <- list()
  for (r in names(roles)) {
    v <- unlist(roles[[r]], use.names = FALSE)
    if (length(v) == 0) next
    out[[r]] <- as.character(v)
  }
  out
}

validate_roles <- function(card, roles, data) {
  required <- unlist(card$data_roles$required)
  optional <- unlist(card$data_roles$optional)
  missing <- setdiff(required, names(roles))
  if (length(missing)) {
    stop_runtime("invalid_roles", sprintf("Required role(s) not bound: %s.", paste(missing, collapse = ", ")))
  }
  unknown <- setdiff(names(roles), c(required, optional))
  if (length(unknown)) {
    stop_runtime("invalid_roles", sprintf("Role(s) not used by %s: %s.", card$id, paste(unknown, collapse = ", ")))
  }
  for (r in names(roles)) {
    if (length(roles[[r]]) > 1 && !(r %in% MULTI_ROLES)) {
      stop_runtime("invalid_roles", sprintf("Role '%s' takes exactly one column.", r))
    }
    absent <- setdiff(roles[[r]], names(data))
    if (length(absent)) {
      stop_runtime("invalid_roles", sprintf("Column(s) bound to '%s' not in the data: %s.", r, paste(absent, collapse = ", ")))
    }
  }
  # One column, one role.
  bound <- unlist(lapply(names(roles), function(r) stats::setNames(unique(roles[[r]]), rep(r, length(unique(roles[[r]]))))))
  dup <- unique(bound[duplicated(bound)])
  if (length(dup)) {
    stop_runtime("invalid_roles", sprintf("Column '%s' is bound to more than one role (%s); bind each column to one role.",
                                          dup[1], paste(names(bound)[bound == dup[1]], collapse = ", ")))
  }
  invisible(TRUE)
}

resolve_args <- function(card, args) {
  args <- args %||% list()
  specs <- card$arguments %||% list()
  names_ok <- vapply(specs, function(s) s$name, "")
  unknown <- setdiff(names(args), names_ok)
  if (length(unknown)) {
    stop_runtime("invalid_arguments", sprintf("Unknown argument(s) for %s: %s.", card$id, paste(unknown, collapse = ", ")))
  }
  out <- list()
  for (s in specs) {
    v <- args[[s$name]]
    if (is.null(v)) {
      if (isTRUE(s$required)) {
        stop_runtime("invalid_arguments", sprintf("Argument '%s' is required: %s", s$name, trimws(s$doc %||% "")))
      }
      v <- s$default
    }
    if (!is.null(v)) {
      v <- unlist(v, use.names = FALSE)
      if (grepl("^numeric", s$type)) {
        if (!is.numeric(v) || anyNA(v)) {
          stop_runtime("invalid_arguments", sprintf("Argument '%s' must be numeric.", s$name))
        }
        if (s$type == "numeric" && length(v) != 1) {
          stop_runtime("invalid_arguments", sprintf("Argument '%s' must be a single number.", s$name))
        }
      }
      allowed <- s$allowed
      if (is.character(allowed) && length(allowed) == 1 && allowed == "(0, 1)") {
        if (!(v > 0 && v < 1)) {
          stop_runtime("invalid_arguments", sprintf("Argument '%s' must be in (0, 1).", s$name))
        }
      } else if (!is.null(allowed) && !all(v %in% unlist(allowed))) {
        stop_runtime("invalid_arguments", sprintf(
          "Argument '%s' must be one of: %s.", s$name, paste(unlist(allowed), collapse = ", ")
        ))
      }
    }
    out[s$name] <- list(v)
  }
  out
}

# ---------------------------------------------------------------------------
# Data preparation

# Character/logical group-like columns become factors; logical event and outcome
# columns become 0/1.
# Returns list(data, coerced): `coerced` lists each group-like column that was
# converted (role, column, original type), so the response can warn about the
# reference level (first in C byte order). The event coercion is lossless and not reported.
coerce_columns <- function(data, roles) {
  coerced <- list()
  for (r in intersect(c("group", "exposure", "strata", "covariate"), names(roles))) {
    for (col in roles[[r]]) {
      if (is.character(data[[col]]) || is.logical(data[[col]])) {
        coerced <- c(coerced, list(list(role = r, column = col, from = class(data[[col]])[1])))
        data[[col]] <- factor(data[[col]])
      }
    }
  }
  # Logical event and outcome columns become 0/1 (lossless; TRUE = 1).
  for (r in intersect(c("event", "outcome"), names(roles))) {
    if (is.logical(data[[roles[[r]]]])) data[[roles[[r]]]] <- as.integer(data[[roles[[r]]]])
  }
  list(data = data, coerced = coerced)
}

# One warning per coerced column, naming its levels and the reference level.
# Strata have no reference level. For exposure/group, a `reference` argument
# overrides the default first level (relevel_reference, rmst_difference).
coercion_warnings <- function(coerced, data, args) {
  vapply(coerced, function(cc) {
    lv <- levels(data[[cc$column]])
    msg <- sprintf("%s '%s' was %s, not a factor, and was converted to one with levels in C (byte) order (%s)",
                   cc$role, cc$column, cc$from, paste(lv, collapse = ", "))
    if (cc$role %in% c("exposure", "group") && !is.null(args$reference)) {
      msg <- sprintf("%s; the reference level '%s' comes from the reference argument", msg, args$reference)
    } else if (cc$role != "strata" && length(lv)) {
      msg <- sprintf("%s; '%s' is the reference level", msg, lv[1])
    }
    paste0(msg, ". To set the level order, add a `levels:` step for this column in the worker's datasets file.")
  }, character(1))
}

# The single grouping column used for per-group counts, if any.
grouping_column <- function(roles, data) {
  for (r in c("group", "exposure")) {
    col <- roles[[r]]
    if (!is.null(col) && is.factor(data[[col]])) return(col)
  }
  NULL
}

# For a card with data_roles.complete_visit_grid (TK5): subject x visit must
# be unique, and the group and covariates constant within subject (they are
# copied to the added rows); then expand_visit_grid (tools/rbmi_helpers.R).
check_and_expand_grid <- function(roles, data) {
  s <- roles$subject_id
  v <- roles$visit
  if (!is.factor(data[[v]])) {
    stop_runtime("invalid_roles", sprintf("visit column '%s' must be a factor whose level order is the time order.", v))
  }
  key <- paste(as.character(data[[s]]), as.character(data[[v]]), sep = "\r")
  if (anyDuplicated(key)) {
    stop_runtime("invalid_roles", sprintf("%s x %s is not unique: %d duplicated row(s); one row per subject and visit is needed.",
                                          s, v, sum(duplicated(key))), status = "refused")
  }
  for (col in unique(unlist(roles[c("group", "covariate")]))) {
    k <- tapply(as.character(data[[col]]), as.character(data[[s]]), function(x) length(unique(x)))
    if (any(k > 1)) {
      stop_runtime("invalid_roles", sprintf(
        "%s varies within subject for %d subject(s); group and covariates must be baseline values, constant within subject.",
        col, sum(k > 1)), status = "refused")
    }
  }
  data[[v]] <- droplevels(data[[v]])
  expand_visit_grid(data, roles$outcome, s, v)
}

# The roles whose na_policy lists `action`.
na_policy_roles <- function(card, action) {
  policy <- card$na_policy %||% list()
  names(policy)[vapply(names(policy), function(r) action %in% unlist(policy[[r]]), logical(1))]
}

# Returns list(data, n_dropped) or stops with needs_decision / refused.
#
# available_case: missing values in a role whose na_policy lists available_case
# are kept and passed to the tool (which reports per-variable n / n_missing);
# missing values in any other bound role are handled as under complete_case
# (rows dropped and counted in n_dropped; refused if that role's policy
# doesn't allow complete_case). It is invalid for a card that lists it for no role.
apply_na_policy <- function(card, roles, data, na_action) {
  if (!(na_action %in% NA_ACTIONS)) {
    stop_runtime("invalid_arguments", sprintf("na_action must be one of: %s.", paste(NA_ACTIONS, collapse = ", ")))
  }
  ac_roles <- na_policy_roles(card, "available_case")
  if (na_action == "available_case" && !length(ac_roles)) {
    stop_runtime("invalid_arguments", sprintf(
      "na_action 'available_case' is not available for %s: its na_policy lists it for no role.", card$id))
  }
  mi_roles <- na_policy_roles(card, "multiple_imputation")
  cols <- unique(unlist(roles))
  n_missing <- vapply(cols, function(col) sum(is.na(data[[col]])), integer(1))
  n_missing <- n_missing[n_missing > 0]
  if (!length(n_missing)) {
    if (na_action == "multiple_imputation" && !length(mi_roles)) {
      stop_runtime("invalid_arguments", sprintf(
        "na_action 'multiple_imputation' is not available for %s: its na_policy lists it for no role.", card$id))
    }
    return(list(data = data, n_dropped = 0L))
  }

  affected <- names(roles)[vapply(names(roles), function(r) any(roles[[r]] %in% names(n_missing)), logical(1))]
  policy <- card$na_policy %||% list()
  cc_ok <- vapply(affected, function(r) "complete_case" %in% unlist(policy[[r]]), logical(1))
  if (na_action == "multiple_imputation" && !length(mi_roles)) {
    ac_ok <- affected %in% ac_roles
    allowed <- c("refuse", if (all(cc_ok)) "complete_case",
                 if (length(ac_roles) && all(ac_ok | cc_ok) && any(ac_ok)) "available_case")
    stop_runtime("missing_values", sprintf(
      "Missing values in %s, and na_action 'multiple_imputation' is not available for %s (its na_policy lists it for no role). Allowed: %s.",
      paste(sprintf("%s (%d)", names(n_missing), n_missing), collapse = ", "), card$id, paste(allowed, collapse = ", ")),
      status = "refused", extra = list(n_missing = as.list(n_missing), affected_roles = as.list(affected),
                                       allowed_na_actions = as.list(allowed)))
  }
  gcol <- grouping_column(roles, data)
  by_group <- NULL
  if (!is.null(gcol)) {
    g <- as.character(data[[gcol]])
    g[is.na(g)] <- "NA"
    by_group <- lapply(names(n_missing), function(col) {
      as.list(tapply(is.na(data[[col]]), factor(g, unique(c(levels(data[[gcol]]), g))), sum))
    })
    names(by_group) <- names(n_missing)
  }
  extra <- list(
    n_missing = as.list(n_missing),
    n_missing_by_group = by_group,
    group_column = gcol,
    affected_roles = as.list(affected)
  )
  # A card that lists available_case for some role: the rules below with that
  # option added. Cards without it keep the original path unchanged.
  if (length(ac_roles)) {
    return(apply_na_available(roles, data, na_action, n_missing, affected, cc_ok, affected %in% ac_roles, extra))
  }
  if (length(mi_roles)) {
    return(apply_na_mi(roles, data, na_action, n_missing, affected, cc_ok, affected %in% mi_roles, extra))
  }

  if (!all(cc_ok)) {
    stop_runtime(
      "missing_values",
      sprintf(
        "Missing values in role(s) %s, whose na_policy allows only 'refuse'. Fix them upstream in the dataset derivation.",
        paste(affected[!cc_ok], collapse = ", ")
      ),
      status = "refused",
      extra = c(extra, list(allowed_na_actions = list("refuse")))
    )
  }
  if (na_action == "refuse") {
    stop_runtime(
      "missing_values",
      sprintf(
        "Missing values in %s. Re-call with na_action = 'complete_case' to drop %d row(s), or fix the data.",
        paste(sprintf("%s (%d)", names(n_missing), n_missing), collapse = ", "),
        sum(!stats::complete.cases(data[cols]))
      ),
      status = "needs_decision",
      extra = c(extra, list(allowed_na_actions = list("refuse", "complete_case")))
    )
  }
  keep <- stats::complete.cases(data[cols])
  list(data = data[keep, , drop = FALSE], n_dropped = sum(!keep))
}

# apply_na_policy for a card whose na_policy lists available_case for some
# role. `cc_ok` / `ac_ok`: per affected role (one with missing values), whether
# its policy allows complete_case / available_case.
apply_na_available <- function(roles, data, na_action, n_missing, affected, cc_ok, ac_ok, extra) {
  cols <- unique(unlist(roles))
  if (!all(cc_ok | ac_ok)) {
    stop_runtime(
      "missing_values",
      sprintf("Missing values in role(s) %s, whose na_policy allows only 'refuse'. Fix them upstream in the dataset derivation.",
              paste(affected[!(cc_ok | ac_ok)], collapse = ", ")),
      status = "refused",
      extra = c(extra, list(allowed_na_actions = list("refuse")))
    )
  }
  # Rows available_case drops: those with a missing value in a role that must be complete.
  drop_cols <- unique(unlist(roles[affected[!ac_ok]]))
  ac_drop <- if (length(drop_cols)) sum(!stats::complete.cases(data[drop_cols])) else 0L
  allowed <- c("refuse", if (all(cc_ok)) "complete_case", if (all(ac_ok | cc_ok) && any(ac_ok)) "available_case")
  if (na_action == "refuse") {
    options <- c(
      if (all(cc_ok)) sprintf("na_action = 'complete_case' to drop %d row(s)", sum(!stats::complete.cases(data[cols]))),
      if ("available_case" %in% allowed) {
        sprintf("na_action = 'available_case' to keep the available values of %s (each summary reports its own n and n_missing; %d row(s) with missing values in other roles dropped)",
                paste(affected[ac_ok], collapse = ", "), ac_drop)
      }
    )
    stop_runtime(
      "missing_values",
      sprintf("Missing values in %s. Re-call with %s, or fix the data.",
              paste(sprintf("%s (%d)", names(n_missing), n_missing), collapse = ", "), paste(options, collapse = ", or ")),
      status = "needs_decision",
      extra = c(extra, list(allowed_na_actions = as.list(allowed)))
    )
  }
  if (na_action == "complete_case") {
    if (!all(cc_ok)) {
      stop_runtime(
        "missing_values",
        sprintf("Missing values in role(s) %s, whose na_policy does not allow 'complete_case'; use 'available_case' or fix the data.",
                paste(affected[!cc_ok], collapse = ", ")),
        status = "refused", extra = c(extra, list(allowed_na_actions = as.list(allowed)))
      )
    }
    keep <- stats::complete.cases(data[cols])
    return(list(data = data[keep, , drop = FALSE], n_dropped = sum(!keep)))
  }
  # available_case
  if (!length(drop_cols)) return(list(data = data, n_dropped = 0L))
  keep <- stats::complete.cases(data[drop_cols])
  list(data = data[keep, , drop = FALSE], n_dropped = sum(!keep))
}

# apply_na_policy for a card whose na_policy lists multiple_imputation for
# some role (TK5). `mi_ok`: per affected role, whether its policy lists it.
# Under multiple_imputation, missing values in those roles are kept (run_mi
# imputes them); rows with missing values in any other role are dropped as
# under complete_case. Returns list(data, n_dropped, impute): `impute` is
# TRUE when values are left to impute.
apply_na_mi <- function(roles, data, na_action, n_missing, affected, cc_ok, mi_ok, extra) {
  cols <- unique(unlist(roles))
  if (!all(cc_ok | mi_ok)) {
    stop_runtime(
      "missing_values",
      sprintf("Missing values in role(s) %s, whose na_policy allows only 'refuse'. Fix them upstream in the dataset derivation.",
              paste(affected[!(cc_ok | mi_ok)], collapse = ", ")),
      status = "refused",
      extra = c(extra, list(allowed_na_actions = list("refuse")))
    )
  }
  drop_cols <- unique(unlist(roles[affected[!mi_ok]]))
  mi_drop <- if (length(drop_cols)) sum(!stats::complete.cases(data[drop_cols])) else 0L
  allowed <- c("refuse", if (all(cc_ok)) "complete_case", if (any(mi_ok)) "multiple_imputation")
  if (na_action == "refuse") {
    options <- c(
      if (all(cc_ok)) sprintf("na_action = 'complete_case' to drop %d row(s)", sum(!stats::complete.cases(data[cols]))),
      if (any(mi_ok)) {
        sprintf("na_action = 'multiple_imputation' to impute the missing values of %s under missing at random (mice, %d imputations by default, results pooled with Rubin's rules; %d row(s) with missing values in other roles dropped)",
                paste(affected[mi_ok], collapse = ", "), MI_DEFAULTS$m, mi_drop)
      }
    )
    stop_runtime(
      "missing_values",
      sprintf("Missing values in %s. Re-call with %s, or fix the data.",
              paste(sprintf("%s (%d)", names(n_missing), n_missing), collapse = ", "), paste(options, collapse = ", or ")),
      status = "needs_decision",
      extra = c(extra, list(allowed_na_actions = as.list(allowed)))
    )
  }
  if (na_action == "complete_case") {
    if (!all(cc_ok)) {
      stop_runtime(
        "missing_values",
        sprintf("Missing values in role(s) %s, whose na_policy does not allow 'complete_case'; use 'multiple_imputation' or fix the data.",
                paste(affected[!cc_ok], collapse = ", ")),
        status = "refused", extra = c(extra, list(allowed_na_actions = as.list(allowed)))
      )
    }
    keep <- stats::complete.cases(data[cols])
    return(list(data = data[keep, , drop = FALSE], n_dropped = sum(!keep), impute = FALSE))
  }
  if (na_action == "available_case") {
    stop_runtime("invalid_arguments", "na_action 'available_case' is not available for this tool: its na_policy lists it for no role.")
  }
  # multiple_imputation
  keep <- if (length(drop_cols)) stats::complete.cases(data[drop_cols]) else rep(TRUE, nrow(data))
  data <- data[keep, , drop = FALSE]
  mi_cols <- setdiff(cols, drop_cols)
  list(data = data, n_dropped = sum(!keep), impute = anyNA(data[mi_cols]))
}

# ---------------------------------------------------------------------------
# Pairing (cards with data_roles.paired: true)
#
# Paired data is registered long: one row per (subject, visit). For a paired
# card, run_request keeps the rows at the two visits in `levels`, applies the
# na_policy, then pair_rows() turns them into one row per subject: the
# subject_id column, then the outcome at levels[1] and at levels[2], in
# columns named by those levels. Tools compute levels[2] - levels[1] (later
# minus earlier). Subjects without a row at both levels are dropped and
# reported; run_request decides whether that needs the user's decision.

# The two visit levels to pair: `levels` if given (two different levels of the
# visit factor, in its level order), else both levels when there are exactly two.
resolve_pair_levels <- function(roles, data, levels) {
  vcol <- roles$visit
  v <- data[[vcol]]
  if (!is.factor(v)) {
    stop_runtime("invalid_roles", sprintf("visit column '%s' must be a factor whose level order is the time order.", vcol))
  }
  known <- levels(v)
  if (is.null(levels)) {
    if (length(known) != 2) {
      stop_runtime("invalid_arguments", sprintf(
        "Argument 'levels' is required: visit column '%s' has %d levels (%s); pass the two to pair, earlier first.",
        vcol, length(known), paste(known, collapse = ", ")))
    }
    return(known)
  }
  levels <- as.character(unlist(levels))
  if (length(levels) != 2 || levels[1] == levels[2]) {
    stop_runtime("invalid_arguments", sprintf("Argument 'levels' must name two different levels of '%s'.", vcol))
  }
  bad <- setdiff(levels, known)
  if (length(bad)) {
    stop_runtime("invalid_arguments", sprintf("Argument 'levels': '%s' is not a level of visit column '%s' (levels: %s).",
                                              bad[1], vcol, paste(known, collapse = ", ")))
  }
  if (match(levels[1], known) > match(levels[2], known)) {
    stop_runtime("invalid_arguments", sprintf("Argument 'levels' must be in the visit order of '%s' (earlier first: %s).",
                                              vcol, paste(known, collapse = ", ")))
  }
  levels
}

# Long rows at the two `levels` -> one row per subject (order of first
# appearance). Returns list(data, n_subjects_incomplete, n_rows_incomplete,
# n_missing_level): subjects lacking a row at either level are left out. With
# `group` (a paired card's optional group role, TK4), the group column is
# carried after the subject column; a subject whose group differs between the
# two visits is an error. Plain R only, so exported scripts can inline it.
pair_rows <- function(data, subject, visit, outcome, levels, group = NULL) {
  if (subject %in% levels) stop(sprintf("A visit level has the subject_id column's name '%s'.", subject), call. = FALSE)
  if (!is.null(group) && group %in% levels) stop(sprintf("A visit level has the group column's name '%s'.", group), call. = FALSE)
  v <- as.character(data[[visit]])
  at <- lapply(levels, function(l) data[v == l, , drop = FALSE])
  for (i in 1:2) {
    d <- duplicated(at[[i]][[subject]])
    if (any(d)) {
      stop(sprintf("Subject '%s' has more than one row at visit '%s'.", as.character(at[[i]][[subject]][d][1]), levels[i]), call. = FALSE)
    }
  }
  keep <- v %in% levels
  ids <- unique(data[[subject]][keep])
  pos <- lapply(at, function(a) match(ids, a[[subject]]))
  complete <- !is.na(pos[[1]]) & !is.na(pos[[2]])
  out <- data.frame(ids[complete], stringsAsFactors = FALSE)
  names(out) <- subject
  if (!is.null(group)) {
    g1 <- at[[1]][[group]][pos[[1]][complete]]
    g2 <- at[[2]][[group]][pos[[2]][complete]]
    differs <- vapply(seq_along(g1), function(i) !identical(as.character(g1[i]), as.character(g2[i])), logical(1))
    if (any(differs)) {
      stop(sprintf("Subject '%s' has group '%s' at visit '%s' but '%s' at visit '%s'; a subject's group must not change between the paired visits.",
                   as.character(ids[complete][differs][1]), as.character(g1[differs][1]), levels[1],
                   as.character(g2[differs][1]), levels[2]), call. = FALSE)
    }
    out[[group]] <- g1
  }
  for (i in 1:2) out[[levels[i]]] <- at[[i]][[outcome]][pos[[i]][complete]]
  rownames(out) <- NULL
  list(
    data = out,
    n_subjects_incomplete = sum(!complete),
    n_rows_incomplete = sum(keep & data[[subject]] %in% ids[!complete]),
    n_missing_level = stats::setNames(c(sum(is.na(pos[[1]])), sum(is.na(pos[[2]]))), levels)
  )
}

# Paired cards: refuse missing subject_id or visit values anywhere in the
# bound data, whatever the card's na_policy says (they are the pairing keys).
check_pair_keys <- function(roles, data) {
  keys <- c(subject_id = roles$subject_id, visit = roles$visit)
  n_missing <- vapply(keys, function(col) sum(is.na(data[[col]])), integer(1))
  if (any(n_missing > 0)) {
    bad <- n_missing[n_missing > 0]
    stop_runtime("missing_values",
                 sprintf("Missing values in the pairing role(s) %s (%s); paired tools need every row's subject and visit. Fix them upstream in the dataset derivation.",
                         paste(names(bad), collapse = ", "), paste(sprintf("%s: %d", keys[names(bad)], bad), collapse = ", ")),
                 status = "refused",
                 extra = list(n_missing = as.list(stats::setNames(as.list(bad), keys[names(bad)])),
                              affected_roles = as.list(names(bad)), allowed_na_actions = list("refuse")))
  }
  invisible(TRUE)
}

# The pairing step in run_request. When a subject lacks a level: with
# na_action refuse, stops with needs_decision / incomplete_pairs; with
# complete_case, drops the subject. As in apply_na_policy, dropping needs the
# card's na_policy to allow complete_case for the outcome; if it doesn't, the
# run is refused.
apply_pairing <- function(card, roles, data, levels, na_action) {
  pr <- tryCatch(pair_rows(data, roles$subject_id, roles$visit, roles$outcome, levels, group = roles$group),
                 error = function(e) stop_runtime("invalid_data", conditionMessage(e)))
  if (pr$n_subjects_incomplete == 0) return(pr)
  can_drop <- "complete_case" %in% unlist((card$na_policy %||% list())$outcome)
  if (na_action == "complete_case" && can_drop) return(pr)
  what <- sprintf("%d subject(s) lack a row at one of the paired visits (%s: %d missing, %s: %d missing).",
                  pr$n_subjects_incomplete, levels[1], pr$n_missing_level[[1]], levels[2], pr$n_missing_level[[2]])
  extra <- list(incomplete_pairs = list(n_subjects = pr$n_subjects_incomplete, n_rows = pr$n_rows_incomplete,
                                        n_missing_by_level = as.list(pr$n_missing_level)))
  if (!can_drop) {
    stop_runtime("incomplete_pairs", paste(what, "This tool's na_policy allows only 'refuse'; fix the data upstream."),
                 status = "refused", extra = c(extra, list(allowed_na_actions = list("refuse"))))
  }
  stop_runtime(
    "incomplete_pairs",
    sprintf("%s Re-call with na_action = 'complete_case' to drop those subjects (%d row(s)), or fix the data.",
            what, pr$n_rows_incomplete),
    status = "needs_decision",
    extra = c(extra, list(allowed_na_actions = list("refuse", "complete_case")))
  )
}

# ---------------------------------------------------------------------------
# Preconditions

role_vector <- function(roles, data, role) {
  cols <- roles[[role]]
  if (is.null(cols)) return(NULL)
  if (length(cols) == 1) data[[cols]] else data[cols]
}

# Evaluates a precondition's applies_when. Every role the card uses is defined:
# the bound column's vector, or NULL when the role isn't bound (so
# `!is.null(person_time)` works for an optional role).
applies <- function(expr, roles, data, args, card_roles = names(roles)) {
  if (is.null(expr)) return(TRUE)
  env <- new.env(parent = baseenv())
  for (r in unique(c(card_roles, names(roles)))) assign(r, role_vector(roles, data, r), envir = env)
  for (a in names(args)) assign(a, args[[a]], envir = env)
  isTRUE(eval(parse(text = expr), envir = env))
}

# Splits row indices by the level of `per` (a role name or "overall").
split_rows <- function(per, roles, data) {
  idx <- seq_len(nrow(data))
  if (is.null(per) || per == "overall" || is.null(roles[[per]])) return(list(overall = idx))
  g <- data[[roles[[per]][1]]]
  if (!is.factor(g)) return(list(overall = idx))
  split(idx, droplevels(g))
}

# For a binary outcome: TRUE where the outcome is `outcome_level`, the level
# counted as the event or response. The default is the second level of a
# factor, or 1 for a 0/1 column (a logical outcome was already made 0/1 by
# coerce_columns). Plain R only, so exported scripts can inline it.
outcome_event <- function(x, outcome_level = NULL) {
  if (is.factor(x)) {
    lv <- levels(x)
    level <- if (is.null(outcome_level)) lv[2] else as.character(outcome_level)
    if (length(level) != 1L || !(level %in% lv)) {
      stop(sprintf("outcome_level '%s' is not a level of the outcome (levels: %s).",
                   paste(level, collapse = ", "), paste(lv, collapse = ", ")), call. = FALSE)
    }
    return(as.character(x) == level)
  }
  level <- if (is.null(outcome_level)) 1 else suppressWarnings(as.numeric(outcome_level))
  if (length(level) != 1L || is.na(level) || !(level %in% c(0, 1))) {
    stop(sprintf("outcome_level '%s' must be 0 or 1 for a 0/1 outcome.", paste(outcome_level, collapse = ", ")), call. = FALSE)
  }
  x == level
}

# outcome_event() with an invalid outcome_level turned into invalid_arguments.
outcome_indicator <- function(x, outcome_level = NULL) {
  tryCatch(outcome_event(x, outcome_level), error = function(e) stop_runtime("invalid_arguments", conditionMessage(e)))
}

# The bound outcome column when it is binary, else NULL (also on paired data,
# where the outcome column has become one column per visit).
binary_outcome <- function(roles, data) {
  if (is.null(roles$outcome)) return(NULL)
  x <- data[[roles$outcome]]
  if (is.null(x) || !isTRUE(ROLE_TYPES$binary(x))) return(NULL)
  x
}

event_indicator <- function(roles, data, args) {
  if (!is.null(roles$event)) return(data[[roles$event]] == 1)
  if (!is.null(roles$event_type)) {
    et <- data[[roles$event_type]]
    if (!is.null(args$cause)) return(as.character(et) == args$cause)
    return(as.integer(et) != 1L)
  }
  y <- binary_outcome(roles, data)
  if (!is.null(y)) return(outcome_indicator(y, args$outcome_level))
  rep(FALSE, nrow(data))
}

n_parameters <- function(roles, data) {
  cols <- c(roles$exposure, roles$group, roles$covariate)
  sum(vapply(cols, function(col) {
    x <- data[[col]]
    if (is.factor(x)) length(unique(x)) - 1L else 1L
  }, integer(1)))
}

# The values a generic check reads for `role`. On paired data (one row per
# subject; see pair_rows) the outcome column is gone, so `outcome` means the
# paired difference levels[2] - levels[1].
check_vector <- function(role, roles, data, args) {
  col <- roles[[role]]
  if (is.null(col)) stop_runtime("invalid_card", sprintf("Precondition names role '%s', which is not bound.", role))
  if (role == "outcome" && !(col %in% names(data)) && !is.null(args$levels) && all(args$levels %in% names(data))) {
    return(data[[args$levels[2]]] - data[[args$levels[1]]])
  }
  if (length(col) != 1) stop_runtime("invalid_card", sprintf("Precondition role '%s' must be a single column.", role))
  data[[col]]
}

run_check <- function(pc, roles, data, args) {
  p <- pc$params %||% list()
  time <- if (!is.null(roles$time)) data[[roles$time]]
  switch(pc$check,
    event_binary = {
      ev <- data[[roles$event]]
      list(ok = all(ev %in% c(0, 1)))
    },
    time_nonnegative = list(ok = all(time >= 0)),
    n_columns = {
      # Number of columns bound to a multi-column role (TK4); search eligibility reads it too.
      k <- length(roles[[p$role]])
      list(ok = (is.null(p$min) || k >= p$min) && (is.null(p$max) || k <= p$max),
           detail = sprintf("%s has %d column(s)", p$role, k))
    },
    role_requires = {
      # TK5: when params$role is bound, params$requires must be bound too.
      ok <- is.null(roles[[p$role]]) || !is.null(roles[[p$requires]])
      list(ok = ok, detail = sprintf("%s %s, %s %s", p$role, if (is.null(roles[[p$role]])) "unbound" else "bound",
                                     p$requires, if (is.null(roles[[p$requires]])) "unbound" else "bound"))
    },
    any_missing = {
      # TK5: some value of the role's column(s) is missing.
      k <- sum(is.na(data[roles[[p$role]]]))
      list(ok = k > 0, detail = sprintf("%s has %d missing value(s)", p$role, k))
    },
    n_levels = {
      x <- data[[roles[[p$role]]]]
      k <- length(unique(x))
      list(ok = (is.null(p$min) || k >= p$min) && (is.null(p$max) || k <= p$max), detail = sprintf("%s has %d level(s)", p$role, k))
    },
    min_events = {
      ev <- event_indicator(roles, data, args)
      counts <- vapply(split_rows(p$per, roles, data), function(i) sum(ev[i]), numeric(1))
      list(ok = all(counts >= p$min), detail = paste(sprintf("%s: %d", names(counts), as.integer(counts)), collapse = ", "))
    },
    median_reached = {
      ev <- event_indicator(roles, data, args)
      rows <- split_rows(p$per, roles, data)
      reached <- vapply(rows, function(i) {
        fit <- survfit(Surv(time[i], ev[i]) ~ 1)
        any(fit$surv <= 0.5)
      }, logical(1))
      list(ok = all(reached), detail = if (!all(reached)) paste("not reached in:", paste(names(rows)[!reached], collapse = ", ")))
    },
    within_followup = {
      tt <- args[[p$arg]]
      maxes <- vapply(split_rows(p$per, roles, data), function(i) max(time[i]), numeric(1))
      list(ok = all(max(tt) <= maxes), detail = paste(sprintf("%s max follow-up %g", names(maxes), maxes), collapse = ", "))
    },
    min_at_risk = {
      tt <- args[[p$arg]]
      rows <- split_rows(if (!is.null(roles$group)) "group" else "overall", roles, data)
      at_risk <- vapply(rows, function(i) min(vapply(tt, function(t) sum(time[i] >= t), numeric(1))), numeric(1))
      list(ok = all(at_risk >= p$min), detail = paste(sprintf("%s: %d at risk", names(at_risk), as.integer(at_risk)), collapse = ", "))
    },
    events_per_parameter = {
      # For a binary outcome the limiting count is the rarer outcome level.
      k <- n_parameters(roles, data)
      ev <- event_indicator(roles, data, args)
      binary <- is.null(roles$event) && is.null(roles$event_type) && !is.null(binary_outcome(roles, data))
      e <- if (binary) min(sum(ev), sum(!ev)) else sum(ev)
      what <- if (binary) "events (rarer outcome level)" else "events"
      list(ok = k == 0 || e / k >= p$min, detail = sprintf("%d %s / %d coefficients", as.integer(e), what, as.integer(k)))
    },
    min_n = {
      # Non-missing values of `role` (rows, without a role) overall or per level of `per`.
      x <- if (!is.null(p$role)) check_vector(p$role, roles, data, args)
      counts <- vapply(split_rows(p$per, roles, data), function(i) {
        if (is.null(x)) length(i) else sum(!is.na(x[i]))
      }, numeric(1))
      list(ok = all(counts >= p$min), detail = paste(sprintf("%s: n = %d", names(counts), as.integer(counts)), collapse = ", "))
    },
    nonzero_variance = {
      x <- check_vector(p$role, roles, data, args)
      if (!is.numeric(x)) stop_runtime("invalid_card", sprintf("nonzero_variance needs a numeric role; '%s' is not.", p$role))
      sds <- vapply(split_rows(p$per, roles, data), function(i) {
        v <- x[i][!is.na(x[i])]
        if (length(v) < 2) NA_real_ else stats::sd(v)
      }, numeric(1))
      list(ok = all(!is.na(sds) & sds > 0),
           detail = paste(sprintf("%s: sd %s", names(sds), vapply(sds, function(v) if (is.na(v)) "undefined (n < 2)" else format(signif(v, 4)), "")),
                          collapse = ", "))
    },
    n_per_parameter = {
      k <- n_parameters(roles, data)
      n <- nrow(data)
      list(ok = k == 0 || n / k >= p$min, detail = sprintf("%d rows / %d coefficients", as.integer(n), as.integer(k)))
    },
    expected_counts = {
      # Cochran's rule for the chi-square test on the outcome x `per` table:
      # every expected count >= 1 and at most `max_share` of them below `min`.
      per <- p$per %||% "group"
      y <- factor(check_vector("outcome", roles, data, args))
      g <- factor(check_vector(per, roles, data, args))
      tab <- table(droplevels(y), droplevels(g))
      expct <- outer(rowSums(tab), colSums(tab)) / sum(tab)
      share <- mean(expct < p$min)
      list(ok = all(expct >= 1) && share <= p$max_share,
           detail = sprintf("smallest expected count %.2f; %d of %d cells below %g",
                            min(expct), sum(expct < p$min), length(expct), p$min))
    },
    outcome_both_levels = {
      # Each group (level of `per`) has at least one row at each outcome level.
      ev <- event_indicator(roles, data, args)
      rows <- split_rows(p$per, roles, data)
      n_ev <- vapply(rows, function(i) sum(ev[i]), numeric(1))
      n_non <- vapply(rows, function(i) sum(!ev[i]), numeric(1))
      list(ok = all(n_ev > 0 & n_non > 0),
           detail = paste(sprintf("%s: %d events, %d non-events", names(rows), as.integer(n_ev), as.integer(n_non)),
                          collapse = ", "))
    },
    positive = {
      x <- check_vector(p$role, roles, data, args)
      list(ok = all(x > 0, na.rm = TRUE), detail = sprintf("%s: min %g", p$role, min(x, na.rm = TRUE)))
    },
    overdispersion = {
      # Pearson chi-square / residual df of a Poisson fit of the outcome on the
      # bound predictors (log person_time as offset).
      d <- data
      rhs <- bt(c(roles$exposure, roles$group, roles$strata, roles$covariate))
      if (!is.null(roles$person_time)) {
        d$.statrails_offset <- log(d[[roles$person_time]])
        rhs <- c(rhs, "offset(.statrails_offset)")
      }
      fit <- suppressWarnings(stats::glm(make_formula(bt(roles$outcome), rhs), family = stats::poisson(), data = d))
      ratio <- if (fit$df.residual > 0) sum(stats::residuals(fit, type = "pearson")^2) / fit$df.residual else NA_real_
      list(ok = !is.na(ratio) && ratio <= p$max_ratio,
           detail = sprintf("Pearson chi-square / df = %s (max %g)", if (is.na(ratio)) "undefined (no residual df)" else format(signif(ratio, 4)), p$max_ratio))
    },
    sparse_strata = {
      # Each stratum has at least `min_per_stratum` rows and, with `per`, at
      # least 2 levels of that role (otherwise it adds nothing to MH/CMH).
      s <- interaction(data[roles$strata], drop = TRUE)
      g <- if (!is.null(p$per)) check_vector(p$per, roles, data, args)
      bad <- vapply(split(seq_len(nrow(data)), s), function(i) {
        length(i) < p$min_per_stratum || (!is.null(g) && length(unique(g[i])) < 2)
      }, logical(1))
      list(ok = !any(bad), detail = sprintf("%d of %d strata too sparse%s", sum(bad), length(bad),
                                            if (any(bad)) paste0(": ", paste(names(bad)[bad], collapse = ", ")) else ""))
    },
    cause_has_events = {
      et <- data[[roles$event_type]]
      cause <- args$cause
      ok <- !is.null(cause) && cause %in% levels(et)[-1] && sum(as.character(et) == cause) > 0
      list(ok = ok, detail = sprintf("event types: %s", paste(levels(et)[-1], collapse = ", ")))
    },
    stop_runtime("invalid_card", sprintf("Unknown precondition check '%s'.", pc$check))
  )
}

run_preconditions <- function(card, roles, data, args) {
  results <- list()
  warnings <- character()
  for (pc in card$preconditions %||% list()) {
    entry <- list(check = pc$check, params = pc$params, on_fail = pc$on_fail)
    if (!applies(pc$applies_when, roles, data, args,
                 card_roles = c(unlist(card$data_roles$required), unlist(card$data_roles$optional)))) {
      entry$status <- "skipped"
    } else {
      res <- run_check(pc, roles, data, args)
      entry$status <- if (isTRUE(res$ok)) "passed" else "failed"
      entry$detail <- res$detail
      if (!isTRUE(res$ok)) {
        entry$message <- trimws(pc$message)
        # A failed check may name the tool to use instead (card field `redirect`).
        if (!is.null(pc$redirect)) entry$redirect <- pc$redirect
        if (identical(pc$on_fail, "refuse")) {
          results[[length(results) + 1]] <- entry
          stop_runtime("precondition_failed", trimws(pc$message), status = "refused",
                       extra = c(list(check = pc$check, checks = results), if (!is.null(pc$redirect)) list(redirect = pc$redirect)))
        }
        warnings <- c(warnings, trimws(pc$message))
      }
    }
    results[[length(results) + 1]] <- entry
  }
  list(checks = results, warnings = warnings)
}

# ---------------------------------------------------------------------------
# Helpers for tools

bt <- function(x) paste0("`", x, "`")

surv_lhs <- function(roles, event_expr = NULL) {
  ev <- event_expr %||% bt(roles$event %||% roles$event_type)
  sprintf("Surv(%s, %s)", bt(roles$time), ev)
}

strata_term <- function(roles) {
  if (is.null(roles$strata)) return(character())
  sprintf("strata(%s)", bt(roles$strata))
}

make_formula <- function(lhs, rhs) {
  if (!length(rhs)) rhs <- "1"
  stats::as.formula(paste(lhs, "~", paste(rhs, collapse = " + ")), env = globalenv())
}

strata_labels <- function(x) sub("^[^=]*=", "", x)

relevel_reference <- function(data, col, reference) {
  x <- data[[col]]
  if (!is.factor(x)) return(data)
  x <- droplevels(x)
  if (!is.null(reference)) {
    if (!(reference %in% levels(x))) {
      stop_runtime("invalid_arguments", sprintf("Reference '%s' is not a level of %s (levels: %s).",
                                                reference, col, paste(levels(x), collapse = ", ")))
    }
    x <- stats::relevel(x, ref = reference)
  }
  data[[col]] <- x
  data
}

one_sided_p <- function(z, alternative) {
  switch(alternative,
    two.sided = 2 * stats::pnorm(-abs(z)),
    less = stats::pnorm(z),
    greater = stats::pnorm(z, lower.tail = FALSE)
  )
}

# ---------------------------------------------------------------------------
# Request

package_versions <- function(card) {
  pkgs <- unique(c("survival", "jsonlite", card$method$package, names(card$environment)))
  pkgs <- setdiff(pkgs, "R")
  pkgs <- pkgs[vapply(pkgs, function(p) nzchar(system.file(package = p)), logical(1))]
  list(
    R = paste(R.version$major, R.version$minor, sep = "."),
    packages = lapply(stats::setNames(pkgs, pkgs), function(p) as.character(utils::packageVersion(p)))
  )
}

run_request <- function(req, data, cards_dir = NULL) {
  resp <- list(status = "error", tool_id = req$tool_id, card_version = NULL,
               outputs = list(), warnings = list(), checks = list(),
               n_used = NULL, n_dropped = NULL)
  r_warnings <- character()
  card <- NULL
  cards_dir <- cards_dir %||% req$cards_dir
  open_run_scope(cards_dir, req$na_action %||% "refuse")
  on.exit(close_run_scope(), add = TRUE)
  result <- withCallingHandlers(
    tryCatch({
      card <- load_card(req$tool_id, cards_dir)
      resp$card_version <- card$version
      roles <- normalize_roles(req$roles %||% list())
      validate_roles(card, roles, data)
      # Repeated measures (mirrors the server): on a dataset that marks a visit
      # column, a run must bind `visit`, so visits are never pooled silently.
      marked_visit <- unlist(req$dataset$column_roles$visit)
      if (length(marked_visit) && is.null(roles$visit)) {
        stop_runtime("repeated_measures", sprintf(
          "The dataset marks '%s' as its visit column (repeated measurements per subject); bind the visit role%s, or use a dataset with one row per subject.",
          marked_visit[1], if ("visit" %in% unlist(card$data_roles$optional)) sprintf(" to '%s' for per-visit results", marked_visit[1]) else ""))
      }
      args <- resolve_args(card, req$args)
      co <- coerce_columns(as.data.frame(data), roles)
      check_role_types(card, roles, co$data)
      # An outcome_level that isn't a level of a binary outcome is refused up front.
      ol_col <- roles$outcome
      if (!is.null(args$outcome_level) && !is.null(ol_col) && isTRUE(ROLE_TYPES$binary(co$data[[ol_col]]))) {
        outcome_indicator(co$data[[ol_col]], args$outcome_level)
      }
      na_action <- req$na_action %||% "refuse"
      # Multiple imputation (TK5): na_options, and the auxiliary columns kept
      # next to the bound ones through the missing-value step.
      mi_opts <- NULL
      if (identical(na_action, "multiple_imputation")) {
        mi_opts <- resolve_na_options(req$na_options, unique(unlist(roles)), names(co$data))
      } else if (length(req$na_options)) {
        stop_runtime("invalid_arguments", "na_options apply only with na_action = 'multiple_imputation'.")
      }
      data <- co$data[unique(c(unlist(roles), mi_opts$auxiliary))]
      paired <- isTRUE(card$data_roles$paired)
      if (paired) {
        # The pairing keys must be complete before rows are selected by visit;
        # otherwise a row with a missing visit (or a whole subject) would vanish
        # uncounted.
        check_pair_keys(roles, data)
        # Only the rows at the two paired visits take part (also in the na_policy).
        args$levels <- resolve_pair_levels(roles, data, args$levels)
        data <- data[as.character(data[[roles$visit]]) %in% args$levels, , drop = FALSE]
        n_subjects_at_levels <- length(unique(data[[roles$subject_id]]))
      }
      na <- apply_na_policy(card, roles, data, na_action)
      data <- na$data
      aux <- data[mi_opts$auxiliary]
      data <- data[unique(unlist(roles))]
      impute <- isTRUE(na$impute)
      if (impute) check_mi_requires(card, roles, data, args)
      resp$n_dropped <- as.integer(na$n_dropped)
      resp$n_used <- nrow(data)
      for (r in c("group", "exposure", "strata")) {
        col <- roles[[r]]
        if (!is.null(col) && is.factor(data[[col]])) data[[col]] <- droplevels(data[[col]])
      }
      bound_data <- data  # the bound columns as the script rebuilds them (before pairing)
      if (paired) {
        pr <- apply_pairing(card, roles, data, args$levels, req$na_action %||% "refuse")
        data <- pr$data
        # Paired counts are in subjects: n_used = pairs, n_dropped = subjects
        # with a row at either paired visit that did not end up in a pair
        # (missing outcome or missing visit row; a subject missing the outcome
        # at both visits counts too).
        resp$n_used <- nrow(data)
        resp$n_dropped <- as.integer(n_subjects_at_levels - nrow(data))
      }
      if (isTRUE(card$data_roles$complete_visit_grid)) {
        # TK5 (reference_based_mi, tipping_point): absent subject x visit rows
        # are added with a missing outcome, so n_used = subjects x visits.
        n_before <- nrow(data)
        data <- check_and_expand_grid(roles, data)
        resp$n_used <- nrow(data)
        resp$n_rows_added <- as.integer(nrow(data) - n_before)
      }
      # Under multiple imputation the preconditions are checked on every
      # completed dataset (run_mi), the data each model fits, not here on data
      # with missing values.
      pre <- if (impute) list(checks = list(), warnings = character()) else run_preconditions(card, roles, data, args)
      resp$checks <- pre$checks
      entry <- registered_tool(card$id)
      required <- call_applies(entry, card, roles, data, args)
      RUN_SCOPE$declared <- entry$subtools %||% character()
      # Under multiple imputation the owner's calls and MI_CALLS (mice) are
      # traced in one window across all imputations (run_mi, mi.R).
      run_entry <- entry
      req_calls <- required
      if (impute) {
        run_entry <- list(id = entry$id, calls = c(entry$calls, MI_CALLS),
                          fn = function(data, roles, args) run_mi(entry, card, data, aux, roles, args, mi_opts))
        req_calls <- c(required, stats::setNames(rep(TRUE, length(MI_CALLS)), MI_CALLS))
      }
      traced <- call_traced(run_entry, data, roles, args)
      if (!all(traced$called[req_calls])) {
        missed <- run_entry$calls[req_calls & !traced$called]
        stop_runtime("implementation_mismatch", sprintf(
          "%s declares %s, but the tool function did not call %s. The result was not returned.",
          card$id, paste(run_entry$calls[req_calls], collapse = ", "), paste(missed, collapse = ", ")
        ))
      }
      records <- RUN_SCOPE$records
      check_subtools_ran(entry, card, roles, data, args, records)
      out <- traced$out
      if (impute) {
        pre <- out$pre
        resp$checks <- pre$checks
      }
      if (!identical(as.integer(out$n_model), as.integer(resp$n_used))) {
        stop_runtime("row_count_mismatch", sprintf(
          "The model used %s rows but %d were passed after missing-value handling.",
          paste(out$n_model, collapse = "/"), resp$n_used
        ))
      }
      resp$status <- "ok"
      resp$outputs <- out$outputs
      # calls: what this result was computed with. A tool with conditional calls
      # also lists the declared calls that did not apply to this run.
      resp$implementation <- list(calls = as.list(run_entry$calls[req_calls]), verified = TRUE)
      if (impute) resp$mi <- out$mi
      if (!all(required)) resp$implementation$not_applicable <- as.list(entry$calls[!required])
      # Composing tools: one entry per subtool run (repeated calls collapsed, n_calls summed).
      subtools <- collapse_subtool_records(records)
      if (length(subtools)) resp$implementation$subtools <- subtools
      sub_calls <- unique(unlist(lapply(subtools, function(s) unlist(s$calls))))
      sub_warnings <- unlist(lapply(records, function(r) if (length(r$warnings)) paste0(r$tool_id, ": ", r$warnings)))
      resp$loaded_namespaces <- loaded_namespace_versions()
      mi_note <- if (identical(na_action, "multiple_imputation") && !impute) {
        "na_action multiple_imputation: no missing values were left to impute in the bound columns, so the tool ran once on the data as is (no pooling)."
      }
      resp$warnings <- as.list(unique(c(coercion_warnings(co$coerced, data, args), pre$warnings, sub_warnings, mi_note)))
      # The exported script, when the request says how the dataset was built.
      if (!is.null(req$dataset$source) && !is.null(entry$script)) {
        bound <- unique(unlist(roles))
        ctx <- list(
          run_id = req$run_id, lockfile_sha256 = req$lockfile_sha256, card = card, dataset = req$dataset,
          roles = roles, args = args, na_action = req$na_action %||% "refuse",
          levels = Filter(Negate(is.null), lapply(stats::setNames(bound, bound), function(col) {
            if (is.factor(bound_data[[col]])) levels(bound_data[[col]])
          })),
          n_used = resp$n_used, n_dropped = resp$n_dropped, n_rows_added = resp$n_rows_added, checks = pre$checks,
          # Package pins: the parent's and the subtools' applied calls.
          calls = unique(c(run_entry$calls[req_calls], sub_calls)),
          # available_case: the columns whose missing values the run kept.
          available_case_cols = unique(unlist(roles[intersect(names(roles), na_policy_roles(card, "available_case"))])),
          # multiple_imputation: the columns whose missing values are imputed, and the run's MI settings.
          mi_cols = unique(unlist(roles[intersect(names(roles), na_policy_roles(card, "multiple_imputation"))])),
          mi = if (impute) list(m = mi_opts$m, seed = mi_opts$seed, auxiliary = mi_opts$auxiliary,
                                block = card$multiple_imputation),
          paired = if (paired) list(subject = roles$subject_id, visit = roles$visit, outcome = roles$outcome,
                                    levels = args$levels, group = roles$group),
          cards_dir = cards_dir,
          # A composing tool's script reads which subtools ran, with which roles.
          subtool_records = records
        )
        resp$script <- tryCatch(render_script(entry, ctx), error = function(e) {
          resp$warnings <<- c(resp$warnings, list(paste("No exported script:", conditionMessage(e))))
          NULL
        })
      }
      resp
    }, statrails_stop = function(e) {
      resp$status <- e$status
      resp$reason <- e$reason
      resp$message <- conditionMessage(e)
      for (k in names(e$extra)) resp[k] <- list(e$extra[[k]])
      resp
    }, error = function(e) {
      resp$status <- "error"
      resp$reason <- "r_error"
      resp$message <- conditionMessage(e)
      resp
    }),
    warning = function(w) {
      r_warnings <<- c(r_warnings, conditionMessage(w))
      invokeRestart("muffleWarning")
    }
  )
  if (length(r_warnings)) result$warnings <- c(result$warnings, as.list(paste("R warning:", r_warnings)))
  result$lib_paths <- I(.libPaths())
  if (!is.null(card)) {
    result$versions <- package_versions(card)
    if (identical(result$status, "ok")) {
      result$interpretation <- card$interpretation
      result$follow_ups <- card$follow_ups
    }
  }
  result
}

to_json <- function(x) {
  jsonlite::toJSON(x, auto_unbox = TRUE, null = "null", na = "null", digits = NA, dataframe = "rows")
}

run_request_json <- function(req_json, data, cards_dir = NULL) {
  req <- jsonlite::fromJSON(req_json, simplifyVector = FALSE)
  to_json(run_request(req, data, cards_dir))
}
