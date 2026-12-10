# missing_data.missingness_summary: implementation of
# toolkits/missing_data/missingness_summary.yaml. Returns list(outputs, n_model).
# Missing values in `variable` columns are what it counts (na_action
# available_case keeps them). Three kinds of rows (`type`):
#   variable  per variable x group (x visit): n rows, n_missing, pct_missing;
#             with subject_id and visit, also n_absent (subject x visit rows
#             that are not in the data, counted as missing in pct_missing)
#   pattern   missing-data patterns of the variable columns over all rows
#             (mice::md.pattern): the variables missing together, n rows
#   dropout   with subject_id and visit: per variable x group, subjects whose
#             values over the visits (in visit order) are complete, monotone
#             (observed, then missing at every later visit), intermittent (a
#             missing visit followed by an observed one) or all_missing
# Plain R (plus mice::md.pattern), so exported scripts inline these helpers.

# The patterns of `data[vars]`: data.frame(pattern, n, n_missing), in
# mice::md.pattern's order (complete first, then by number missing). pattern
# names the missing variables in `vars` order ("complete" when none).
missingness_patterns <- function(data, vars) {
  x <- data[vars]
  if (length(vars) == 1) {
    miss <- is.na(x[[1]])
    rows <- list(c(FALSE), c(TRUE))
    counts <- c(sum(!miss), sum(miss))
    keep <- counts > 0
    pats <- lapply(rows[keep], function(r) vars[r])
    counts <- counts[keep]
  } else {
    md <- mice::md.pattern(x, plot = FALSE)
    md <- md[-nrow(md), -ncol(md), drop = FALSE]
    counts <- as.integer(rownames(md))
    pats <- lapply(seq_len(nrow(md)), function(i) intersect(vars, colnames(md)[md[i, ] == 0]))
  }
  data.frame(pattern = vapply(pats, function(p) if (length(p)) paste(p, collapse = ", ") else "complete", character(1)),
             n = as.integer(counts), n_missing = vapply(pats, length, integer(1)), stringsAsFactors = FALSE)
}

# One subject's observed (TRUE) / missing (FALSE) values over the visits in
# order -> "complete", "monotone", "intermittent" or "all_missing".
dropout_type <- function(obs) {
  if (all(obs)) return("complete")
  if (!any(obs)) return("all_missing")
  last <- max(which(obs))
  if (all(obs[seq_len(last)])) "monotone" else "intermittent"
}

missingness_summary_table <- function(data, variables, group = NULL, subject_id = NULL, visit = NULL, overall = TRUE) {
  longitudinal <- !is.null(subject_id) && !is.null(visit)
  rows <- list()
  # Per variable x cell.
  for (var in variables) {
    for (cell in descriptive_cells(data, group, visit, overall)) {
      x <- data[[var]][cell$rows]
      row <- data.frame(type = "variable", variable = var, stringsAsFactors = FALSE)
      if (!is.null(visit)) row$visit <- cell$visit
      row$group <- cell$group
      row$pattern <- NA_character_
      row$n <- length(x)
      row$n_missing <- sum(is.na(x))
      if (longitudinal) {
        # Subjects of this group (all of them for "Overall") without a row at this visit.
        subj <- if (cell$group == "Overall") unique(data[[subject_id]])
                else unique(data[[subject_id]][as.character(data[[group]]) == cell$group])
        row$n_absent <- length(setdiff(as.character(subj), as.character(data[[subject_id]][cell$rows])))
      }
      absent <- if (longitudinal) row$n_absent else 0L
      row$pct_missing <- if (row$n + absent) 100 * (row$n_missing + absent) / (row$n + absent) else NA_real_
      rows[[length(rows) + 1]] <- row
    }
  }
  vrows <- do.call(rbind, rows)
  # Patterns over all rows.
  pats <- missingness_patterns(data, variables)
  prow <- vrows[rep(NA_integer_, nrow(pats)), , drop = FALSE]
  prow$type <- "pattern"
  prow$group <- "Overall"
  prow$pattern <- pats$pattern
  prow$n <- pats$n
  prow$n_missing <- pats$n_missing
  prow$pct_missing <- 100 * pats$n / nrow(data)
  out <- rbind(vrows, prow)
  # Dropout types per subject.
  if (longitudinal) {
    visits <- levels(droplevels(data[[visit]]))
    subjects <- unique(as.character(data[[subject_id]]))
    sid <- as.character(data[[subject_id]])
    vis <- as.character(data[[visit]])
    sgroup <- if (!is.null(group)) vapply(subjects, function(s) as.character(data[[group]][match(s, sid)]), character(1))
    sdata <- data.frame(.s = subjects, stringsAsFactors = FALSE)
    if (!is.null(group)) sdata[[group]] <- factor(sgroup, levels(data[[group]]))
    drows <- list()
    for (var in variables) {
      type <- vapply(subjects, function(s) {
        i <- which(sid == s)
        obs <- visits %in% vis[i[!is.na(data[[var]][i])]]
        dropout_type(obs)
      }, character(1))
      for (cell in descriptive_cells(sdata, group, NULL, overall)) {
        for (k in c("complete", "monotone", "intermittent", "all_missing")) {
          row <- vrows[NA_integer_, , drop = FALSE]
          row$type <- "dropout"
          row$variable <- var
          row$group <- cell$group
          row$pattern <- k
          row$n <- sum(type[cell$rows] == k)
          row$pct_missing <- NA_real_
          drows[[length(drows) + 1]] <- row
        }
      }
    }
    out <- rbind(out, do.call(rbind, drows))
  }
  rownames(out) <- NULL
  out
}

run_missingness_summary <- function(data, roles, args) {
  out <- missingness_summary_table(data, roles$variable, roles$group, roles$subject_id, roles$visit, isTRUE(args$overall))
  list(outputs = out, n_model = nrow(data))
}

script_missingness_summary <- function(ctx) {
  r <- ctx$roles
  list(helpers = c("descriptive_cells", "missingness_patterns", "dropout_type", "missingness_summary_table"),
       code = script_fill(r"---(
result <- missingness_summary_table(data, {{variable}}, group = {{group}}, subject_id = {{subject_id}},
                                    visit = {{visit}}, overall = {{overall}}))---",
         list(variable = script_lit(r$variable), group = script_lit(r$group), subject_id = script_lit(r$subject_id),
              visit = script_lit(r$visit), overall = script_lit(isTRUE(ctx$args$overall)))))
}

register_tool("missing_data.missingness_summary", run_missingness_summary,
              calls = list("mice::md.pattern" = "is.data.frame(variable)"),
              script = script_missingness_summary)
