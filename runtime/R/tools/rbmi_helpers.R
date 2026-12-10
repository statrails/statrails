# Helpers shared by missing_data.reference_based_mi and missing_data.tipping_point
# (TK5). Plain R plus rbmi, so exported scripts inline them.

# Adds the subject x visit rows absent from `data`, with a missing outcome and
# the subject's group and covariates copied from its first row. Rows are
# returned in subject (first appearance) x visit order. The caller has checked
# that subject x visit is unique and that group / covariates are constant
# within subject.
expand_visit_grid <- function(data, outcome, subject_id, visit) {
  subj <- unique(as.character(data[[subject_id]]))
  vis <- levels(data[[visit]])
  key <- paste(as.character(data[[subject_id]]), as.character(data[[visit]]), sep = "\r")
  grid <- data.frame(s = rep(subj, each = length(vis)), v = rep(vis, length(subj)), stringsAsFactors = FALSE)
  miss <- grid[!(paste(grid$s, grid$v, sep = "\r") %in% key), , drop = FALSE]
  if (nrow(miss)) {
    add <- data[match(miss$s, as.character(data[[subject_id]])), , drop = FALSE]
    add[[visit]] <- factor(miss$v, vis)
    add[[outcome]] <- NA
    data <- rbind(data, add)
  }
  data <- data[order(match(as.character(data[[subject_id]]), subj), as.integer(data[[visit]])), , drop = FALSE]
  rownames(data) <- NULL
  data
}

# The intercurrent events: for each subject whose outcome is missing at the
# last visit, the visit after its last observed outcome (the first visit when
# none is observed), with `strategy`. Earlier (intermittent) gaps are left to
# rbmi's MAR imputation. `data` is the expanded grid.
rbmi_ice <- function(data, outcome, subject_id, visit, strategy) {
  rows <- lapply(split(seq_len(nrow(data)), factor(as.character(data[[subject_id]]), unique(as.character(data[[subject_id]])))), function(i) {
    i <- i[order(as.integer(data[[visit]][i]))]
    obs <- !is.na(data[[outcome]][i])
    if (obs[length(obs)]) return(NULL)
    last <- if (any(obs)) max(which(obs)) else 0L
    data.frame(s = as.character(data[[subject_id]][i[1]]), v = as.character(data[[visit]][i[last + 1L]]),
               stringsAsFactors = FALSE)
  })
  ice <- do.call(rbind, rows)
  if (is.null(ice)) ice <- data.frame(s = character(), v = character(), stringsAsFactors = FALSE)
  out <- data.frame(factor(ice$s, levels(data[[subject_id]])), factor(ice$v, levels(data[[visit]])),
                    rep(strategy, nrow(ice)), stringsAsFactors = FALSE)
  names(out) <- c(subject_id, visit, "strategy")
  out
}

# draws + impute: the imputation model is outcome ~ group * visit +
# covariate * visit (MMRM, `covariance` structure); every arm's reference for
# J2R / CR / CIR is `reference`. method: "condmean_jackknife" or "approxbayes".
rbmi_impute <- function(data, outcome, group, subject_id, visit, covariates, reference, strategy,
                        method = "condmean_jackknife", n_samples = 20L, seed = 20261210L, covariance = "us") {
  data[[subject_id]] <- factor(as.character(data[[subject_id]]), unique(as.character(data[[subject_id]])))
  ice <- rbmi_ice(data, outcome, subject_id, visit, strategy)
  vars <- rbmi::set_vars(outcome = outcome, visit = visit, subjid = subject_id, group = group,
                         covariates = c(paste0(covariates, "*", visit), paste0(group, "*", visit)), strategy = "strategy")
  meth <- if (method == "approxbayes") {
    rbmi::method_approxbayes(covariance = covariance, n_samples = as.integer(n_samples))
  } else {
    rbmi::method_condmean(covariance = covariance, type = "jackknife")
  }
  set.seed(seed)
  dr <- rbmi::draws(data = data, data_ice = ice, vars = vars, method = meth, quiet = TRUE)
  refs <- stats::setNames(rep(reference, nlevels(data[[group]])), levels(data[[group]]))
  list(imputations = rbmi::impute(dr, references = refs), vars = vars, ice = ice, data = data)
}

# One ANCOVA result (the owner tool's outputs at the target visit) -> rbmi's
# analysis list: trt (the contrast), lsm_ref, lsm_alt with est, se, df.
rbmi_ancova_pars <- function(out, reference) {
  con <- out[out$type == "contrast", , drop = FALSE]
  ref <- out[out$type == "lsmean" & out$term == reference, , drop = FALSE]
  alt <- out[out$type == "lsmean" & out$term != reference, , drop = FALSE]
  p <- function(r) list(est = r$estimate[1], se = r$se[1], df = r$df[1])
  list(trt = p(con), lsm_ref = p(ref), lsm_alt = p(alt))
}

# Pooled rbmi results -> the output rows (lsmean reference, lsmean other arm,
# contrast) at the target visit.
rbmi_rows <- function(pooled, reference, other, target_visit) {
  pr <- as.data.frame(pooled)
  get <- function(name, col) pr[[col]][pr$parameter == name]
  out <- data.frame(type = c("lsmean", "lsmean", "contrast"),
                    term = c(reference, other, sprintf("%s - %s", other, reference)),
                    visit = target_visit, stringsAsFactors = FALSE)
  pars <- c("lsm_ref", "lsm_alt", "trt")
  out$estimate <- vapply(pars, get, numeric(1), col = "est")
  out$se <- vapply(pars, get, numeric(1), col = "se")
  out$lcl <- vapply(pars, get, numeric(1), col = "lci")
  out$ucl <- vapply(pars, get, numeric(1), col = "uci")
  out$p_value <- c(NA_real_, NA_real_, get("trt", "pval"))
  rownames(out) <- NULL
  out
}
