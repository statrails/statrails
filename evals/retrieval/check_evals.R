# Consistency checks for retrieval eval sets against the tool cards.
# Run from the repo root:  Rscript evals/retrieval/check_evals.R
suppressWarnings(library(yaml))

cards <- lapply(list.files("toolkits/survival", "[.]yaml$", full.names = TRUE), read_yaml)
names(cards) <- vapply(cards, `[[`, "", "id")
ev <- read_yaml("evals/retrieval/survival.yaml")
items <- ev$items
bad <- 0
fail <- function(...) { bad <<- bad + 1; cat("FAIL:", ..., "\n") }

# Roles a data signature can supply. Column roles come from the schema;
# analysis roles are bound per call from the remaining columns.
available_roles <- function(sig) {
  cols <- sig$columns
  roles <- unlist(lapply(cols, `[[`, "role"))
  other <- Filter(function(c) is.null(c$role), cols)
  factors <- Filter(function(c) identical(c$type, "factor"), other)
  if (length(factors)) roles <- c(roles, "group", "strata")
  if (length(other)) roles <- c(roles, "exposure")
  if (length(other) >= 2) roles <- c(roles, "covariate")
  unique(roles)
}
eligible <- function(tool, sig) all(cards[[tool]]$data_roles$required %in% available_roles(sig))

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
  for (t in unlist(it$must_not)) if (t %in% names(cards) && !eligible(t, sig)) filtered_free <- c(filtered_free, paste0(it$id, ": ", t))
  if (!is.null(it$pair) && !it$pair %in% ids) fail(it$id, "pair not found", it$pair)
  used <- c(used, rel[vapply(it$relevant, function(r) r$grade == 2, TRUE)])
}

cat(sprintf("items: %d (answerable %d, unanswerable %d)\n", length(items),
            sum(!vapply(items, function(i) isFALSE(i$answerable), TRUE)), sum(vapply(items, function(i) isFALSE(i$answerable), TRUE))))
cat("\ngrade-2 items per tool:\n"); cov <- table(factor(used, levels = names(cards))); print(cov[order(-cov)])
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
  data.frame(id = it$id, tool = sub("survival.", "", t), overlap = if (length(qw)) round(mean(qw %in% cw), 2) else NA)
}))
cat(sprintf("\nvocabulary overlap with the correct card: median %.2f; %d of %d items >= 0.75\n",
            median(ov$overlap, na.rm = TRUE), sum(ov$overlap >= 0.75, na.rm = TRUE), nrow(ov)))
print(ov[order(-ov$overlap), ][1:8, ], row.names = FALSE)

cat(if (bad == 0) "\nALL CHECKS PASSED\n" else sprintf("\n%d FAILURES\n", bad))
quit(status = if (bad == 0) 0 else 1)
