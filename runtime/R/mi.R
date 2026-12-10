# Multiple imputation under MAR (TK5): the `multiple_imputation` na_action.
#
# A card opts in by listing multiple_imputation in the na_policy of its
# outcome and/or covariate roles and by declaring a `multiple_imputation`
# block (docs/tool-cards.md > "Multiple imputation"):
#
#   multiple_imputation:
#     keys: [type, term]        # output columns that match rows across imputations
#     estimate: estimate        # the column pooled with Rubin's rules (analysis scale)
#     se: se
#     constant: [adjust, n_obs] # must be equal in every imputation (else error)
#     dfcom: df                 # complete-data df: an output column (mean over imputations) or Inf
#     requires: 'adjust != "dunnettx"'   # optional R condition over roles/args; FALSE -> refused
#     alternative: alternative  # optional: the argument naming the alternative hypothesis
#     p_adjust: {arg: adjust, rows: 'type == "contrast"'}  # optional: p.adjust over these rows
#     back_transform: {fn: exp, to: or}  # optional: `to` = exp(pooled estimate); lcl/ucl exp'd
#
# run_mi() imputes the bound columns (plus any auxiliary columns) with
# mice::mice, runs the owner tool on each completed dataset inside one trace
# window, and pools with mice::pool.scalar (Barnard-Rubin df with the block's
# dfcom). The helpers mi_impute(), mi_complete() and mi_pool() use only base R
# and mice: the exported script inlines them, so the script and the run
# compute the pooled result the same way.

MI_DEFAULTS <- list(m = 20L, seed = 20261210L)
MI_CALLS <- c("mice::mice", "mice::pool.scalar")

# na_options from the request, with defaults; `bound`: the bound columns,
# `available`: the dataset's columns.
resolve_na_options <- function(na_options, bound, available) {
  o <- na_options %||% list()
  unknown <- setdiff(names(o), c("m", "seed", "auxiliary"))
  if (length(unknown)) {
    stop_runtime("invalid_arguments", sprintf("Unknown na_options: %s (allowed: m, seed, auxiliary).",
                                              paste(unknown, collapse = ", ")))
  }
  m <- o$m %||% MI_DEFAULTS$m
  if (!is.numeric(m) || length(m) != 1 || m != round(m) || m < 2 || m > 200) {
    stop_runtime("invalid_arguments", "na_options.m must be a whole number from 2 to 200.")
  }
  seed <- o$seed %||% MI_DEFAULTS$seed
  if (!is.numeric(seed) || length(seed) != 1 || seed != round(seed) || abs(seed) > .Machine$integer.max) {
    stop_runtime("invalid_arguments", "na_options.seed must be a whole number (a 32-bit integer).")
  }
  aux <- as.character(unlist(o$auxiliary %||% list()))
  bad <- setdiff(aux, available)
  if (length(bad)) {
    stop_runtime("invalid_arguments", sprintf("na_options.auxiliary column(s) not in the dataset: %s.",
                                              paste(bad, collapse = ", ")))
  }
  dup <- intersect(aux, bound)
  if (length(dup)) {
    stop_runtime("invalid_arguments", sprintf(
      "na_options.auxiliary column(s) %s are bound to a role; auxiliary columns are extra imputation predictors only.",
      paste(dup, collapse = ", ")))
  }
  list(m = as.integer(m), seed = as.integer(seed), auxiliary = unique(aux))
}

# Impute every column of `data` with mice's defaults (pmm numeric, logreg
# binary factor, polyreg unordered / polr ordered factor); every column is a
# predictor. Character columns become factors and logical columns two-level
# factors (mice imputes neither type); mi_complete() turns logicals back.
mi_impute <- function(data, m, seed) {
  logical_cols <- names(data)[vapply(data, is.logical, logical(1))]
  for (col in names(data)) {
    if (is.character(data[[col]])) data[[col]] <- factor(data[[col]])
    if (is.logical(data[[col]])) data[[col]] <- factor(data[[col]], levels = c(FALSE, TRUE))
  }
  imp <- mice::mice(data, m = m, seed = seed, printFlag = FALSE)
  list(imp = imp, logical_cols = logical_cols)
}

