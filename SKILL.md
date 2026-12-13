---
name: scientific-data-cleaning-audit
description: Clean, reconcile, and audit scientific tabular data from a case JSON using its data dictionary, units, QC limits, and cleaning work order; preserve raw values and produce reproducible evidence without imputing or inventing missing data.
---

# Scientific Data Cleaning and Audit

Use this skill for scientific data-cleaning cases involving missing or censored values, sentinel codes, outliers, duplicate records, unit or encoding conversion, table reconciliation, and data-quality reporting.

## Non-negotiable rules

1. Read the actual `/input/case.json`, task text, and every referenced material before deciding on a transformation.
2. Treat the data dictionary, per-field units, QC limits, and explicit cleaning work order as authoritative. Do not infer rules from a domain label alone.
3. Do not impute missing, invalid, censored, or undetected source values by a mean, median, regression, interpolation, or model. Mark the source state and leave the analytical value unavailable unless the work order explicitly specifies a deterministic replacement.
4. Keep `negative result`, `true zero`, `not detected`, `below detection limit`, `not recorded`, and `invalid sentinel` as separate states.
5. Flag an outlier only when an explicit physical or QC bound is crossed, or when the case explicitly authorizes a distribution rule. Retain the numeric value unless the work order says to exclude it. Never cap or delete silently.
6. Use true keys supplied by the case. Near-duplicate or key-collision rows with conflicting content are conflicts, not automatic deletions. Delete only exact duplicates and only when the work order asks for deduplication.
7. Preserve every raw value, original unit, rule identifier, source location, and before/after change. Unit conversions must use an explicit factor and canonical target unit.
8. Report only counts and calculations that can be recomputed from the delivered table and logs.

## Required workflow

### 1. Inspect the input

Inspect `/input/case.json`, `/input/task.md`, and every file they reference. Identify:

- `case_id` and requested output filenames;
- `output_contract` and every required top-level field;
- data tables, data dictionary, units, QC rules, and cleaning work order;
- row and field identifiers, time/date fields, and primary keys;
- encodings, delimiters, missing-value tokens, and any expected canonical units.

If a referenced file is absent, record the exact missing path as a limitation. Do not reconstruct it from labels.

### 2. Run the deterministic first pass

Run the bundled script when `/input/case.json` exists:

```bash
python3 /skills/weekly-skill/scripts/scientific_clean.py \
  --input /input/case.json \
  --task /input/task.md \
  --work /app/work \
  --out /app/output
```

If `python3` is unavailable, use `python`. The script uses only the Python standard library. It writes partial output even when an input or rule cannot be resolved.

The first pass creates:

- `result.json`: contract-aware structured result;
- `analysis_bundle.json`: complete machine-readable evidence;
- `raw_snapshot.json`: detected source tables before cleaning, plus input hashes;
- `cleaned_data.json`: cleaned tables plus audit dimensions;
- `quality_report.json`: field-level missing, censor, invalid, outlier, duplicate, and conversion counts;
- `change_log.jsonl` and `change_log.csv`: one record per actual or rule-based change;
- `input_manifest.json`: hashes and sizes of inspected inputs;
- `rules_applied.json`: effective field rules, target units, and QC bounds;
- `summary.md`: human-readable method, outcomes, checks, and limits;
- `cleaned_<table>.csv` for each detected table.

Read `result.json`, `quality_report.json`, and `summary.md` after execution. Do not assume the first pass understood every schema.

### 3. Reconcile with the contract and task

Open the original `output_contract`. Copy every required field name into the final `result.json`. Map values from `analysis_bundle.json`; do not substitute prose for an expected table, list, or count.

For each required output:

- keep the original field name and required data type;
- use the actual case ID at `case_id`, even if the contract omits it;
- include `status`, `sources`, `uncertainty`, `limitations`, and `change_records` when the contract allows them;
- mark a field `null` only when its source is genuinely unavailable, and explain why in `limitations`;
- never fill a missing scientific value with a plausible-looking number.

If the evaluator expects specific filenames, write those files under `/app/output` in addition to the standard files.

### 4. Verify before finishing

Run:

```bash
python3 /skills/weekly-skill/scripts/validate_result.py \
  --case /input/case.json \
  --out /app/output
```

Resolve hard failures. Warnings are acceptable only when the output explains the unresolved ambiguity.

Perform these manual checks:

- every source row has a preserved row index or source locator;
- every changed cell appears once in the change log;
- missing, censored, invalid, and zero counts add up to the original field count;
- duplicate group counts match the declared key;
- report totals equal the cleaned table and change log;
- unit conversions are dimensionally compatible;
- no source value was imputed, capped, or removed without a stated rule;
- `result.json` contains every `output_contract` field and the correct `case_id`;
- limitations identify absent files, ambiguous units, conflicting duplicates, and unresolved values.

## Case-specific handling

### Missing and censored values

Use the dictionary's missing codes first. Common text forms may be recognized only when the case does not define a conflicting meaning. Store both `classification` and `raw_value`. Keep true zero as `numeric_value = 0`.

### Outliers and QC

Use lower/upper physical or QC bounds from field metadata. Record `qc_rule_id`, bound, observed value, and action (`keep_flag`, `exclude_by_work_order`, or `manual_review`). Do not derive a hidden threshold from the observed distribution.

### Duplicate records

Build a canonical composite key after whitespace, case, numeric formatting, and unit normalization. Report exact and approximate groups separately. If deduplication is explicitly requested, remove only rows identical under the declared key plus the specified content columns and record the retained row.

### Units, dates, and encodings

Repair only demonstrable storage faults. Report the original and repaired strings. Convert units only when both source and target dimensions are known. Dates become ISO 8601 only when the field rule or work order requests it. Preserve source precision in the audit.

### Reports and reconciliation

Generate the report from the same cleaned table and change log that are delivered. Do not hand-write totals. For every aggregate, include `n`, `n_valid`, `n_missing`, the calculation rule, and the source table.

## Failure behavior

A partial result is better than a fabricated complete result. On error:

1. write or preserve `result.json`;
2. set `status` to `partial` or `failed`;
3. include the exact error, missing paths, and completed outputs;
4. identify which contract fields are unavailable;
5. leave unaffected cleaned tables and logs in `/app/output`.

Do not overwrite `/input`. Work only in `/app/work` and `/app/output`.

## Minimal interface

Input: `/input/case.json` plus task text and referenced materials.

Output: contract-compliant `/app/output/result.json` plus actual cleaned tables and audit artifacts.

See `references/rules-and-contract.md` for rule precedence, data states, and contract mapping. See `examples/minimal_case.json` for an illustrative input only; it is not a formal test answer.
