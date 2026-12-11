# missing_data.tipping_point: implementation of toolkits/missing_data/tipping_point.yaml.
# Delta-adjusted (tipping point) sensitivity analysis: one rbmi draws/impute
# (strategy MAR by default), then for each delta in delta_grid, rbmi::analyse
# with `delta` added to every imputed outcome of the delta_arm, analysed by
# continuous.ancova_adjusted_mean_difference at the target visit (run_subtool)
# and pooled. Rows: one contrast per delta, then a "tipping" row with the
# first delta (in grid order, away from 0) at which the contrast is no longer
# significant at 1 - conf_level. run_request has expanded the data to the full
# subject x visit grid (complete_visit_grid).

# The delta data frame for rbmi::analyse: `delta` on the missing (imputed)
# outcomes of `arm`, 0 elsewhere.
tipping_delta_frame <- function(imputations, group, arm, delta) {
  dt <- rbmi::delta_template(imputations)
  dt$delta <- ifelse(dt$is_missing & as.character(dt[[group]]) == arm, delta, 0)
  dt
}

# Per-delta contrast rows -> the tipping row: the first delta, ordered by
# distance from 0 (ties: grid order), whose p-value is >= alpha, given that
# the smallest |delta| is significant. NA delta when significance is never
# lost or not there to start with.
tipping_row <- function(rows, alpha) {
  ord <- order(abs(rows$delta), seq_len(nrow(rows)))
  r <- rows[ord, , drop = FALSE]
  sig <- r$p_value < alpha
  hit <- if (length(sig) && isTRUE(sig[1])) which(!sig)[1] else NA_integer_
  out <- r[1, , drop = FALSE]
  out[1, ] <- NA
  out$type <- "tipping"
  out$term <- r$term[1]
  out$visit <- r$visit[1]
  out$delta <- if (is.na(hit)) NA_real_ else r$delta[hit]
  out
}

tipping_table <- function(im, owner_fun, roles, reference, other, target, delta_arm, delta_grid, conf_level) {
  rows <- lapply(delta_grid, function(dv) {
    an <- rbmi::analyse(im$imputations, fun = owner_fun,
                        delta = tipping_delta_frame(im$imputations, roles$group, delta_arm, dv), ncores = 1)
    res <- rbmi_rows(rbmi::pool(an, conf.level = conf_level), reference, other, target)
    con <- res[res$type == "contrast", , drop = FALSE]
    cbind(con[, c("type", "term", "visit")], delta = dv, con[, c("estimate", "se", "lcl", "ucl", "p_value")])
  })
  out <- do.call(rbind, rows)
  out <- rbind(out, tipping_row(out, 1 - conf_level))
  rownames(out) <- NULL
  out
}

run_tipping_point <- function(data, roles, args) {
  reference <- rbmi_reference(data, roles$group, args$reference)
  target <- rbmi_target_visit(data, roles$visit, args$target_visit)
  other <- setdiff(levels(data[[roles$group]]), reference)
  delta_arm <- args$delta_arm %||% other
  if (!(delta_arm %in% levels(data[[roles$group]]))) {
    stop_runtime("invalid_arguments", sprintf("delta_arm '%s' is not a level of %s.", delta_arm, roles$group))
  }
  grid <- as.numeric(unlist(args$delta_grid))
  im <- rbmi_impute(data, roles$outcome, roles$group, roles$subject_id, roles$visit, unlist(roles$covariate),
                    reference, args$strategy, args$method, args$n_samples, args$seed, args$covariance)
  out <- tipping_table(im, rbmi_owner_fun(roles, reference, target, args$conf_level), roles, reference, other,
                       target, delta_arm, grid, args$conf_level)
  out$delta_arm <- delta_arm
  out$strategy <- args$strategy
  out$method <- args$method
  list(outputs = out, n_model = nrow(data))
}

script_tipping_point <- function(ctx) {
  r <- ctx$roles
  a <- ctx$args
  lv <- ctx$levels
  reference <- a$reference %||% lv[[r$group]][1]
  other <- setdiff(lv[[r$group]], reference)
  target <- if (is.null(a$target_visit)) utils::tail(lv[[r$visit]], 1) else as.character(a$target_visit)
  sub <- script_subtool(ANCOVA_ID, ctx, list(outcome = r$outcome, group = r$group, covariate = r$covariate),
                        list(reference = reference, conf_level = a$conf_level), "refuse")
  delta_arm <- a$delta_arm %||% other
  code <- c(
    "# Full subject x visit grid: absent visits become missing outcomes.",
    sprintf("data <- expand_visit_grid(data, %s, %s, %s)", script_lit(r$outcome), script_lit(r$subject_id), script_lit(r$visit)),
    sprintf("im <- rbmi_impute(data, %s, %s, %s, %s, %s, reference = %s, strategy = %s,",
            script_lit(r$outcome), script_lit(r$group), script_lit(r$subject_id), script_lit(r$visit),
            script_lit(unlist(r$covariate)), script_lit(reference), script_lit(a$strategy)),
    sprintf("                  method = %s, n_samples = %s, seed = %s, covariance = %s)",
            script_lit(a$method), script_lit(as.integer(a$n_samples)), script_lit(as.integer(a$seed)), script_lit(a$covariance)),
    "# The analysis of each imputed (and delta-shifted) dataset: the ANCOVA at the target visit.",
    "owner_fun <- function(data, ...) {",
    sprintf("  data <- data[as.character(data[[%s]]) == %s, , drop = FALSE]", script_lit(r$visit), script_lit(target)),
    sprintf("  data[[%s]] <- NULL", script_lit(r$visit)),
    "  out <- (",
    paste0("    ", unlist(strsplit(sub$code, "\n", fixed = TRUE))),
    "  )",
    sprintf("  rbmi_ancova_pars(out, %s)", script_lit(reference)),
    "}",
    sprintf("result <- tipping_table(im, owner_fun, list(group = %s), %s, %s, %s, %s, %s, %s)",
            script_lit(r$group), script_lit(reference), script_lit(other), script_lit(target),
            script_lit(delta_arm), script_lit(as.numeric(unlist(a$delta_grid))), script_lit(a$conf_level)),
    "# The run's extra columns, in its order.",
    sprintf("result$delta_arm <- %s", script_lit(delta_arm)),
    sprintf("result$strategy <- %s", script_lit(a$strategy)),
    sprintf("result$method <- %s", script_lit(a$method))
  )
  list(helpers = c("expand_visit_grid", "rbmi_ice", "rbmi_impute", "rbmi_ancova_pars", "rbmi_rows",
                   "tipping_delta_frame", "tipping_row", "tipping_table", sub$helpers),
       code = paste(code, collapse = "\n"))
}

register_tool("missing_data.tipping_point", run_tipping_point,
              calls = c("rbmi::draws", "rbmi::impute", "rbmi::delta_template", "rbmi::analyse", "rbmi::pool"),
              script = script_tipping_point, subtools = ANCOVA_ID)