# The i-th completed dataset, restricted to `cols`.
mi_complete <- function(mi, i, cols) {
  d <- mice::complete(mi$imp, i)
  for (col in mi$logical_cols) d[[col]] <- as.logical(as.character(d[[col]]))
  d[cols]
}

# Pool a list of per-imputation output tables with Rubin's rules. Returns
# list(outputs, fmi, riv): `outputs` has the first imputation's layout, with
# the pooled estimate, SE and (where the tables have them) df, t, p_value,
# lcl and ucl; `constant` columns kept; every other column NA. `fmi` / `riv`:
# per output row, the fraction of missing information and relative increase
# in variance.
mi_pool <- function(outs, block, args) {
  m <- length(outs)
  # Output columns recomputed from the pooled estimate and SE (where present).
  stat_cols <- c("df", "t", "p_value", "lcl", "ucl")
  keys <- unlist(block$keys)
  key_of <- function(o) do.call(paste, c(lapply(keys, function(k) as.character(o[[k]])), sep = "\r"))
  k1 <- key_of(outs[[1]])
  for (o in outs[-1]) {
    if (!identical(key_of(o), k1)) stop("The output rows differ across imputations; they cannot be pooled.")
  }
  res <- outs[[1]]
  n <- nrow(res)
  for (col in unlist(block$constant)) {
    for (o in outs[-1]) {
      if (!isTRUE(all.equal(o[[col]], res[[col]], tolerance = 0))) {
        stop(sprintf("Output column '%s' differs across imputations; it must be the same in every one.", col))
      }
    }
  }
  est <- block$estimate
  se <- block$se
  Q <- matrix(vapply(outs, function(o) as.numeric(o[[est]]), numeric(n)), nrow = n)
  U <- matrix(vapply(outs, function(o) as.numeric(o[[se]])^2, numeric(n)), nrow = n)
  dfcom_spec <- block$dfcom
  dfcom <- if (is.numeric(dfcom_spec) || identical(as.character(dfcom_spec), "Inf")) {
    rep(Inf, n)
  } else {
    rowMeans(matrix(vapply(outs, function(o) as.numeric(o[[dfcom_spec]]), numeric(n)), nrow = n))
  }
  # Which statistic cells to fill: where every imputation has a value.
  has <- function(col) {
    if (!(col %in% names(res))) return(rep(FALSE, n))
    rowSums(matrix(vapply(outs, function(o) is.na(o[[col]]), logical(n)), nrow = n)) == 0
  }
  fill <- lapply(stats::setNames(stat_cols, stat_cols), has)
  qbar <- rep(NA_real_, n); tvar <- rep(NA_real_, n); df <- rep(NA_real_, n)
  fmi <- rep(NA_real_, n); riv <- rep(NA_real_, n)
  for (r in seq_len(n)) {
    if (anyNA(Q[r, ]) || anyNA(U[r, ])) next
    p <- mice::pool.scalar(Q[r, ], U[r, ], dfcom = dfcom[r])
    qbar[r] <- p$qbar; tvar[r] <- p$t; df[r] <- p$df; fmi[r] <- p$fmi; riv[r] <- p$r
  }
  sd <- sqrt(tvar)
  tstat <- qbar / sd
  alternative <- if (!is.null(block$alternative)) args[[block$alternative]] %||% "two.sided" else "two.sided"
  conf_level <- args$conf_level %||% 0.95
  p_value <- switch(alternative,
                    greater = stats::pt(tstat, df, lower.tail = FALSE),
                    less = stats::pt(tstat, df),
                    2 * stats::pt(-abs(tstat), df))
  # CI level per row: 1 - (1 - conf_level) / k for p_adjust rows under
  # bonferroni or holm (k = number of those rows), as emmeans does.
  alpha <- rep(1 - conf_level, n)
  pa <- block$p_adjust
  if (!is.null(pa)) {
    method <- args[[pa$arg]] %||% "none"
    rows <- if (is.null(pa$rows)) rep(TRUE, n) else as.logical(eval(parse(text = pa$rows), envir = res, enclos = baseenv()))
    rows <- rows & !is.na(p_value)
    if (method %in% c("holm", "bonferroni") && any(rows)) {
      p_value[rows] <- stats::p.adjust(p_value[rows], method = method)
      alpha[rows] <- alpha[rows] / sum(rows)
    } else if (!identical(method, "none")) {
      stop(sprintf("Multiplicity adjustment '%s' cannot be pooled across imputations.", method))
    }
  }
  lcl <- switch(alternative, greater = qbar - stats::qt(1 - alpha, df) * sd, less = rep(-Inf, n),
                qbar - stats::qt(1 - alpha / 2, df) * sd)
  ucl <- switch(alternative, greater = rep(Inf, n), less = qbar + stats::qt(1 - alpha, df) * sd,
                qbar + stats::qt(1 - alpha / 2, df) * sd)
  bt <- block$back_transform
  if (!is.null(bt)) {
    f <- match.fun(bt$fn)
    lcl <- f(lcl); ucl <- f(ucl)
  }
  # Every column not pooled, recomputed, a key or constant is NA under MI.
  pooled <- c(keys, unlist(block$constant), est, se, stat_cols, bt$to)
  for (col in setdiff(names(res), pooled)) res[[col]] <- res[[col]][rep(NA_integer_, n)]
  res[[est]] <- qbar
  res[[se]] <- sd
  if (!is.null(bt)) res[[bt$to]] <- f(qbar)
  stat <- list(df = df, t = tstat, p_value = p_value, lcl = lcl, ucl = ucl)
  for (col in stat_cols) {
    if (col %in% names(res)) res[[col]] <- ifelse(fill[[col]], stat[[col]], NA_real_)
  }
  list(outputs = res, fmi = fmi, riv = riv)
}

