# Consistency checks for a retrieval eval set against the tool cards.
# Run from the repo root:  Rscript evals/retrieval/check_evals.R [evals/retrieval/<toolkit>.yaml] [--verdicts]
# Cards come from every toolkit (search ranks them all); the per-tool coverage
# check covers the eval file's own toolkit (its file name).
# --verdicts prints only "<item> <tool> pass|fail" for the endpoint filter, one
# line per item with an `endpoint:` x every card (tests/test_endpoint_filter.py
# compares them with Python's endpoint_filter_reason).
suppressWarnings(library(yaml))

args <- commandArgs(trailingOnly = TRUE)
verdicts_only <- "--verdicts" %in% args
eval_file <- setdiff(args, "--verdicts")[1]
if (is.na(eval_file)) eval_file <- "evals/retrieval/survival.yaml"
toolkit <- sub("[.]ya?ml$", "", basename(eval_file))
cards <- lapply(list.files("toolkits", "[.]yaml$", recursive = TRUE, full.names = TRUE), read_yaml)
names(cards) <- vapply(cards, `[[`, "", "id")
ev <- read_yaml(eval_file)
items <- ev$items
bad <- 0
fail <- function(...) { bad <<- bad + 1; cat("FAIL:", ..., "\n") }

# The per-card data filter. Mirrors src/statrails/search.py card_filter_reason()
# and roletypes.py: a card is eligible iff the dataset doesn't trigger the
# repeated_measures guard, marks every required column role, and the required
# analysis roles can be given distinct columns of an accepted type.
COLUMN_ROLES <- c("time", "event", "event_type", "subject_id", "visit")
ROLE_DEFAULT_TYPES <- list(group = "factor", strata = c("factor", "integer_valued"),
                           exposure = c("factor", "numeric"), covariate = c("factor", "numeric"),
                           person_time = "numeric")
type_ok <- function(type, col) {
  num <- isTRUE(col$type %in% c("numeric", "integer"))
  fac <- identical(col$type, "factor")
  nlev <- col$n_levels %||% (if (is.list(col$levels)) length(col$levels) else col$levels)
  whole_in <- function(lo, hi = Inf) {
    num && isTRUE(col$integer_valued) && !is.null(col$min) && !is.null(col$max) && col$min >= lo && col$max <= hi
  }
  switch(type, numeric = num, integer_valued = num && isTRUE(col$integer_valued), factor = fac,
         binary = (fac && identical(as.integer(nlev), 2L)) || identical(col$type, "logical") || whole_in(0, 1),
         count = whole_in(0),
         ordinal = fac && isTRUE(nlev >= 3),
         stop("unknown role type ", type))
}
candidates <- function(card, role, sig) {
  cols <- sig$columns
  if (role %in% COLUMN_ROLES) return(unlist(lapply(Filter(function(c) identical(c$role, role), cols), `[[`, "name")))
  types <- unlist(card$data_roles$types[[role]]) %||% ROLE_DEFAULT_TYPES[[role]]
  ok <- Filter(function(c) is.null(c$role) && any(vapply(types, type_ok, TRUE, col = c)), cols)
  unlist(lapply(ok, `[[`, "name"))
}
`%||%` <- function(a, b) if (is.null(a)) b else a
distinct_match <- function(cand) {  # max matching of roles to distinct columns (augmenting paths)
  owner <- character()
  assign_role <- function(role, seen) {
    for (col in cand[[role]]) {
      if (col %in% seen) next
      seen <- c(seen, col)
      if (!(col %in% names(owner))) { owner[[col]] <<- role; return(TRUE) }
      if (assign_role(owner[[col]], seen)) { owner[[col]] <<- role; return(TRUE) }
    }
    FALSE
  }
  sum(vapply(names(cand), function(r) assign_role(r, character()), TRUE))
}
MULTI_COLUMN_ROLES <- c("covariate", "strata", "variable")
# (min, max) columns of a multi-column role from its unconditional n_columns
# preconditions (roletypes.n_columns_bounds); max NA = no limit.
n_columns_bounds <- function(card, role) {
  lo <- 1; hi <- NA
  for (pc in card$preconditions) {
    p <- pc$params
    if (!identical(pc$check, "n_columns") || !identical(p$role, role) || !is.null(pc$applies_when)) next
    if (!is.null(p$min)) lo <- max(lo, p$min)
    if (!is.null(p$max)) hi <- if (is.na(hi)) p$max else min(hi, p$max)
  }
  c(lo, hi)
}
# Slots role#1..role#n for a multi-column role taking n columns (search.py _slots).
slots <- function(role, n) if (n == 1) role else paste0(role, "#", seq_len(n))
eligible <- function(tool, sig) {
  card <- cards[[tool]]
  roles <- c(unlist(card$data_roles$required), unlist(card$data_roles$optional))
  marks_visit <- any(vapply(sig$columns, function(c) identical(c$role, "visit"), TRUE))
  if (marks_visit && !("visit" %in% roles)) return(FALSE)
  req <- unlist(card$data_roles$required)
  cand <- lapply(setNames(req, req), candidates, card = card, sig = sig)
  if (any(lengths(cand) == 0)) return(FALSE)
  analysis <- list()
  for (r in setdiff(req, COLUMN_ROLES)) {
    k <- if (r %in% MULTI_COLUMN_ROLES) n_columns_bounds(card, r)[1] else 1
    for (s in slots(r, k)) analysis[[s]] <- cand[[r]]
  }
  distinct_match(analysis) == length(analysis)
}

