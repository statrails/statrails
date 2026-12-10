# descriptive.baseline_characteristics: implementation of
# toolkits/descriptive/baseline_characteristics.yaml.
# "Table 1": a composing tool with no calls of its own. Every number comes
# from a subtool run (summary_continuous / summary_categorical, the p-value
# owners, standardized_mean_difference) through run_subtool(), so it equals
# that tool's own output exactly (see docs/tool-cards.md, Composition).

# Number of non-missing group levels (0 without a group). Used in the
# subtool conditions. Plain R only.
bc_n_groups <- function(group) {
  if (is.null(group)) return(0L)
  length(unique(group[!is.na(group)]))
}

# The data for one variable: the variable (a numeric 0/1 or logical one
# turned into a factor, so it is summarized and tested as categorical) and
# the group. Plain R only.
bc_prepare <- function(data, var, group = NULL) {
  d <- data[c(var, group)]
  x <- d[[var]]
  if (!is.factor(x) && (!is.numeric(x) || smd_is_binary(x))) {
    d[[var]] <- factor(as.character(x), categorical_levels(x))
  }
  d
}

# The p-value subtool for a variable, or NULL.
bc_test_id <- function(categorical, p_values, k) {
  if (p_values == "none" || k < 2) return(NULL)
  if (categorical) return("categorical.association_test")
  if (k == 2) {
    if (p_values == "parametric") "continuous.mean_difference" else "continuous.wilcoxon_rank_sum_hl"
  } else {
    if (p_values == "parametric") "continuous.oneway_anova" else "continuous.kruskal_wallis"
  }
}

bc_test_roles <- function(var, group) list(outcome = var, group = group)

bc_test_args <- function(test_id) {
  switch(test_id,
         "categorical.association_test" = list(test = "auto", correct = TRUE),
         "continuous.mean_difference" = list(var_equal = FALSE),
         "continuous.oneway_anova" = list(var_equal = FALSE),
         list())
}

# Rows a p-value subtool used, from its own outputs. Plain R only.
bc_test_n <- function(test_id, out) {
  switch(test_id,
         "categorical.association_test" = out$n_total[1],
         "continuous.mean_difference" = , "continuous.wilcoxon_rank_sum_hl" = out$n_comparison[1] + out$n_reference[1],
         sum(out$n))
}

# Decimals shown for a numeric variable's summaries: one more than the data
# has (the data's decimals capped at 3). Plain R only.
bc_digits <- function(x) {
  x <- x[!is.na(x)]
  d <- 0L
  while (d < 3L && any(abs(round(x, d) - x) > 1e-9 * pmax(1, abs(x)))) d <- d + 1L
  d + 1L
}

bc_fmt <- function(v, digits) ifelse(is.na(v), "NA", formatC(v, format = "f", digits = digits))

# The rows of one variable from its summary, test and SMD outputs. Plain R only.
bc_rows <- function(var, categorical, summ, digits, continuous_stats, test_id = NULL, test_out = NULL,
                    n_passed = NA_integer_, smd_out = NULL) {
  num_cols <- c("mean", "sd", "median", "q1", "q3", "min", "max")
  if (categorical) {
    rows <- data.frame(variable = var, stat = NA_character_, level = summ$level, group = summ$group,
                       n = summ$n, n_missing = summ$n_missing, stringsAsFactors = FALSE)
    for (col in num_cols) rows[[col]] <- NA_real_
    rows$count <- summ$count
    rows$percent <- summ$percent
    rows$display <- sprintf("%d (%s%%)", as.integer(summ$count), bc_fmt(summ$percent, 1))
  } else {
    stats <- switch(continuous_stats, mean_sd = "mean (SD)", median_iqr = "median [Q1, Q3]",
                    c("mean (SD)", "median [Q1, Q3]"))
    rows <- do.call(rbind, lapply(stats, function(st) {
      r <- data.frame(variable = var, stat = st, level = NA_character_, group = summ$group,
                      n = summ$n, n_missing = summ$n_missing, stringsAsFactors = FALSE)
      for (col in num_cols) r[[col]] <- summ[[col]]
      r$count <- NA_integer_
      r$percent <- NA_real_
      r$display <- if (st == "mean (SD)") {
        sprintf("%s (%s)", bc_fmt(summ$mean, digits), bc_fmt(summ$sd, digits))
      } else {
        sprintf("%s [%s, %s]", bc_fmt(summ$median, digits), bc_fmt(summ$q1, digits), bc_fmt(summ$q3, digits))
      }
      r
    }))
  }
  rows$p_value <- NA_real_
  rows$p_method <- NA_character_
  rows$p_n_used <- NA_integer_
  rows$p_n_dropped <- NA_integer_
  if (!is.null(test_id)) {
    n_used <- as.integer(bc_test_n(test_id, test_out))
    rows$p_value <- test_out$p_value[1]
    rows$p_method <- test_out$method[1]
    rows$p_n_used <- n_used
    rows$p_n_dropped <- as.integer(n_passed) - n_used
  }
  rows$smd <- NA_real_
  if (!is.null(smd_out)) {
    if (nrow(smd_out) == 1) {
      rows$smd <- smd_out$smd
    } else {
      at <- match(rows$group, smd_out$group)
      rows$smd <- smd_out$smd[at]
    }
  }
  rownames(rows) <- NULL
  rows
}