# Runs `entry` (the owner tool) under multiple imputation. `data`: the bound
# columns after missing-value handling (NAs kept in roles whose na_policy
# lists multiple_imputation); `aux`: the auxiliary columns, row-aligned.
# Called inside call_traced(), so the owner's calls and MI_CALLS are traced
# across all imputations. Returns the tool-function result shape
# list(outputs, n_model) plus `mi`.
run_mi <- function(entry, card, data, aux, roles, args, opts) {
  block <- card$multiple_imputation
  bound <- names(data)
  idata <- if (length(opts$auxiliary)) cbind(data, aux[opts$auxiliary]) else data
  n_imputed <- colSums(is.na(idata))
  mi <- mi_impute(idata, opts$m, opts$seed)
  outs <- vector("list", opts$m)
  checks <- vector("list", opts$m)
  warnings <- character()
  for (i in seq_len(opts$m)) {
    d <- mi_complete(mi, i, bound)
    left <- names(d)[colSums(is.na(d)) > 0]
    if (length(left)) {
      events <- mi$imp$loggedEvents
      stop_runtime("imputation_incomplete", sprintf(
        "mice left missing values in %s (imputation %d), usually because the column is constant or collinear with others (see logged_events). Use complete_case, or add or drop auxiliary columns.",
        paste(left, collapse = ", "), i),
        status = "refused", extra = list(logged_events = if (is.null(events)) list() else events))
    }
    # Preconditions on the completed dataset; a refusal names the imputation.
    pre <- tryCatch(run_preconditions(card, roles, d, args), statrails_stop = function(e) {
      stop_runtime(e$reason, sprintf("In imputation %d of %d: %s", i, opts$m, conditionMessage(e)),
                   status = e$status, extra = c(e$extra, list(imputation = i)))
    })
    checks[[i]] <- pre$checks
    warnings <- unique(c(warnings, pre$warnings))
    res <- entry$fn(d, roles, args)
    if (!identical(as.integer(res$n_model), nrow(d))) {
      stop_runtime("row_count_mismatch", sprintf(
        "In imputation %d the model used %s rows but %d were passed.", i, paste(res$n_model, collapse = "/"), nrow(d)))
    }
    outs[[i]] <- res$outputs
  }
  pooled <- tryCatch(mi_pool(outs, block, args), error = function(e) {
    stop_runtime("mi_pooling_failed", conditionMessage(e))
  })
  list(outputs = pooled$outputs, n_model = nrow(data),
       pre = list(checks = mi_merge_checks(checks), warnings = warnings),
       mi = list(m = opts$m, seed = opts$seed, maxit = as.integer(mi$imp$iteration),
                 auxiliary = as.list(opts$auxiliary),
                 n_imputed = as.list(n_imputed[n_imputed > 0]),
                 fmi = as.list(pooled$fmi), riv = as.list(pooled$riv)))
}

