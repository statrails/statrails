# categorical.logistic_or_adjusted: implementation of toolkits/categorical/logistic_or_adjusted.yaml.
# Conditional (covariate-adjusted) odds ratios from a logistic regression;
# Firth's penalized likelihood with firth = true.

logistic_or_adjusted_core <- function(data, roles, args) {
  d <- cat_logit_data(data, roles, args)
  f <- cat_logit_formula(roles)
  X <- stats::model.matrix(f, d)
  level <- args$conf_level
  if (isTRUE(args$firth)) {
    fit <- logistf::logistf(f, data = d, alpha = 1 - level, pl = args$ci == "profile")
    coef <- stats::coef(fit)[-1]
    se <- sqrt(diag(fit$var))[-1]
    lcl <- fit$ci.lower[-1]; ucl <- fit$ci.upper[-1]
    p <- fit$prob[-1]
  } else {
    fit <- stats::glm(f, family = stats::binomial(), data = d)
    coef <- stats::coef(fit)[-1]
    se <- sqrt(diag(stats::vcov(fit)))[-1]
    ci <- if (args$ci == "profile") suppressMessages(stats::confint(fit, level = level)) else stats::confint.default(fit, level = level)
    lcl <- ci[-1, 1]; ucl <- ci[-1, 2]
    p <- 2 * stats::pnorm(-abs(coef / se))
  }
  data.frame(term = names(coef), is_exposure = cat_term_is(X, f, roles$exposure),
             or = exp(unname(coef)), lcl = exp(unname(lcl)), ucl = exp(unname(ucl)),
             coef = unname(coef), se = unname(se), p_value = unname(p),
             n_total = nrow(d), events = as.integer(sum(d$.outcome_event)),
             method = if (isTRUE(args$firth)) "firth" else "ml", ci = args$ci, stringsAsFactors = FALSE)
}

run_logistic_or_adjusted <- function(data, roles, args) {
  data <- relevel_reference(data, roles$exposure, args$reference)
  list(outputs = logistic_or_adjusted_core(data, roles, args), n_model = nrow(data))
}

register_tool(
  "categorical.logistic_or_adjusted", run_logistic_or_adjusted,
  calls = list("stats::glm" = "!isTRUE(firth)", "logistf::logistf" = "isTRUE(firth)"),
  script = function(ctx) {
    cat_script("logistic_or_adjusted_core",
               c("%||%", "outcome_event", "cat_logit_data", "cat_logit_formula", "cat_term_is"),
               relevel = "exposure")(ctx)
  }
)
