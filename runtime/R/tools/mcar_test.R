# missing_data.mcar_test: implementation of toolkits/missing_data/mcar_test.yaml.
# Little's (1988) test of missing completely at random for numeric variables.
# The ML mean and covariance under multivariate normality come from an EM
# algorithm written here in base R; Little's statistic is
#   d2 = sum_j n_j (ybar_j - mu_j)' Sigma_j^-1 (ybar_j - mu_j)
# over the missing-data patterns j (observed variables of pattern j only), with
# Sigma = n / (n - 1) * the ML covariance (Little 1988; Li 2013, Stata mcartest),
# chi-square with sum_j p_j - p df. Rows with every variable missing carry no
# information and are left out (n_all_missing). Plain R, so exported scripts
# inline these helpers.

# EM for the mean and covariance of a multivariate normal with missing values.
# Stops when the largest change in a mean or covariance entry, relative to the
# largest absolute entry, is below `tol`. Returns list(mu, sigma, iterations, converged).
mcar_em <- function(Y, tol = 1e-10, max_iter = 10000L) {
  n <- nrow(Y)
  p <- ncol(Y)
  R <- !is.na(Y)
  mu <- colMeans(Y, na.rm = TRUE)
  S <- diag(apply(Y, 2, stats::var, na.rm = TRUE), p)
  pats <- unique(R)
  key <- apply(R, 1, paste, collapse = "")
  pkey <- apply(pats, 1, paste, collapse = "")
  converged <- FALSE
  for (it in seq_len(max_iter)) {
    T1 <- numeric(p)
    T2 <- matrix(0, p, p)
    for (k in seq_len(nrow(pats))) {
      o <- pats[k, ]
      m <- !o
      idx <- which(key == pkey[k])
      Yk <- Y[idx, , drop = FALSE]
      C <- matrix(0, p, p)
      if (any(m)) {
        B <- S[m, o, drop = FALSE] %*% solve(S[o, o, drop = FALSE])
        Yk[, m] <- matrix(mu[m], length(idx), sum(m), byrow = TRUE) +
          sweep(Yk[, o, drop = FALSE], 2, mu[o]) %*% t(B)
        C[m, m] <- S[m, m, drop = FALSE] - B %*% S[o, m, drop = FALSE]
      }
      T1 <- T1 + colSums(Yk)
      T2 <- T2 + crossprod(Yk) + length(idx) * C
    }
    mu_new <- T1 / n
    S_new <- T2 / n - tcrossprod(mu_new)
    change <- max(abs(mu_new - mu), abs(S_new - S)) / max(abs(mu_new), abs(S_new))
    mu <- mu_new
    S <- S_new
    if (change < tol) {
      converged <- TRUE
      break
    }
  }
  names(mu) <- colnames(Y)
  dimnames(S) <- list(colnames(Y), colnames(Y))
  list(mu = mu, sigma = S, iterations = it, converged = converged)
}

# Little's test on data[variables] -> one-row data.frame.
mcar_test_table <- function(data, variables, tol = 1e-10, max_iter = 10000L) {
  Y <- as.matrix(data[variables])
  storage.mode(Y) <- "double"
  any_obs <- rowSums(!is.na(Y)) > 0
  Y <- Y[any_obs, , drop = FALSE]
  n <- nrow(Y)
  p <- ncol(Y)
  em <- mcar_em(Y, tol, max_iter)
  St <- em$sigma * n / (n - 1)
  R <- !is.na(Y)
  key <- apply(R, 1, paste, collapse = "")
  d2 <- 0
  df <- -p
  for (k in unique(key)) {
    idx <- which(key == k)
    o <- R[idx[1], ]
    dv <- colMeans(Y[idx, o, drop = FALSE]) - em$mu[o]
    d2 <- d2 + length(idx) * drop(t(dv) %*% solve(St[o, o, drop = FALSE], dv))
    df <- df + sum(o)
  }
  data.frame(chi_square = d2, df = as.integer(df), p_value = stats::pchisq(d2, df, lower.tail = FALSE),
             n = n, n_patterns = length(unique(key)), n_all_missing = sum(!any_obs),
             em_iterations = as.integer(em$iterations), em_converged = em$converged)
}

run_mcar_test <- function(data, roles, args) {
  if (args$max_iter < 1) stop_runtime("invalid_arguments", "Argument 'max_iter' must be at least 1.")
  out <- mcar_test_table(data, roles$variable, args$tol, as.integer(args$max_iter))
  if (!isTRUE(out$em_converged)) {
    stop_runtime("not_converged", sprintf(
      "The EM algorithm did not converge in %d iterations (tol %g); raise max_iter or tol.", args$max_iter, args$tol),
      status = "error")
  }
  list(outputs = out, n_model = nrow(data))
}

script_mcar_test <- function(ctx) {
  list(helpers = c("mcar_em", "mcar_test_table"), code = script_fill(r"---(
result <- mcar_test_table(data, {{variable}}, tol = {{tol}}, max_iter = {{max_iter}}))---",
    list(variable = script_lit(ctx$roles$variable), tol = script_lit(ctx$args$tol),
         max_iter = script_lit(as.integer(ctx$args$max_iter)))))
}

register_tool("missing_data.mcar_test", run_mcar_test, calls = c("stats::pchisq"), script = script_mcar_test)
