#!/usr/bin/env python3
"""Validate a scientific-cleaning result directory against its case contract."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REQUIRED_FILES = [
    "result.json",
    "analysis_bundle.json",
    "raw_snapshot.json",
    "cleaned_data.json",
    "quality_report.json",
    "change_log.jsonl",
    "input_manifest.json",
    "rules_applied.json",
    "summary.md",
]


def norm_key(value: Any) -> str:
    return "".join(char.lower() if char.isalnum() or "\u4e00" <= char <= "\u9fff" else "_" for char in str(value)).strip("_")


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def find_contract(value: Any) -> Any:
    if isinstance(value, dict):
        for key, item in value.items():
            if norm_key(key) in {"output_contract", "expected_output", "result_schema", "output_schema"}:
                return item
        for item in value.values():
            found = find_contract(item)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = find_contract(item)
            if found is not None:
                return found
    return None


def contract_fields(contract: Any) -> list[str]:
    names: list[str] = []
    def add(value: Any) -> None:
        if isinstance(value, str) and value not in names:
            names.append(value)
    if isinstance(contract, list):
        for item in contract:
            add(item if isinstance(item, str) else item.get("name") if isinstance(item, dict) else None)
    elif isinstance(contract, dict):
        for key in ("required", "fields", "properties", "outputs", "artifacts"):
            value = contract.get(key)
            if isinstance(value, list):
                for item in value:
                    add(item if isinstance(item, str) else item.get("name") if isinstance(item, dict) else None)
            elif isinstance(value, dict):
                for name in value:
                    add(name)
        if not names:
            for key in contract:
                if not str(key).startswith("$"):
                    add(str(key))
    return names


def case_id_of(value: Any) -> str | None:
    if isinstance(value, dict):
        for key, item in value.items():
            if norm_key(key) == "case_id" and item not in (None, ""):
                return str(item)
        for item in value.values():
            found = case_id_of(item)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = case_id_of(item)
            if found:
                return found
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, help="Original case.json")
    parser.add_argument("--out", required=True, help="Result directory")
    args = parser.parse_args(argv)
    errors: list[str] = []
    warnings: list[str] = []
    case_path = Path(args.case)
    out_dir = Path(args.out)

    if not case_path.exists():
        print(json.dumps({"status": "failed", "errors": [f"Case file missing: {case_path}"]}, ensure_ascii=False))
        return 2
    if not out_dir.is_dir():
        print(json.dumps({"status": "failed", "errors": [f"Output directory missing: {out_dir}"]}, ensure_ascii=False))
        return 2

    for name in REQUIRED_FILES:
        if not (out_dir / name).exists():
            errors.append(f"Required standard output missing: {name}")

    result: dict[str, Any] = {}
    if (out_dir / "result.json").exists():
        try:
            result = load_json(out_dir / "result.json")
        except Exception as exc:
            errors.append(f"result.json is not valid JSON: {exc}")
    case = load_json(case_path)
    expected_case_id = case_id_of(case)
    actual_case_id = str(result.get("case_id", "")) if isinstance(result, dict) else ""
    if expected_case_id and actual_case_id != expected_case_id:
        errors.append(f"case_id mismatch: expected {expected_case_id!r}, got {actual_case_id!r}")
    if result.get("status") not in {"complete", "partial", "failed"}:
        errors.append("result.json status must be complete, partial, or failed")

    contract = find_contract(case)
    if contract is None:
        warnings.append("No output_contract was found in case.json; only standard output checks were run.")
    else:
        for name in contract_fields(contract):
            if name not in result:
                errors.append(f"Required output-contract field is absent from result.json: {name}")
            elif result[name] is None:
                warnings.append(f"Output-contract field is null and must be justified: {name}")

    if (out_dir / "quality_report.json").exists() and (out_dir / "change_log.jsonl").exists():
        try:
            quality = load_json(out_dir / "quality_report.json")
            lines = [line for line in (out_dir / "change_log.jsonl").read_text(encoding="utf-8-sig").splitlines() if line.strip()]
            if quality.get("changes_total") != len(lines):
                errors.append(
                    f"Change count mismatch: quality_report={quality.get('changes_total')} change_log_lines={len(lines)}"
                )
        except Exception as exc:
            errors.append(f"Could not reconcile quality_report.json and change_log.jsonl: {exc}")

    if (out_dir / "cleaned_data.json").exists():
        try:
            cleaned = load_json(out_dir / "cleaned_data.json")
            for table in cleaned.get("tables", []):
                row_count = len(table.get("rows", []))
                for field in table.get("field_summary", []):
                    if field.get("n_total") != row_count:
                        errors.append(
                            f"Field total mismatch in {table.get('table_id')}:{field.get('field')}: "
                            f"{field.get('n_total')} != {row_count}"
                        )
                    classifications = field.get("classification_counts", {})
                    unavailable = sum(classifications.get(name, 0) for name in (
                        "missing", "invalid_sentinel", "not_detected", "below_detection_limit"
                    ))
                    if classifications and unavailable != field.get("n_missing_or_unavailable"):
                        errors.append(
                            f"Unavailable count mismatch in {table.get('table_id')}:{field.get('field')}"
                        )
        except Exception as exc:
            errors.append(f"Could not validate cleaned_data.json: {exc}")

    artifacts = result.get("artifacts", []) if isinstance(result, dict) else []
    for artifact in artifacts:
        path = artifact.get("path") if isinstance(artifact, dict) else None
        if path and not (out_dir / path).exists():
            errors.append(f"Declared artifact does not exist: {path}")

    if isinstance(result, dict):
        limitations = result.get("limitations") or []
        if result.get("status") == "partial" and not limitations:
            errors.append("A partial result must explain its limitations")
        if not result.get("sources"):
            warnings.append("No input source manifest is present in result.json")

    report = {
        "status": "passed" if not errors else "failed",
        "case_id": actual_case_id or None,
        "errors": errors,
        "warnings": warnings,
        "checked_out": str(out_dir),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
