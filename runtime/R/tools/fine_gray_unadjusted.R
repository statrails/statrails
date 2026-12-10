# survival.fine_gray_unadjusted: implementation of toolkits/survival/fine_gray_unadjusted.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows the model used>);
# run_request() in common.R checks n_model against n_used.

run_fine_gray_unadjusted <- function(data, roles, args) {
  data <- relevel_reference(data, roles$exposure, args$reference)
  # .row_id rides along on the right-hand side so the expanded data can be
  # traced back to subjects; it is not in the Cox model below.
  data$.row_id <- seq_len(nrow(data))
  fg <- finegray(make_formula(surv_lhs(roles), c(bt(roles$exposure), ".row_id")), data = data, etype = args$cause)
  fit <- coxph(make_formula("Surv(fgstart, fgstop, fgstatus)", bt(roles$exposure)),
               weights = fgwt, data = fg)
  s <- summary(fit, conf.int = args$conf_level)
  co <- s$coefficients
  ci <- s$conf.int
  z <- unname(co[, "z"])
  out <- data.frame(
    term = rownames(co),
    shr = unname(co[, "exp(coef)"]),
    lcl = unname(ci[, grep("^lower", colnames(ci))]),
    ucl = unname(ci[, grep("^upper", colnames(ci))]),
    coef = unname(co[, "coef"]),
    robust_se = unname(co[, "robust se"]),
    z = z,
    p_value = one_sided_p(z, args$alternative),
    n_subjects = nrow(data),
    events = as.integer(sum(as.character(data[[roles$event_type]]) == args$cause)),
    stringsAsFactors = FALSE
  )
  # fit$n counts the expanded rows; the subjects used are those in `data`.
  list(outputs = out, n_model = length(unique(fg$.row_id[fg$fgwt > 0])))
}

# Exported-script lines (see script.R); must compute what run_fine_gray_unadjusted does.
script_fine_gray_unadjusted <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  list(helpers = "one_sided_p", code = c(script_relevel(ctx, r$exposure, a$reference), script_fill(r"---(
# finegray() expands the data with weights; .row_id traces rows back to subjects.
data$.row_id <- seq_len(nrow(data))
fg <- finegray({{fg_formula}}, data = data, etype = {{cause}})
fit <- coxph({{cox_formula}}, weights = fgwt, data = fg)
s <- summary(fit, conf.int = {{conf_level}})
co <- s$coefficients
ci <- s$conf.int
z <- unname(co[, "z"])
result <- data.frame(
  term = rownames(co),
  shr = unname(co[, "exp(coef)"]),
  lcl = unname(ci[, grep("^lower", colnames(ci))]),
  ucl = unname(ci[, grep("^upper", colnames(ci))]),
  coef = unname(co[, "coef"]),
  robust_se = unname(co[, "robust se"]),
  z = z,
  p_value = one_sided_p(z, {{alternative}}),
  n_subjects = nrow(data),
  events = as.integer(sum(as.character(data[[{{event_type}}]]) == {{cause}})),
  stringsAsFactors = FALSE
))---", list(
    fg_formula = script_formula(surv_lhs(r), c(bt(r$exposure), ".row_id")), cause = script_lit(a$cause),
    cox_formula = script_formula("Surv(fgstart, fgstop, fgstatus)", bt(r$exposure)),
    conf_level = script_lit(a$conf_level), alternative = script_lit(a$alternative),
    event_type = script_lit(r$event_type)))))
}

register_tool("survival.fine_gray_unadjusted", run_fine_gray_unadjusted,
              calls = c("survival::finegray", "survival::coxph"), script = script_fine_gray_unadjusted)
