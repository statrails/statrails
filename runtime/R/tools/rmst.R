# survival.rmst: implementation of toolkits/survival/rmst.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows the model used>);
# run_request() in common.R checks n_model against n_used.

run_rmst <- function(data, roles, args) {
  fit <- km_fit(data, roles, args, conf = FALSE)
  tab <- table_rows(summary(fit, rmean = args$tau)$table)
  q <- stats::qnorm(1 - (1 - args$conf_level) / 2)
  rm <- unname(tab[, "rmean"])
  se <- unname(tab[, "se(rmean)"])
  out <- data.frame(group = rownames(tab), tau = args$tau, rmst = rm, se = se,
                    lcl = rm - q * se, ucl = rm + q * se, stringsAsFactors = FALSE)
  list(outputs = out, n_model = sum(fit$n))
}

# Exported-script lines (see script.R); must compute what run_rmst does.
script_rmst <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  list(helpers = c("strata_labels", "table_rows"), code = script_fill(r"---(
fit <- survfit({{formula}}, data = data)
tab <- table_rows(summary(fit, rmean = {{tau}})$table)
q <- stats::qnorm(1 - (1 - {{conf_level}}) / 2)
rm <- unname(tab[, "rmean"])
se <- unname(tab[, "se(rmean)"])
result <- data.frame(group = rownames(tab), tau = {{tau}}, rmst = rm, se = se,
                     lcl = rm - q * se, ucl = rm + q * se, stringsAsFactors = FALSE))---", list(
    formula = script_formula(surv_lhs(r), if (!is.null(r$group)) bt(r$group) else character()),
    tau = script_lit(a$tau), conf_level = script_lit(a$conf_level))))
}

register_tool("survival.rmst", run_rmst, calls = "survival::survfit", script = script_rmst)