run_baseline_characteristics <- function(data, roles, args) {
  group <- roles$group
  if (is.null(group) && (args$p_values != "none" || isTRUE(args$smd))) {
    stop_runtime("invalid_arguments", "p_values and smd compare groups: bind the group role, or set p_values = 'none' and smd = false.")
  }
  k <- bc_n_groups(if (is.null(group)) NULL else data[[group]])
  na <- run_na_action()
  out <- list()
  for (var in roles$variable) {
    d <- bc_prepare(data, var, group)
    categorical <- is.factor(d[[var]])
    sroles <- c(list(variable = var), if (!is.null(group)) list(group = group))
    summ <- if (categorical) {
      run_subtool("descriptive.summary_categorical", d, sroles, list(overall = isTRUE(args$overall)), na_action = na)$outputs
    } else {
      run_subtool("descriptive.summary_continuous", d, sroles,
                  list(overall = isTRUE(args$overall), quantile_type = args$quantile_type), na_action = na)$outputs
    }
    test_id <- bc_test_id(categorical, args$p_values, k)
    test_out <- if (!is.null(test_id)) {
      run_subtool(test_id, d, bc_test_roles(var, group), bc_test_args(test_id), na_action = "complete_case")$outputs
    }
    smd_out <- if (isTRUE(args$smd)) {
      run_subtool("descriptive.standardized_mean_difference", data[c(var, group)], list(variable = var, group = group),
                  list(), na_action = "complete_case")$outputs
    }
    out[[length(out) + 1]] <- bc_rows(var, categorical, summ, if (categorical) NA else bc_digits(d[[var]]),
                                      args$continuous_stats, test_id, test_out, nrow(d), smd_out)
  }
  res <- do.call(rbind, out)
  rownames(res) <- NULL
  list(outputs = res, n_model = nrow(data))
}

# The subtool records of the run that concern one variable (bound as its
# `variable` or `outcome`), in run order.
bc_var_records <- function(records, var) {
  Filter(function(rec) identical(rec$roles$variable, var) || identical(rec$roles$outcome, var), records)
}

# Exported script: the subtools that ran (from the run's records), each
# inlined from its own template per variable, then the same bc_rows() assembly.
script_baseline_characteristics <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  group <- r$group
  helpers <- c("smd_is_binary", "categorical_levels", "bc_prepare", "bc_test_n", "bc_digits", "bc_fmt", "bc_rows")
  code <- c("rows <- list()")
  for (var in r$variable) {
    ids <- vapply(bc_var_records(ctx$subtool_records, var), function(rec) rec$tool_id, character(1))
    categorical <- "descriptive.summary_categorical" %in% ids
    test_id <- setdiff(ids, c("descriptive.summary_categorical", "descriptive.summary_continuous",
                              "descriptive.standardized_mean_difference"))
    test_id <- if (length(test_id)) test_id[1] else NULL
    sroles <- c(list(variable = var), if (!is.null(group)) list(group = group))
    sid <- if (categorical) "descriptive.summary_categorical" else "descriptive.summary_continuous"
    sargs <- if (categorical) list(overall = isTRUE(a$overall)) else list(overall = isTRUE(a$overall), quantile_type = a$quantile_type)
    s <- script_subtool(sid, ctx, sroles, sargs, ctx$na_action)
    helpers <- c(helpers, s$helpers)
    code <- c(code, sprintf("# ---- %s", var),
              sprintf("d <- bc_prepare(data, %s, %s)", script_lit(var), script_lit(group)),
              paste("summ <- local({ data <- d", s$code, "})", sep = "\n"))
    if (!is.null(test_id)) {
      t <- script_subtool(test_id, ctx, bc_test_roles(var, group), bc_test_args(test_id), "complete_case")
      helpers <- c(helpers, t$helpers)
      code <- c(code, paste("test_out <- local({ data <- d", t$code, "})", sep = "\n"))
    } else {
      code <- c(code, "test_out <- NULL")
    }
    if ("descriptive.standardized_mean_difference" %in% ids) {
      m <- script_subtool("descriptive.standardized_mean_difference", ctx, list(variable = var, group = group),
                          list(), "complete_case")
      helpers <- c(helpers, m$helpers)
      code <- c(code, paste(sprintf("smd_out <- local({ data <- data[%s]", script_lit(c(var, group))), m$code, "})", sep = "\n"))
    } else {
      code <- c(code, "smd_out <- NULL")
    }
    code <- c(code, sprintf(
      "rows[[length(rows) + 1]] <- bc_rows(%s, %s, summ, %s, %s, %s, test_out, nrow(d), smd_out)",
      script_lit(var), script_lit(categorical), if (categorical) "NA" else sprintf("bc_digits(d[[%s]])", script_lit(var)),
      script_lit(a$continuous_stats), script_lit(test_id)))
  }
  code <- c(code, "result <- do.call(rbind, rows)", "rownames(result) <- NULL")
  list(helpers = unique(helpers), code = paste(code, collapse = "\n"))
}

register_tool(
  "descriptive.baseline_characteristics", run_baseline_characteristics,
  subtools = list(
    "descriptive.summary_continuous" = "smd_any_numeric(variable)",
    "descriptive.summary_categorical" = "smd_any_categorical(variable)",
    "continuous.mean_difference" = "p_values == 'parametric' && smd_any_numeric(variable) && bc_n_groups(group) == 2",
    "continuous.wilcoxon_rank_sum_hl" = "p_values == 'nonparametric' && smd_any_numeric(variable) && bc_n_groups(group) == 2",
    "continuous.oneway_anova" = "p_values == 'parametric' && smd_any_numeric(variable) && bc_n_groups(group) >= 3",
    "continuous.kruskal_wallis" = "p_values == 'nonparametric' && smd_any_numeric(variable) && bc_n_groups(group) >= 3",
    "categorical.association_test" = "p_values != 'none' && smd_any_categorical(variable) && bc_n_groups(group) >= 2",
    "descriptive.standardized_mean_difference" = "isTRUE(smd) && !is.null(group)"
  ),
  script = script_baseline_characteristics
)
