# continuous.mmrm_visit_difference: implementation of toolkits/continuous/mmrm_visit_difference.yaml.
# Returns list(outputs = <data.frame>, n_model = <rows the model used>).

# Prepare long data for mmrm: one row per (subject, visit), each subject in
# one group, visit levels without rows dropped (D10: e.g. after
# complete_case), subject as a factor.
mmrm_prepare <- function(data, subject, visit, group) {
  key <- paste(data[[subject]], data[[visit]], sep = "\r")
  if (anyDuplicated(key)) {
    i <- which(duplicated(key))[1]
    stop(sprintf("Subject '%s' has more than one row at visit '%s'; MMRM needs one row per subject and visit.",
                 as.character(data[[subject]][i]), as.character(data[[visit]][i])), call. = FALSE)
  }
  n_groups <- tapply(as.character(data[[group]]), as.character(data[[subject]]), function(g) length(unique(g)))
  if (any(n_groups > 1)) {
    stop(sprintf("Subject '%s' is in more than one %s group across visits; this MMRM compares groups of different subjects (each subject in one group).",
                 names(n_groups)[n_groups > 1][1], group), call. = FALSE)
  }
  data[[visit]] <- droplevels(data[[visit]])
  data[[subject]] <- factor(data[[subject]])
  data
}

# Per visit: an "lsmean" row per group, then a "contrast" row per non-reference
# group (level - reference).
mmrm_table <- function(fit, data, group, visit, conf_level) {
  em <- emmeans::emmeans(fit, specs = group, by = visit, data = data)
  ls <- as.data.frame(summary(em, level = conf_level))
  ct <- as.data.frame(summary(emmeans::contrast(em, method = "trt.vs.ctrl", ref = 1, adjust = "none"),
                              infer = c(TRUE, TRUE), level = conf_level))
  out <- rbind(
    data.frame(visit = as.character(ls[[visit]]), type = "lsmean", term = as.character(ls[[group]]),
               estimate = ls$emmean, se = ls$SE, df = ls$df, lcl = ls$lower.CL, ucl = ls$upper.CL,
               t = NA_real_, p_value = NA_real_, stringsAsFactors = FALSE),
    data.frame(visit = as.character(ct[[visit]]), type = "contrast", term = as.character(ct$contrast),
               estimate = ct$estimate, se = ct$SE, df = ct$df, lcl = ct$lower.CL, ucl = ct$upper.CL,
               t = ct$t.ratio, p_value = ct$p.value, stringsAsFactors = FALSE)
  )
  out[order(match(out$visit, levels(data[[visit]])), out$type == "contrast"), , drop = FALSE]
}

run_mmrm_visit_difference <- function(data, roles, args) {
  data <- relevel_reference(data, roles$group, args$reference)
  if (!is.factor(data[[roles$visit]])) {
    stop_runtime("invalid_roles", sprintf("visit column '%s' must be a factor whose level order is the time order.", roles$visit))
  }
  data <- tryCatch(mmrm_prepare(data, roles$subject_id, roles$visit, roles$group),
                   error = function(e) stop_runtime("invalid_data", conditionMessage(e)))
  f <- stats::as.formula(paste(
    bt(roles$outcome), "~", paste(c(paste(bt(roles$group), "*", bt(roles$visit)), if (length(roles$covariate)) bt(roles$covariate)), collapse = " + "),
    sprintf("+ %s(%s | %s)", args$cov_structure, bt(roles$visit), bt(roles$subject_id))), env = globalenv())
  method <- if (args$df_method == "kenward-roger") "Kenward-Roger" else "Satterthwaite"
  fit <- mmrm::mmrm(f, data = data, reml = TRUE, method = method)
  out <- mmrm_table(fit, data, roles$group, roles$visit, args$conf_level)
  out$cov_structure <- args$cov_structure
  out$df_method <- args$df_method
  out$n_subjects <- as.integer(mmrm::component(fit, "n_subjects"))
  out$n_obs <- as.integer(mmrm::component(fit, "n_obs"))
  list(outputs = out, n_model = mmrm::component(fit, "n_obs"))
}

# Exported-script lines (see script.R); must compute what the run does.
script_mmrm_visit_difference <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  rhs <- c(paste(bt(r$group), "*", bt(r$visit)), if (length(r$covariate)) bt(r$covariate),
           sprintf("%s(%s | %s)", a$cov_structure, bt(r$visit), bt(r$subject_id)))
  list(helpers = c("mmrm_prepare", "mmrm_table"),
       code = c(script_relevel(ctx, r$group, a$reference), script_fill(r"---(
# One row per subject and visit, one group per subject; drop visit levels with no rows (as the run does).
data <- mmrm_prepare(data, {{subject}}, {{visit}}, {{group}})
fit <- mmrm::mmrm({{formula}}, data = data, reml = TRUE, method = {{method}})
# Per visit: LS means per group, then each group minus the reference level.
result <- mmrm_table(fit, data, {{group}}, {{visit}}, {{conf_level}})
result$cov_structure <- {{cov_structure}}
result$df_method <- {{df_method}}
result$n_subjects <- as.integer(mmrm::component(fit, "n_subjects"))
result$n_obs <- as.integer(mmrm::component(fit, "n_obs")))---", list(
    subject = script_lit(r$subject_id), visit = script_lit(r$visit), group = script_lit(r$group),
    formula = script_formula(bt(r$outcome), rhs),
    method = script_lit(if (a$df_method == "kenward-roger") "Kenward-Roger" else "Satterthwaite"),
    conf_level = script_lit(a$conf_level), cov_structure = script_lit(a$cov_structure),
    df_method = script_lit(a$df_method)))))
}

register_tool("continuous.mmrm_visit_difference", run_mmrm_visit_difference,
              calls = c("mmrm::mmrm", "emmeans::emmeans", "emmeans::contrast"),
              script = script_mmrm_visit_difference)
