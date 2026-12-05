# Helpers shared by the survival toolkit's tool functions.

km_fit <- function(data, roles, args, conf = TRUE) {
  rhs <- if (!is.null(roles$group)) bt(roles$group) else character()
  f <- make_formula(surv_lhs(roles), rhs)
  if (conf) {
    survfit(f, data = data, conf.int = args$conf_level, conf.type = args$conf_type)
  } else {
    survfit(f, data = data)
  }
}

table_rows <- function(tab) {
  if (is.null(dim(tab))) {
    tab <- matrix(tab, nrow = 1, dimnames = list("overall", names(tab)))
  } else {
    rownames(tab) <- strata_labels(rownames(tab))
  }
  tab
}

cox_fit <- function(data, roles, args, rhs, lhs = surv_lhs(roles)) {
  # model/x = TRUE so cox.zph() does not re-evaluate `data` from the call.
  coxph(make_formula(lhs, c(rhs, strata_term(roles))), data = data, ties = args$ties,
        model = TRUE, x = TRUE)
}

cox_table <- function(fit, conf_level) {
  s <- summary(fit, conf.int = conf_level)
  co <- s$coefficients
  ci <- s$conf.int
  data.frame(
    term = rownames(co),
    hr = unname(co[, "exp(coef)"]),
    lcl = unname(ci[, grep("^lower", colnames(ci))]),
    ucl = unname(ci[, grep("^upper", colnames(ci))]),
    coef = unname(co[, "coef"]),
    se = unname(co[, "se(coef)"]),
    z = unname(co[, "z"]),
    stringsAsFactors = FALSE
  )
}

# Coefficient rows belonging to the model term for column `col`.
term_rows <- function(fit, col) {
  idx <- fit$assign[[bt(col)]] %||% fit$assign[[col]]
  seq_along(stats::coef(fit)) %in% idx
}
