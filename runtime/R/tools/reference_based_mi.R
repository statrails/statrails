# missing_data.reference_based_mi: implementation of
# toolkits/missing_data/reference_based_mi.yaml. Treatment difference at a
# target visit when the outcome after dropout is imputed under a
# reference-based assumption (J2R, CR, CIR) or MAR, with rbmi. The analysis of
# each imputed dataset is continuous.ancova_adjusted_mean_difference (the
# owner tool), called through run_subtool as rbmi's analysis function.
#
# run_request has already expanded the data to the full subject x visit grid
# (card data_roles.complete_visit_grid), so absent visits are missing outcomes.
# Returns list(outputs, n_model).

ANCOVA_ID <- "continuous.ancova_adjusted_mean_difference"

rbmi_target_visit <- function(data, visit, target) {
  lv <- levels(data[[visit]])
  if (is.null(target)) return(lv[length(lv)])
  target <- as.character(target)
  if (!(target %in% lv)) {
    stop_runtime("invalid_arguments", sprintf("target_visit '%s' is not a level of %s (levels: %s).",
                                              target, visit, paste(lv, collapse = ", ")))
  }
  target
}

rbmi_reference <- function(data, group, reference) {
  lv <- levels(data[[group]])
  if (is.null(reference)) return(lv[1])
  reference <- as.character(reference)
  if (!(reference %in% lv)) {
    stop_runtime("invalid_arguments", sprintf("reference '%s' is not a level of %s (levels: %s).",
                                              reference, group, paste(lv, collapse = ", ")))
  }
  reference
}

# The analysis function rbmi::analyse calls on each imputed dataset: the owner
# tool at the target visit. `delta` (tipping_point) is applied by rbmi first.
rbmi_owner_fun <- function(roles, reference, target, conf_level) {
  force(roles); force(reference); force(target); force(conf_level)
  function(data, ...) {
    d <- data[as.character(data[[roles$visit]]) == target, , drop = FALSE]
    d[[roles$visit]] <- NULL
    out <- run_subtool(ANCOVA_ID, d, list(outcome = roles$outcome, group = roles$group, covariate = roles$covariate),
                       list(reference = reference, conf_level = conf_level))$outputs
    rbmi_ancova_pars(out, reference)
  }
}

run_reference_based_mi <- function(data, roles, args) {
  reference <- rbmi_reference(data, roles$group, args$reference)
  target <- rbmi_target_visit(data, roles$visit, args$target_visit)
  other <- setdiff(levels(data[[roles$group]]), reference)
  im <- rbmi_impute(data, roles$outcome, roles$group, roles$subject_id, roles$visit, unlist(roles$covariate),
                    reference, args$strategy, args$method, args$n_samples, args$seed, args$covariance)
  an <- rbmi::analyse(im$imputations, fun = rbmi_owner_fun(roles, reference, target, args$conf_level), ncores = 1)
  pooled <- rbmi::pool(an, conf.level = args$conf_level)
  out <- rbmi_rows(pooled, reference, other, target)
  out$strategy <- args$strategy
  out$method <- args$method
  out$n_subjects <- nlevels(im$data[[roles$subject_id]])
  out$n_ice <- nrow(im$ice)
  list(outputs = out, n_model = nrow(data))
}

script_reference_based_mi <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  # The owner tool's lines, as run on one imputed dataset at the target visit.
  sub_roles <- list(outcome = r$outcome, group = r$group, covariate = r$covariate)
  data_lvls <- ctx$levels
  reference <- a$reference %||% data_lvls[[r$group]][1]
  target <- if (is.null(a$target_visit)) utils::tail(data_lvls[[r$visit]], 1) else as.character(a$target_visit)
  sub <- script_subtool(ANCOVA_ID, ctx, sub_roles, list(reference = reference, conf_level = a$conf_level), "refuse")
  sub_code <- paste0("    ", unlist(strsplit(sub$code, "\n", fixed = TRUE)))
  code <- c(
    "# Full subject x visit grid: absent visits become missing outcomes.",
    sprintf("data <- expand_visit_grid(data, %s, %s, %s)", script_lit(r$outcome), script_lit(r$subject_id), script_lit(r$visit)),
    sprintf("im <- rbmi_impute(data, %s, %s, %s, %s, %s, reference = %s, strategy = %s,",
            script_lit(r$outcome), script_lit(r$group), script_lit(r$subject_id), script_lit(r$visit),
            script_lit(unlist(r$covariate)), script_lit(reference), script_lit(a$strategy)),
    sprintf("                  method = %s, n_samples = %s, seed = %s, covariance = %s)",
            script_lit(a$method), script_lit(as.integer(a$n_samples)), script_lit(as.integer(a$seed)), script_lit(a$covariance)),
    "# The analysis of each imputed dataset: the ANCOVA at the target visit.",
    "owner_fun <- function(data, ...) {",
    sprintf("  data <- data[as.character(data[[%s]]) == %s, , drop = FALSE]", script_lit(r$visit), script_lit(target)),
    sprintf("  data[[%s]] <- NULL", script_lit(r$visit)),
    "  out <- (",
    sub_code,
    "  )",
    sprintf("  rbmi_ancova_pars(out, %s)", script_lit(reference)),
    "}",
    "an <- rbmi::analyse(im$imputations, fun = owner_fun, ncores = 1)",
    sprintf("pooled <- rbmi::pool(an, conf.level = %s)", script_lit(a$conf_level)),
    sprintf("result <- rbmi_rows(pooled, %s, %s, %s)", script_lit(reference),
            script_lit(setdiff(data_lvls[[r$group]], reference)), script_lit(target)),
    "# The run's extra columns, in its order.",
    sprintf("result$strategy <- %s", script_lit(a$strategy)),
    sprintf("result$method <- %s", script_lit(a$method)),
    sprintf("result$n_subjects <- nlevels(im$data[[%s]])", script_lit(r$subject_id)),
    "result$n_ice <- nrow(im$ice)"
  )
  list(helpers = c("expand_visit_grid", "rbmi_ice", "rbmi_impute", "rbmi_ancova_pars", "rbmi_rows", sub$helpers),
       code = paste(code, collapse = "\n"))
}

register_tool("missing_data.reference_based_mi", run_reference_based_mi,
              calls = c("rbmi::draws", "rbmi::impute", "rbmi::analyse", "rbmi::pool"),
              script = script_reference_based_mi, subtools = ANCOVA_ID)