# The endpoint filter. Mirrors src/statrails/search.py endpoint_filter_reason():
# a card passes iff it has no endpoint role, or the endpoint columns can be
# given distinct endpoint roles of the card, each column a candidate for its role.
# A multi-column endpoint role (variable) takes up to its n_columns max columns.
ENDPOINT_ROLES <- c("outcome", "time", "event", "event_type", "variable")
endpoint_ok <- function(tool, sig, endpoint) {
  card <- cards[[tool]]
  roles <- c(unlist(card$data_roles$required), unlist(card$data_roles$optional))
  roles <- roles[roles %in% ENDPOINT_ROLES]
  if (length(roles) == 0) return(TRUE)
  accepts <- lapply(setNames(roles, roles), candidates, card = card, sig = sig)
  slot_role <- character()
  for (r in roles) {
    n <- 1
    if (r %in% MULTI_COLUMN_ROLES) {
      hi <- n_columns_bounds(card, r)[2]
      n <- if (is.na(hi)) length(endpoint) else min(hi, length(endpoint))
    }
    s <- slots(r, max(n, 1))
    slot_role[s] <- r
  }
  cand <- lapply(setNames(endpoint, endpoint), function(col) names(slot_role)[vapply(slot_role, function(r) col %in% accepts[[r]], TRUE)])
  distinct_match(cand) == length(endpoint)
}

if (verdicts_only) {
  for (it in items) {
    ep <- unlist(it$endpoint)
    if (is.null(ep)) next
    sig <- ev$signatures[[it$data]]
    for (t in names(cards)) cat(it$id, t, if (endpoint_ok(t, sig, ep)) "pass" else "fail", "\n")
  }
  quit(status = 0)
}

ids <- vapply(items, `[[`, "", "id")
if (anyDuplicated(ids)) fail("duplicate ids:", ids[duplicated(ids)])

