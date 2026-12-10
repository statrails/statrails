# categorical.rate_ci: implementation of toolkits/categorical/rate_ci.yaml.
# Event rate per unit of person-time with the exact (Garwood) Poisson
# interval, overall or per level of `group`.

rate_ci_core <- function(data, roles, args) {
  g <- if (is.null(roles$group)) factor(rep("overall", nrow(data))) else droplevels(data[[roles$group]])
  rows <- lapply(levels(g), function(l) {
    x <- sum(data[[roles$outcome]][g == l])
    t <- sum(data[[roles$person_time]][g == l])
    pt <- stats::poisson.test(x, T = t, conf.level = args$conf_level)
    data.frame(group = l, n_total = sum(g == l), events = x, person_time = t,
               rate = x / t * args$per, lcl = pt$conf.int[1] * args$per, ucl = pt$conf.int[2] * args$per,
               per = args$per, stringsAsFactors = FALSE)
  })
  do.call(rbind, rows)
}

run_rate_ci <- function(data, roles, args) {
  list(outputs = rate_ci_core(data, roles, args), n_model = nrow(data))
}

register_tool("categorical.rate_ci", run_rate_ci, calls = "stats::poisson.test",
              script = function(ctx) cat_script("rate_ci_core", character(), relevel = FALSE)(ctx))
