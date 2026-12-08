# survival.km_median: implementation of toolkits/survival/km_median.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows the model used>);
# run_request() in common.R checks n_model against n_used.

run_km_median <- function(data, roles, args) {
  fit <- km_fit(data, roles, args)
  tab <- table_rows(summary(fit)$table)
  cn <- colnames(tab)
  out <- data.frame(
    group = rownames(tab),
    n_subjects = as.integer(tab[, "n.start"]),
    events = as.integer(tab[, "events"]),
    median = unname(tab[, "median"]),
    lcl = unname(tab[, grep("LCL$", cn)]),
    ucl = unname(tab[, grep("UCL$", cn)]),
    stringsAsFactors = FALSE
  )
  list(outputs = out, n_model = sum(tab[, "n.start"]))
}

# Exported-script lines (see script.R); must compute what run_km_median does.
script_km_median <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  list(helpers = c("strata_labels", "table_rows"), code = script_fill(r"---(
fit <- survfit({{formula}}, data = data, conf.int = {{conf_level}}, conf.type = {{conf_type}})
tab <- table_rows(summary(fit)$table)
cn <- colnames(tab)
result <- data.frame(
  group = rownames(tab),
  n_subjects = as.integer(tab[, "n.start"]),
  events = as.integer(tab[, "events"]),
  median = unname(tab[, "median"]),
  lcl = unname(tab[, grep("LCL$", cn)]),
  ucl = unname(tab[, grep("UCL$", cn)]),
  stringsAsFactors = FALSE
))---", list(
    formula = script_formula(surv_lhs(r), if (!is.null(r$group)) bt(r$group) else character()),
    conf_level = script_lit(a$conf_level), conf_type = script_lit(a$conf_type))))
}

register_tool("survival.km_median", run_km_median, calls = "survival::survfit", script = script_km_median)