filtered_free <- character(); used <- character()
for (it in items) {
  sig <- ev$signatures[[it$data]]
  if (is.null(sig)) { fail(it$id, "unknown signature", it$data); next }
  rel <- vapply(it$relevant, `[[`, "", "tool")
  refs <- c(rel, unlist(it$must_not), unlist(it$acceptable_fallback))
  for (t in refs) if (!t %in% names(cards)) fail(it$id, "unknown tool", t)
  if (length(rel) == 0 && !isFALSE(it$answerable)) fail(it$id, "no relevant tools but answerable is not false")
  if (length(rel) > 0 && isFALSE(it$answerable)) fail(it$id, "answerable: false but relevant tools listed")
  for (r in it$relevant) {
    if (!r$grade %in% 1:2) fail(it$id, "bad grade", r$grade)
    if (!eligible(r$tool, sig)) fail(it$id, r$tool, "is graded relevant but the data signature cannot supply its required roles")
  }
  ep <- unlist(it$endpoint)
  if (!is.null(ep)) {
    sig_cols <- vapply(sig$columns, `[[`, "", "name")
    for (col in setdiff(ep, sig_cols)) fail(it$id, "endpoint column", col, "is not in signature", it$data)
    for (r in it$relevant) if (r$grade == 2 && r$tool %in% names(cards) && !endpoint_ok(r$tool, sig, ep))
      fail(it$id, r$tool, "is graded 2 but fails the item's endpoint filter:", paste(ep, collapse = ", "))
  }
  for (t in unlist(it$must_not)) if (t %in% names(cards) && !eligible(t, sig)) filtered_free <- c(filtered_free, paste0(it$id, ": ", t))
  if (!is.null(it$pair) && !it$pair %in% ids) fail(it$id, "pair not found", it$pair)
  used <- c(used, rel[vapply(it$relevant, function(r) r$grade == 2, TRUE)])
}

cat(sprintf("items: %d (answerable %d, unanswerable %d)\n", length(items),
            sum(!vapply(items, function(i) isFALSE(i$answerable), TRUE)), sum(vapply(items, function(i) isFALSE(i$answerable), TRUE))))
own <- names(cards)[startsWith(names(cards), paste0(toolkit, "."))]
cat("\ngrade-2 items per tool:\n"); cov <- table(factor(used[used %in% own], levels = own)); print(cov[order(-cov)])
if (any(cov < 3)) fail("tools with fewer than 3 grade-2 items:", names(cov)[cov < 3])
cat("\ntags:\n"); print(sort(table(unlist(lapply(items, `[[`, "tags"))), decreasing = TRUE))
cat("\nmust_not tools already removed by the data filter (ranking never sees them):\n")
cat(if (length(filtered_free)) paste(" ", filtered_free, collapse = "\n") else "  none", "\n")

# Vocabulary overlap: share of a question's content words that appear in its
# grade-2 tool's title, aliases or description. High overlap = the item may
# test string matching more than understanding.
stop_words <- c("the","a","an","of","in","to","for","and","or","is","are","what","what's","how","does","do","i","my","me","with","by","on","at","it","that","this","there","be","give","each","between","whats","s","vs","versus","much","many","still","when","who","which","can","once","you","not","just","only","need","get","its","their","they","some")
words <- function(x) { w <- unique(strsplit(tolower(gsub("[^A-Za-z0-9 ]", " ", x)), "[[:space:]]+")[[1]]); setdiff(w[nchar(w) > 1], stop_words) }
ov <- do.call(rbind, lapply(Filter(function(i) length(i$relevant) > 0, items), function(it) {
  t <- it$relevant[[1]]$tool; cd <- cards[[t]]
  qw <- words(it$question); cw <- words(paste(cd$title, paste(unlist(cd$aliases), collapse = " "), cd$description))
  data.frame(id = it$id, tool = sub("^[a-z0-9_]+[.]", "", t), overlap = if (length(qw)) round(mean(qw %in% cw), 2) else NA)
}))
cat(sprintf("\nvocabulary overlap with the correct card: median %.2f; %d of %d items >= 0.75\n",
            median(ov$overlap, na.rm = TRUE), sum(ov$overlap >= 0.75, na.rm = TRUE), nrow(ov)))
print(ov[order(-ov$overlap), ][1:8, ], row.names = FALSE)

cat(if (bad == 0) "\nALL CHECKS PASSED\n" else sprintf("\n%d FAILURES\n", bad))
quit(status = if (bad == 0) 0 else 1)
