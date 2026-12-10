# descriptive.correlation: implementation of toolkits/descriptive/correlation.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows passed>).

# One row per pair of variables (in binding order) x group level (or "Overall"
# when ungrouped). Plain R only, so exported scripts inline it.
correlation_table <- function(data, variables, group = NULL, method = "pearson", conf_level = 0.95, exact = NULL) {
  cells <- if (is.null(group)) {
    list(list(group = "Overall", rows = seq_len(nrow(data))))
  } else {
    lapply(levels(data[[group]]), function(g) list(group = g, rows = which(as.character(data[[group]]) == g)))
  }
  pairs <- utils::combn(variables, 2, simplify = FALSE)
  rows <- list()
  for (p in pairs) {
    for (cell in cells) {
      x <- data[[p[1]]][cell$rows]
      y <- data[[p[2]]][cell$rows]
      fit <- stats::cor.test(x, y, method = method, conf.level = conf_level, exact = exact)
      rows[[length(rows) + 1]] <- data.frame(
        variable1 = p[1], variable2 = p[2], group = cell$group, method = method,
        estimate = unname(fit$estimate),
        lcl = if (!is.null(fit$conf.int)) fit$conf.int[1] else NA_real_,
        ucl = if (!is.null(fit$conf.int)) fit$conf.int[2] else NA_real_,
        statistic = unname(fit$statistic), p_value = fit$p.value, n = length(x),
        test = fit$method, stringsAsFactors = FALSE
      )
    }
  }
  out <- do.call(rbind, rows)
  rownames(out) <- NULL
  out
}

run_correlation <- function(data, roles, args) {
  out <- correlation_table(data, roles$variable, roles$group, args$method, args$conf_level, args$exact)
  list(outputs = out, n_model = nrow(data))
}

script_correlation <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  list(helpers = "correlation_table", code = script_fill(r"---(
result <- correlation_table(data, {{variable}}, group = {{group}}, method = {{method}},
                            conf_level = {{conf_level}}, exact = {{exact}}))---",
    list(variable = script_lit(r$variable), group = script_lit(r$group), method = script_lit(a$method),
         conf_level = script_lit(a$conf_level), exact = script_lit(a$exact))))
}

register_tool("descriptive.correlation", run_correlation, calls = "stats::cor.test", script = script_correlation)
