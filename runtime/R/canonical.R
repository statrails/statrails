# Data contract helpers for R (see docs/data-contract.md):
#   column_type()       the contract type of an R column
#   read_contract()     the R loader: data.parquet + contract.json -> data frame
#   dataset_hash_v2()   hash v2 of a data frame as read_contract() returns it
#   dataset_hash()      the v1 hash (kept until exported scripts move to v2)
#
# Exported scripts inline these functions, so they use base R, jsonlite,
# arrow and digest only.

column_type <- function(x) {
  if (is.factor(x)) "factor"
  else if (is.integer(x)) "integer"
  else if (inherits(x, "Date")) "date"
  else if (inherits(x, "POSIXct")) "datetime"
  else if (is.numeric(x)) "numeric"
  else if (is.logical(x)) "logical"
  else "character"
}

# ---------------------------------------------------------------- loader

# Read a prepared dataset under the contract: factors get their full level
# list in the contract's order (always unordered, so treatment contrasts and
# relevel() apply), datetimes are POSIXct in UTC, and anything the contract
# does not allow (integer64, a type mismatch, a value outside the levels)
# stops with a message naming the column.
read_contract <- function(parquet, contract) {
  if (is.character(contract)) contract <- jsonlite::fromJSON(contract, simplifyVector = FALSE)
  if (!identical(as.integer(contract$contract_version), 1L)) {
    stop(sprintf("unsupported contract_version %s (this loader reads version 1)", format(contract$contract_version)))
  }
  data <- as.data.frame(arrow::read_parquet(parquet))
  cols <- contract$columns
  names_c <- vapply(cols, function(c) c$name, "")
  if (!identical(names(data), names_c)) {
    stop(sprintf("columns differ: file has [%s], contract has [%s]",
                 paste(names(data), collapse = ", "), paste(names_c, collapse = ", ")))
  }
  for (col in cols) {
    name <- col$name
    x <- data[[name]]
    attributes(x)[setdiff(names(attributes(x)), c("class", "tzone", "levels"))] <- NULL
    if (inherits(x, "integer64")) stop(sprintf("column '%s': int64 values are not allowed by the data contract", name))
    want <- col$type
    x <- switch(want,
      factor = {
        if (!is.character(x)) stop(sprintf("column '%s': factor values must be stored as text, got %s", name, class(x)[1]))
        lv <- vapply(col$levels, function(v) enc2utf8(as.character(v)), "")
        f <- factor(x, levels = lv)
        bad <- unique(x[!is.na(x) & is.na(f)])
        if (length(bad)) stop(sprintf("column '%s': value(s) not among the levels: %s", name, paste(head(bad, 5), collapse = ", ")))
        f
      },
      datetime = {
        if (!inherits(x, "POSIXct")) stop(sprintf("column '%s': expected a UTC timestamp, got %s", name, class(x)[1]))
        attr(x, "tzone") <- "UTC"
        x
      },
      x)
    got <- column_type(x)
    if (!identical(got, want)) stop(sprintf("column '%s': stored as %s, contract says %s", name, got, want))
    data[[name]] <- x
  }
  if (!is.null(contract$n_rows) && nrow(data) != contract$n_rows) {
    stop(sprintf("n_rows: file has %d, contract says %d", nrow(data), as.integer(contract$n_rows)))
  }
  data
}

# ---------------------------------------------------------------- hash v2

# Hash v2: "sha256v2:" + sha256 over a canonical text in which every value has
# an exact, language-neutral form (docs/data-contract.md):
#   double     16 hex digits of its big-endian IEEE-754 bits
#   integer    decimal; date: days since 1970-01-01; datetime: integer
#              microseconds since 1970-01-01T00:00:00Z
#   logical    T / F;   missing: N
#   text       S<utf-8 byte length>:<bytes>   (factors: the level's text)
# Python's statrails.data.contract.hash_v2 gives the same string.

hash_s <- function(x) {
  x <- enc2utf8(as.character(x))
  paste0("S", nchar(x, type = "bytes"), ":", x)
}

hash_tokens <- function(x, type) {
  na <- is.na(x)
  tok <- switch(type,
    factor = , character = hash_s(as.character(x)),
    integer = as.character(x),
    date = as.character(as.integer(round(unclass(x)))),
    datetime = sprintf("%.0f", round(unclass(x) * 1e6) + 0),  # + 0 turns -0 into 0
    logical = ifelse(x, "T", "F"),
    numeric = {
      if (any(is.nan(x) & !is.na(x)) || any(is.infinite(x))) stop("hash v2: NaN or infinite values are not allowed")
      v <- x
      v[na] <- 0
      m <- matrix(as.character(writeBin(as.double(v), raw(), size = 8, endian = "big")), nrow = 8)
      paste0(m[1, ], m[2, ], m[3, ], m[4, ], m[5, ], m[6, ], m[7, ], m[8, ])
    },
    stop(sprintf("hash v2: unknown column type '%s'", type)))
  tok[na] <- "N"
  tok
}

canonical_text_v2 <- function(data) {
  parts <- c("statrails-dataset-v2", sprintf("rows %d", nrow(data)), sprintf("cols %d", ncol(data)))
  for (name in names(data)) {
    x <- data[[name]]
    type <- column_type(x)
    header <- paste0("C ", hash_s(name), " ", type)
    if (type == "factor") header <- paste0(header, " ", nlevels(x), paste0(" ", hash_s(levels(x)), collapse = ""))
    parts <- c(parts, header, if (length(x)) hash_tokens(x, type))
  }
  paste0(paste(parts, collapse = "\n"), "\n")
}

dataset_hash_v2 <- function(data) {
  paste0("sha256v2:", digest::digest(enc2utf8(canonical_text_v2(data)), algo = "sha256", serialize = FALSE))
}

# ---------------------------------------------------------------- hash v1

# v1 (prepare_dataset.R): values at 17 significant digits. Windows R misrounds
# some doubles at %.17g, so v1 can differ between platforms; superseded by v2.
canonical_text <- function(data) {
  cols <- lapply(names(data), function(name) {
    x <- data[[name]]
    type <- column_type(x)
    header <- paste(name, type, if (is.factor(x)) paste(levels(x), collapse = "|") else "", sep = "\t")
    vals <- if (is.factor(x) || is.character(x)) {
      as.character(x)
    } else if (is.numeric(x) && !is.integer(x)) {
      sprintf("%.17g", x)
    } else {
      as.character(x)
    }
    vals[is.na(x)] <- "NA"
    paste(c(header, vals), collapse = "\n")
  })
  paste(c(sprintf("rows\t%d", nrow(data)), unlist(cols)), collapse = "\n")
}

dataset_hash <- function(data) {
  paste0("sha256:", digest::digest(canonical_text(data), algo = "sha256", serialize = FALSE))
}
