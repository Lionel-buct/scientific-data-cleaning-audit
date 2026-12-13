# Rule precedence, data states, and contract mapping

## Rule precedence

Use the most specific explicit source available:

1. case-specific cleaning work order;
2. field rule attached to the exact column name;
3. data dictionary entry and declared units/QC bounds;
4. table-level metadata;
5. conservative defaults that preserve the raw value and add an ambiguity note.

Never let a generic default override an explicit case rule. Do not infer a scientific threshold from the observed sample distribution unless the case itself supplies that threshold or states the distribution rule.

## Required value states

| State | Example | Analytical value | Required evidence |
|-|-|-|-|
| Observed numeric | `12.4 mg/L` | `12.4` after declared conversion | raw value, source unit, target unit, factor |
| True zero | `0` | `0` | distinguish from missing/not detected |
| Not recorded | blank, `NA`, `missing` | unavailable | original token and rule source |
| Not detected | `ND`, `not detected`, `未检出` | unavailable | original token; do not convert to zero |
| Below detection limit | `<LOD`, `<0.05 mg/L` | unavailable or preserved as censored evidence | original expression and threshold |
| Invalid sentinel | `-999`, `-9999` | unavailable | sentinel rule and original value |
| QC-flagged observation | numeric beyond explicit bound | retain numeric value unless work order says exclude | bound, rule ID, action |
| Key collision | same normalized key, different content | retain all conflicting rows | key columns and group evidence |
| Exact duplicate | identical cleaned content | retain unless explicit deduplication requested | retained row and removed-row mapping |

`n_missing_or_unavailable` means the analytical value cannot be used. It must not be filled by a plausible value.

## Unit handling

A conversion is allowed only when source and target belong to the same dimension. The bundled script covers common concentrations, mass, volume, length, and time units. Important equivalent units include:

- `ug/mL` = `mg/L`
- `ng/mL` = `ug/L`
- `ug/L` = `0.001 mg/L`
- `mL` = `0.001 L`

Record a conversion even when the numeric factor is `1.0` if the source and target spellings differ. Preserve the raw value and unit in the change record. Do not round to a report-friendly precision without an explicit rule.

## Duplicate handling

Choose keys only from the data dictionary or explicit work order. Useful key families include sample ID, subject ID, specimen ID, site ID, timestamp, and timepoint. Normalize whitespace, case-insensitive identifier forms, number formatting, and compatible unit spellings only for key comparison.

- exact duplicates may be removed only when deduplication is explicitly requested;
- conflicting rows sharing a key are reported, not silently merged;
- a tie-break rule such as latest timestamp or source priority must be stated in the work order;
- every retained/removed relationship needs a source row locator.

## Output-contract mapping

The final `/app/output/result.json` must contain every field required by the original `output_contract` at the top level. Common mappings are:

- case identifier -> `case_id`
- cleaned table/records -> `analysis_bundle.json.cleaned_tables`
- quality/report/audit -> `analysis_bundle.json.quality_report`
- change/conversion log -> `analysis_bundle.json.change_records`
- missing/invalid summary -> `quality_report.missing_and_invalid`
- outlier/QC summary -> `quality_report.qc_flags`
- duplicate summary -> `quality_report.duplicate_report`
- provenance/source files -> `analysis_bundle.json.input_manifest.files`
- uncertainty/limitations -> corresponding case-level arrays
- aggregate/statistic fields -> `analysis_bundle.json.aggregates`

If a required field is not mappable automatically, inspect the original contract and task text, then construct it from the actual outputs. A schema description is not source data.

## Report reconciliation

Every field-level summary must satisfy:

```text
n_total = number of delivered rows
n_numeric = count of usable numeric values
n_missing_or_unavailable = missing + not_detected + below_detection_limit + invalid_sentinel
n_total = n_numeric + n_missing_or_unavailable + other explicitly counted states
```

Every aggregate must state `n`, `n_valid`, `n_missing`, the calculation rule, and its source table. Report counts are generated from the delivered table, not copied from a prose claim.

## Failure and partial results

When a material is absent, a unit is ambiguous, a key is disputed, or a table cannot be parsed:

1. keep the affected raw values unchanged;
2. mark the result `partial` when the contract cannot be completed;
3. list the exact path, field, and unresolved decision;
4. preserve any independently valid cleaned tables and logs;
5. do not invent a replacement value or claim that a missing resource was inspected.