# One list of checks from the per-imputation lists: each check's worst status
# (failed > passed > skipped), with the detail of the first imputation in which
# it failed and, if it failed in some, `n_failed_imputations`.
mi_merge_checks <- function(checks) {
  if (!length(checks) || !length(checks[[1]])) return(list())
  rank <- c(skipped = 0, passed = 1, failed = 2)
  lapply(seq_along(checks[[1]]), function(k) {
    per <- lapply(checks, function(cl) cl[[k]])
    status <- vapply(per, function(ch) ch$status, character(1))
    failed <- which(status == "failed")
    ch <- if (length(failed)) per[[failed[1]]] else per[[which.max(rank[status])]]
    if (length(failed)) {
      ch$n_failed_imputations <- length(failed)
      ch$detail <- sprintf("%s (failed in %d of %d imputations)", ch$detail %||% "", length(failed), length(checks))
    }
    ch
  })
}

# Is MI possible for this card and run? The block's `requires` condition,
# evaluated like a call condition; FALSE -> refused, mi_not_supported.
check_mi_requires <- function(card, roles, data, args) {
  cond <- card$multiple_imputation$requires
  if (is.null(cond)) return(invisible(TRUE))
  ok <- applies(cond, roles, data, args)
  if (!isTRUE(ok)) {
    stop_runtime("mi_not_supported", sprintf(
      "%s cannot pool these settings across imputations: multiple imputation needs %s. Change the arguments, or use complete_case.",
      card$id, cond), status = "refused")
  }
  invisible(TRUE)
}

# Card-load check of the multiple_imputation block against na_policy and outputs.
check_mi_block <- function(card) {
  mi_roles <- na_policy_roles(card, "multiple_imputation")
  block <- card$multiple_imputation
  if (!length(mi_roles) && is.null(block)) return(invisible(TRUE))
  bad <- function(msg) stop_runtime("invalid_card", sprintf("Card %s: %s", card$id, msg))
  if (is.null(block)) bad("na_policy lists multiple_imputation but the card has no multiple_imputation block.")
  if (!length(mi_roles)) bad("the card has a multiple_imputation block but its na_policy lists it for no role.")
  wrong <- setdiff(mi_roles, c("outcome", "covariate"))
  if (length(wrong)) bad(sprintf("multiple_imputation is for outcome and covariate roles only; na_policy lists it for %s.",
                                 paste(wrong, collapse = ", ")))
  outs <- vapply(card$outputs, function(o) o$name, character(1))
  cols <- c(unlist(block$keys), block$estimate, block$se, unlist(block$constant), block$back_transform$to,
            if (!identical(as.character(block$dfcom), "Inf") && !is.numeric(block$dfcom)) block$dfcom)
  if (is.null(block$keys) || is.null(block$estimate) || is.null(block$se) || is.null(block$dfcom)) {
    bad("the multiple_imputation block needs keys, estimate, se and dfcom.")
  }
  missing <- setdiff(cols, outs)
  if (length(missing)) bad(sprintf("multiple_imputation names column(s) not in outputs: %s.", paste(missing, collapse = ", ")))
  invisible(TRUE)
}
