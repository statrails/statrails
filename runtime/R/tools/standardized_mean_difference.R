# descriptive.standardized_mean_difference: implementation of
# toolkits/descriptive/standardized_mean_difference.yaml.
# Covariate balance: the SMD of each variable between each group level and
# the reference level. Missing values in `variable` columns may be present
# (na_action = available_case): each variable uses its own non-missing rows.

# TRUE for a numeric or logical vector whose non-missing values are all 0/1:
# summarized and compared as a two-level categorical variable. Plain R only.
smd_is_binary <- function(x) {
  (is.logical(x) || is.numeric(x)) && all(x[!is.na(x)] %in% c(0, 1))
}

# The variables compared with Austin's continuous formula (traced stats::var).
smd_any_numeric <- function(variable) {
  cols <- if (is.data.frame(variable)) as.list(variable) else list(variable)
  any(vapply(cols, function(x) is.numeric(x) && !smd_is_binary(x), logical(1)))
}

# The variables compared with smd::smd (factors and 0/1 variables).
smd_any_categorical <- function(variable) {
  cols <- if (is.data.frame(variable)) as.list(variable) else list(variable)
  any(vapply(cols, function(x) !is.numeric(x) || smd_is_binary(x), logical(1)))
}

# One SMD, `other` minus `ref` (x and g already restricted to the two groups,
# no missing values).
# Numeric x: Austin (2009), (mean_other - mean_ref) / sqrt((s2_other + s2_ref) / 2)
#   with sample variances (n - 1). smd::smd divides by n instead, so it is not used here.
# Factor or 0/1 x: Yang & Dalton (2012) via smd::smd, which uses the multinomial
#   (binomial) covariance p(1 - p). Two levels: signed, as the second level's
#   proportion other minus ref (Austin's binary formula). More levels: the
#   Mahalanobis distance, which has no sign.
smd_value <- function(x, g, other, ref) {
  in_o <- g == other
  in_r <- g == ref
  if (is.numeric(x) && !smd_is_binary(x)) {
    if (sum(in_o) < 2 || sum(in_r) < 2) return(NA_real_)
    return((mean(x[in_o]) - mean(x[in_r])) / sqrt((stats::var(x[in_o]) + stats::var(x[in_r])) / 2))
  }
  xf <- if (is.factor(x)) droplevels(x) else factor(as.integer(x), c(0L, 1L))
  if (nlevels(xf) < 2) return(0)
  gf <- factor(as.character(g), c(ref, other))
  s <- abs(smd::smd(xf, gf, gref = 1L)$estimate)
  if (nlevels(xf) == 2) {
    second <- levels(xf)[2]
    s <- s * sign(mean(xf[in_o] == second) - mean(xf[in_r] == second))
  }
  s
}

# One row per variable x non-reference group level. Plain R only.
smd_table <- function(data, variables, group, reference = NULL) {
  lv <- levels(droplevels(as.factor(data[[group]])))
  ref <- if (is.null(reference)) lv[1] else as.character(reference)
  rows <- list()
  for (var in variables) {
    x <- data[[var]]
    keep <- !is.na(x)
    xk <- x[keep]
    gk <- as.character(data[[group]][keep])
    type <- if (is.numeric(x) && !smd_is_binary(x)) "continuous" else "categorical"
    for (other in setdiff(lv, ref)) {
      sel <- gk %in% c(ref, other)
      rows[[length(rows) + 1]] <- data.frame(
        variable = var, type = type, group = other, reference = ref,
        n_group = sum(gk == other), n_reference = sum(gk == ref),
        smd = smd_value(xk[sel], gk[sel], other, ref), stringsAsFactors = FALSE)
    }
  }
  out <- do.call(rbind, rows)
  rownames(out) <- NULL
  out
}

run_standardized_mean_difference <- function(data, roles, args) {
  if (!is.null(args$reference) && !(args$reference %in% levels(as.factor(data[[roles$group]])))) {
    stop_runtime("invalid_arguments", sprintf("Argument 'reference': '%s' is not a level of group column '%s' (levels: %s).",
                                              args$reference, roles$group, toString(levels(as.factor(data[[roles$group]])))))
  }
  out <- smd_table(data, roles$variable, roles$group, args$reference)
  list(outputs = out, n_model = nrow(data))
}

script_standardized_mean_difference <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  list(helpers = c("smd_is_binary", "smd_value", "smd_table"), code = script_fill(r"---(
result <- smd_table(data, {{variable}}, {{group}}, reference = {{reference}}))---",
    list(variable = script_lit(r$variable), group = script_lit(r$group), reference = script_lit(a$reference))))
}

register_tool("descriptive.standardized_mean_difference", run_standardized_mean_difference,
              calls = list("stats::var" = "smd_any_numeric(variable)", "smd::smd" = "smd_any_categorical(variable)"),
              script = script_standardized_mean_difference)
