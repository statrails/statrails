# survival.ph_check: implementation of toolkits/survival/ph_check.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows the model used>);
# run_request() in common.R checks n_model against n_used.

run_ph_check <- function(data, roles, args) {
  data <- relevel_reference(data, roles$exposure, args$reference)
  fit <- cox_fit(data, roles, args, bt(c(roles$exposure, roles$covariate)))
  tab <- cox.zph(fit, transform = args$transform)$table
  out <- data.frame(term = gsub("`", "", rownames(tab)), chisq = unname(tab[, "chisq"]),
                    df = as.integer(tab[, "df"]), p_value = unname(tab[, "p"]),
                    stringsAsFactors = FALSE)
  list(outputs = out, n_model = fit$n)
}

register_tool("survival.ph_check", run_ph_check, calls = c("survival::coxph", "survival::cox.zph"))
