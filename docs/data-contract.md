# The StatRails data contract (version 1)

A prepared dataset is three files in one directory:

| File | Who reads it | Leaves the worker? |
|------|--------------|--------------------|
| `data.parquet` | every runtime's loader | no |
| `contract.json` | loaders, exported `prep.py` and `script.R` | no |
| `metadata.json` | the StatRails server (via the worker hello) | yes |

The parquet file holds **plain values only**. Everything a loader needs to
give those values their meaning (column types, factor levels and their order)
is in `contract.json`. The server sees only `metadata.json`, a capped,
value-free view.

Implementations: Python `statrails.data.contract` (`normalize`, `check`,
`hash_v2`), R `runtime/R/canonical.R` (`read_contract`, `dataset_hash_v2`).
Shared fixtures: `tests/fixtures/contract/`; `tests/test_contract.py` checks
that both languages agree on every one.

## Columns

Column names are unique and non-empty. Row order is significant (it is part
of the hash).

| Contract type | Parquet type | R | polars |
|---------------|--------------|---|--------|
| `character` | string / large_string | character | String |
| `factor` | string / large_string | factor (unordered) | String + levels |
| `integer` | int32 | integer | Int32 |
| `numeric` | float64 | double | Float64 |
| `logical` | bool | logical | Boolean |
| `date` | date32 | Date | Date |
| `datetime` | timestamp[us, tz=UTC] | POSIXct, tz UTC | Datetime("us", "UTC") |

Nothing else is allowed in the file: no dictionary (Categorical/Enum)
columns, no int64, no float32, no naive or non-UTC timestamps, no durations,
times, decimals, lists or structs.

Value rules:

- **Null is the only missing value.** Numeric columns hold no NaN and no ±Inf.
- **int32** values lie in ±(2³¹ − 1): −2³¹ is R's missing-integer code.
- **datetime** values lie in [1900-01-01, 2100-01-01) UTC. R holds a
  timestamp as double seconds, which keeps every microsecond exactly only in
  that range.
- **Factors** are stored as their level text. Every non-null value is one of
  the declared levels; unused levels are allowed. Level order is the
  contract's order (the first level is the reference). Loaders always make
  factors **unordered**, so treatment contrasts apply.

### Normalization (how the engine gets there)

`normalize(df, levels)` brings a polars frame under the contract or refuses
it, naming every offending column:

| Input | Result |
|-------|--------|
| String, Categorical, Enum, Null-typed | `character` (or `factor` if levels are declared) |
| a column with declared `levels` (text, integer or bool) | `factor`; a value outside the levels is refused |
| Int8, Int16, UInt8, UInt16 | `integer` |
| Int32 | `integer` (−2³¹ refused) |
| Int64, UInt32, UInt64 | **the Int64 rule**, below |
| Float32, Float64 | `numeric`; NaN or ±Inf refused with counts |
| Boolean, Date | unchanged |
| Datetime with a time zone | converted to UTC, microseconds |
| Datetime without a time zone | **taken as UTC** wall-clock time, microseconds |
| Datetime in ns with sub-microsecond parts, or outside 1900–2100 | refused |
| Duration | refused, with a hint to use `DATEDIFF('day', start, end)` |
| anything else | refused |

**The Int64 rule.** If every value fits int32, the column becomes `integer`.
Otherwise an **ID-like** column becomes `character`; another column becomes
`numeric` (float64) when every |x| ≤ 2⁵³, so the conversion is exact;
anything else is refused, naming the column.

**ID-like** means the column name matches
`id$|subjid|usubjid|name|email|comment|text` (case-insensitive), or more
than half of its non-missing values are distinct. ID-like text never becomes
a factor, and no values of an ID-like or free-text column are sent to the
server.

## `contract.json` (local, never sent to the server)

```json
{
  "contract_version": 1,
  "n_rows": 228,
  "hash": "sha256v2:9c89...",
  "columns": [
    {"name": "arm", "type": "factor", "levels": ["Placebo", "Low", "High"]},
    {"name": "time", "type": "numeric"}
  ]
}
```

| Field | Meaning |
|-------|---------|
| `contract_version` | `1` |
| `n_rows` | row count |
| `hash` | hash v2 of the data (below) |
| `columns` | every column in file order: `name`, `type` (a contract type), and for factors the **full** `levels` list |

A loader refuses a file whose columns, types or levels disagree with
`contract.json`.

## `metadata.json` (server-facing)

What the server sees of a dataset. It never contains row-level values,
local paths, or values of ID-like or free-text columns.

| Field | Meaning |
|-------|---------|
| `id`, `description` | from the datasets file |
| `source` | `pkg::name`, an inline R expression, or `file:<basename>` (never a local path) |
| `source_sha256` | sha256 of a file source's bytes |
| `view_of` | the parent dataset id of a `from:` view, else null |
| `status` | `draft` or `confirmed` |
| `recipe_hash` | hash of the registration recipe (decides `status` and the cache) |
| `contract_version` | `1` |
| `n_rows` | row count |
| `hash` | hash v2 (same as `contract.json`) |
| `columns` | per column, below |

Per column: `name`, `type` (contract type), `role` (column role or null),
`label`, `n_missing`; for factors `n_levels`, `levels_source`
(`declared` / `source` / `inferred`) and `levels` (only when there are at
most 50; otherwise `levels_truncated: true`); for numeric and integer columns
`integer_valued`, and `min`/`max` of the non-missing values.

## Hash v2

`hash = "sha256v2:" + hex(sha256(utf8(canonical_text)))`.

The canonical text is a sequence of lines, each ending in `\n`:

```
statrails-dataset-v2
rows <n_rows>
cols <n_columns>
```

then, for every column in file order, a header line followed by one line per
value:

```
C <S(name)> <type>                                   (non-factor)
C <S(name)> factor <n_levels> <S(level1)> <S(level2)> ...
```

where `S(text)` is `S<number of UTF-8 bytes>:<text>`. Because strings carry
their byte length, a value may contain newlines or spaces without
ambiguity.

Value tokens:

| Type | Token |
|------|-------|
| missing (any type) | `N` |
| `character`, `factor` | `S(text)` (a factor value is its level text) |
| `integer` | decimal, e.g. `-5` |
| `numeric` | 16 lowercase hex digits of the big-endian IEEE-754 bits (`0.1` → `3fb999999999999a`; `-0.0` → `8000000000000000`) |
| `logical` | `T` / `F` |
| `date` | days since 1970-01-01, decimal |
| `datetime` | microseconds since 1970-01-01T00:00:00Z, decimal |

Example: a factor `s` with levels `[b, a]` and values `[a, null]`, and a
numeric `x` with values `[1.5, null]`:

```
statrails-dataset-v2
rows 2
cols 2
C S1:s factor 2 S1:b S1:a
S1:a
N
C S1:x numeric
3ff8000000000000
N
```

Unlike the v1 hash (`sha256:`, 17 significant digits), no value is formatted
as decimal text, so the hash is the same on every platform and language.
