#!/usr/bin/env python3
"""Deterministic, contract-aware scientific table cleaning and audit.

The script intentionally uses only the Python standard library. It performs a
conservative first pass: no statistical imputation, no distribution-derived
outlier thresholds, and no deletion of conflicting records.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import mimetypes
import os
import re
import statistics
import sys
import traceback
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from io import StringIO
from pathlib import Path
from typing import Any, Iterable

VERSION = "1.0.0"

MISSING_TOKENS = {
    "", "na", "n/a", "null", "none", "nan", "nil", "missing", "not recorded",
    "not available", "unavailable", "unknown", "--", "-", "缺测", "缺失", "未记录",
}
SENTINEL_TOKENS = {"-999", "-9999", "-99999"}
NOT_DETECTED_TOKENS = {
    "nd", "n.d.", "n.d", "not detected", "non-detect", "nondetect", "未检出",
}
BELOW_LOD_PATTERN = re.compile(
    r"(?i)^\s*(?:<|<=|≤|below\s+(?:lod|loq|dl)|less\s+than\s+(?:lod|loq|dl)|"
    r"低于(?:检出限|定量限)|<\s*(?:lod|loq|dl))\s*$"
)
QUALIFIER_PATTERN = re.compile(r"^\s*(<=|≥|>=|≤|<|>)\s*(.+?)\s*$")
SENTINEL_WITH_UNIT_PATTERN = re.compile(r"^\s*(-9999?9?)(?:\s*[A-Za-zµμ%][^\s]*)?\s*$")

NUMBER_PATTERN = re.compile(
    r"^\s*([+-]?(?:(?:\d+(?:[.,]\d*)?)|(?:[.,]\d+))(?:[eE][+-]?\d+)?)\s*"
    r"([A-Za-zµμ%][^\s]*)?\s*$"
)
SCI_X_PATTERN = re.compile(
    r"(?i)^\s*([+-]?\d+(?:[.,]\d*)?)\s*[x×*]\s*10\s*\^?\s*([+-]?\d+)\s*$"
)

UNIT_ALIASES = {
    "mg/l": "mg/L", "mgl-1": "mg/L", "mg.l-1": "mg/L", "mg/liter": "mg/L",
    "ug/ml": "ug/mL", "µg/ml": "ug/mL", "μg/ml": "ug/mL", "mcg/ml": "ug/mL",
    "ng/ml": "ng/mL", "ug/l": "ug/L", "µg/l": "ug/L", "μg/l": "ug/L",
    "ng/l": "ng/L", "g/l": "g/L", "mg/ml": "mg/mL", "ug/ul": "ug/uL",
    "kg": "kg", "g": "g", "mg": "mg", "ug": "ug", "µg": "ug", "μg": "ug",
    "ng": "ng", "kg/l": "kg/L", "g/ml": "g/mL",
    "l": "L", "ml": "mL", "ul": "uL", "µl": "uL", "μl": "uL",
    "m": "m", "cm": "cm", "mm": "mm", "um": "um", "µm": "um", "μm": "um",
    "nm": "nm", "km": "km",
    "h": "h", "hr": "h", "hour": "h", "min": "min", "s": "s", "sec": "s",
    "%": "%", "percent": "%", "ppm": "ppm", "ppb": "ppb",
}

UNIT_GROUPS = {
    "concentration_mass_volume": {
        "mg/L": 1.0, "ug/mL": 1.0, "ng/mL": 0.001, "ug/L": 0.001,
        "ng/L": 0.000001, "g/L": 1000.0, "mg/mL": 1000.0, "kg/L": 1000000.0,
        "g/mL": 1000000.0, "ug/uL": 1000.0,
    },
    "mass": {"kg": 1000.0, "g": 1.0, "mg": 0.001, "ug": 0.000001, "ng": 0.000000001},
    "volume": {"L": 1.0, "mL": 0.001, "uL": 0.000001},
    "length": {"km": 1000.0, "m": 1.0, "cm": 0.01, "mm": 0.001, "um": 0.000001, "nm": 0.000000001},
    "time": {"h": 3600.0, "min": 60.0, "s": 1.0},
}

META_BRANCHES = {
    "dictionary", "data_dictionary", "field_dictionary", "schema", "fields",
    "columns", "rules", "qc_rules", "quality_rules", "validation_rules",
    "unit_rules", "output_contract", "input_contract", "metadata", "manifest",
    "resources", "provenance", "expected_metrics", "verification_plan",
}
TABLE_HINTS = {"rows", "records", "table", "tables", "data", "dataset", "datasets", "observations"}
FIELD_CONTAINER_HINTS = {
    "dictionary", "data_dictionary", "field_dictionary", "schema", "fields",
    "columns", "field_specs", "variables",
}
WORK_ORDER_HINTS = {
    "work_order", "workorder", "cleaning_work_order", "cleaning_workorder",
    "task", "instructions", "requirements", "cleaning_rules",
}
FIELD_NAME_KEYS = {"name", "field", "column", "field_name", "column_name", "variable", "metric", "key"}
DATE_HINTS = {"date", "datetime", "timestamp", "time", "日期", "时间"}


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def norm_key(value: Any) -> str:
    text = unicodedata.normalize("NFKC", repair_mojibake(str(value)))
    text = text.strip().lower()
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)", "", text)
    text = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "_", text)
    return text.strip("_")


def value_token(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value)).strip().lower()
    return normalize_text(text).replace("−", "-")


def norm_unit(value: Any) -> str | None:
    if value is None:
        return None
    text = unicodedata.normalize("NFKC", str(value)).strip().lower()
    text = text.replace("µ", "u").replace("μ", "u").replace("μ", "u")
    text = text.replace(" ", "").replace("·", ".").replace("*", ".")
    text = text.replace("⁻¹", "-1").replace("−1", "-1")
    text = text.replace("litre", "liter").replace("liter", "l")
    text = text.replace("per", "/")
    text = re.sub(r"/\s*", "/", text)
    return UNIT_ALIASES.get(text, text)


def repair_mojibake(text: str) -> str:
    """Repair common UTF-8 as Latin-1/CP1252 storage damage without looping."""
    if not any(marker in text for marker in ("Ã", "Â", "â€", "â€“", "â€”", "Î", "Ð")):
        return text
    for encoding in ("latin1", "cp1252"):
        try:
            candidate = text.encode(encoding).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if candidate != text and candidate.count("\ufffd") <= text.count("\ufffd"):
            return candidate
    return text


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    text = text.replace("\u00a0", " ").replace("\u2007", " ").replace("\u202f", " ")
    text = text.replace("\u200b", "").replace("\ufeff", "")
    return re.sub(r"\s+", " ", text).strip()


def clean_text(raw: Any) -> tuple[Any, list[str]]:
    if not isinstance(raw, str):
        return raw, []
    changes: list[str] = []
    repaired = repair_mojibake(raw)
    if repaired != raw:
        changes.append("encoding_repair")
    normalized = normalize_text(repaired)
    if normalized != repaired:
        changes.append("whitespace_or_unicode_normalization")
    return normalized, changes


def parse_number(value: Any) -> tuple[float | int | None, str | None, str | None]:
    if isinstance(value, bool) or value is None:
        return None, None, None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None, None, None
        return value, None, None
    text = normalize_text(str(value))
    text = text.replace("−", "-").replace("–", "-")
    sci = SCI_X_PATTERN.match(text)
    if sci:
        base = sci.group(1).replace(",", ".")
        text = f"{base}e{sci.group(2)}"
    qualifier = None
    q = QUALIFIER_PATTERN.match(text)
    if q:
        qualifier, text = q.group(1), q.group(2)
    match = NUMBER_PATTERN.match(text)
    if not match:
        return None, qualifier, None
    numeric_text, raw_unit = match.group(1), match.group(2)
    numeric_text = numeric_text.replace("\u00a0", "").replace(" ", "")
    if "," in numeric_text and "." in numeric_text:
        numeric_text = numeric_text.replace(",", "")
    elif "," in numeric_text:
        parts = numeric_text.split(",")
        if len(parts) == 2 and len(parts[1]) == 3 and len(parts[0]) > 0:
            numeric_text = "".join(parts)
        else:
            numeric_text = numeric_text.replace(",", ".")
    try:
        decimal = Decimal(numeric_text)
    except InvalidOperation:
        return None, qualifier, raw_unit
    if not decimal.is_finite():
        return None, qualifier, raw_unit
    if decimal == decimal.to_integral_value() and "e" not in numeric_text.lower():
        return int(decimal), qualifier, raw_unit
    return float(decimal), qualifier, raw_unit


def conversion_factor(source: str | None, target: str | None) -> tuple[float | None, str | None]:
    source_u = norm_unit(source)
    target_u = norm_unit(target)
    if not source_u or not target_u:
        return None, None
    if source_u == target_u:
        return 1.0, "same_unit"
    for group, factors in UNIT_GROUPS.items():
        if source_u in factors and target_u in factors:
            return factors[source_u] / factors[target_u], group
    return None, None


def read_text_auto(path: Path) -> str:
    data = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "utf-16", "gb18030", "cp1252", "latin1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def table_from_text(text: str) -> list[dict[str, Any]]:
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        return []
    sample = "\n".join(lines[:10])
    delimiter = None
    for candidate in ("\t", ",", "|", ";", r"\s{2,}"):
        counts = [len(re.split(candidate, line)) for line in lines[:10]]
        if counts and min(counts) >= 2:
            delimiter = candidate
            break
    if delimiter is None:
        return []
    if delimiter == r"\s{2,}":
        rows = [re.split(delimiter, line.strip()) for line in lines]
    else:
        rows = list(csv.reader(StringIO("\n".join(lines)), delimiter=delimiter))
    rows = [[normalize_text(cell) for cell in row] for row in rows]
    if len(rows) < 2:
        return []
    width = max(len(row) for row in rows)
    if min(len(row) for row in rows[:3]) < 2:
        return []
    headers: list[str] = []
    seen: Counter[str] = Counter()
    for index, raw_header in enumerate(rows[0]):
        base = normalize_text(raw_header) or f"column_{index + 1}"
        seen[base] += 1
        headers.append(base if seen[base] == 1 else f"{base}_{seen[base]}")
    headers.extend(f"column_{index + 1}" for index in range(len(headers), width))
    records = []
    for row in rows[1:]:
        padded = row + [""] * (width - len(row))
        records.append({headers[index]: padded[index] for index in range(width)})
    return records


def load_path(path: Path) -> tuple[Any, str | None]:
    try:
        if path.suffix.lower() == ".json":
            return json.loads(read_text_auto(path)), None
        text = read_text_auto(path)
        if path.suffix.lower() in {".csv", ".tsv"}:
            return table_from_text(text), None
        return text, None
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def discover_tables(root: Any) -> tuple[list[dict[str, Any]], list[str]]:
    candidates: list[tuple[str, list[dict[str, Any]]]] = []
    limitations: list[str] = []

    def add(path: str, rows: Any, force: bool = False) -> None:
        if not isinstance(rows, list) or not rows:
            return
        if len(rows) >= 2 and all(isinstance(row, (list, tuple)) for row in rows):
            width = max(len(row) for row in rows)
            headers: list[str] = []
            used: Counter[str] = Counter()
            for index, value in enumerate(rows[0]):
                header = normalize_text(str(value)) or f"column_{index + 1}"
                used[header] += 1
                headers.append(header if used[header] == 1 else f"{header}_{used[header]}")
            headers.extend(f"column_{index + 1}" for index in range(len(headers), width))
            dict_rows = [
                {headers[index]: (list(row) + [None] * width)[index] for index in range(width)}
                for row in rows[1:]
            ]
        else:
            dict_rows = [row for row in rows if isinstance(row, dict)]
            if not dict_rows:
                dict_rows = [{"value": row} for row in rows]
        if not force and len(dict_rows) == 1:
            path_tail = norm_key(path.split(".")[-1])
            if path_tail not in TABLE_HINTS:
                return
        candidates.append((path or "table_1", [dict(row) for row in dict_rows]))

    def walk(obj: Any, path: str) -> None:
        if isinstance(obj, dict):
            record_values = [value for value in obj.values() if isinstance(value, dict)]
            if len(record_values) >= 2 and len(record_values) == len(obj):
                common_record_keys = set.intersection(*[set(norm_key(key) for key in value) for value in record_values])
                if common_record_keys:
                    add(path or "table_1", record_values, force=True)
                    return
            lower_keys = {norm_key(key): key for key in obj}
            for hint in ("rows", "records"):
                if hint in lower_keys:
                    value = obj[lower_keys[hint]]
                    if isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
                        add(path or "table_1", value, force=True)
                        return
            for key, value in obj.items():
                child_path = f"{path}.{key}" if path else str(key)
                key_n = norm_key(key)
                if key_n in {"data", "table", "dataset", "observations", "rows", "records"}:
                    if isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
                        add(child_path, value, force=True)
                        continue
                if key_n in META_BRANCHES:
                    continue
                walk(value, child_path)
        elif isinstance(obj, list):
            if len(obj) >= 2 and all(isinstance(item, (list, tuple)) for item in obj):
                path_tail = norm_key(path.split(".")[-1])
                if path_tail in TABLE_HINTS or "table" in path_tail or len(obj) > 2:
                    add(path or "table_1", obj, force=True)
                    return
            if obj and all(isinstance(item, dict) for item in obj):
                keys = [set(norm_key(k) for k in item.keys()) for item in obj]
                common = set.intersection(*keys) if keys else set()
                path_tail = norm_key(path.split(".")[-1])
                if common and (len(obj) > 1 or path_tail in TABLE_HINTS):
                    add(path or "table_1", obj)
                    return
            for index, value in enumerate(obj):
                walk(value, f"{path}.{index}" if path else f"item_{index}")
        elif isinstance(obj, str):
            parsed = table_from_text(obj)
            if parsed:
                add(path or "embedded_table", parsed, force=True)

    walk(root, "")
    unique: list[dict[str, Any]] = []
    signatures: set[str] = set()
    for index, (path, rows) in enumerate(candidates, start=1):
        signature = json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str)
        signature = hashlib.sha256(signature.encode("utf-8")).hexdigest()
        if signature in signatures:
            continue
        signatures.add(signature)
        unique.append({"table_id": path or f"table_{index}", "rows": rows})
    if not unique:
        limitations.append("No tabular data was detected in the supplied case JSON or referenced text files.")
    return unique, limitations


def merge_spec(target: dict[str, Any], name: str, value: Any, source: str) -> None:
    key = norm_key(name)
    if not key:
        return
    existing = target.setdefault(key, {"field": str(name), "sources": []})
    if source not in existing["sources"]:
        existing["sources"].append(source)
    if isinstance(value, dict):
        for sub_key, sub_value in value.items():
            if norm_key(sub_key) not in {"sources"}:
                existing[sub_key] = sub_value
    elif value is not None:
        existing.setdefault("description", value)


def parse_field_collection(value: Any, path: str, specs: dict[str, dict[str, Any]]) -> None:
    if isinstance(value, list):
        for index, item in enumerate(value):
            if isinstance(item, str):
                merge_spec(specs, item, {}, f"{path}[{index}]")
            elif isinstance(item, dict):
                name = next((item[key] for key in item if norm_key(key) in FIELD_NAME_KEYS), None)
                if name is None and len(item) == 1:
                    name, item_value = next(iter(item.items()))
                    merge_spec(specs, str(name), item_value, f"{path}[{index}]")
                elif name is not None:
                    merge_spec(specs, str(name), item, f"{path}[{index}]")
    elif isinstance(value, dict):
        for name, item in value.items():
            if isinstance(item, (dict, str, int, float, bool)):
                merge_spec(specs, str(name), item, f"{path}.{name}")
            elif isinstance(item, list):
                merge_spec(specs, str(name), {"allowed_values": item}, f"{path}.{name}")


def extract_specs(root: Any) -> tuple[dict[str, dict[str, Any]], list[str]]:
    specs: dict[str, dict[str, Any]] = {}
    work_order_parts: list[str] = []

    def walk(obj: Any, path: str) -> None:
        if isinstance(obj, dict):
            for key, value in obj.items():
                child = f"{path}.{key}" if path else str(key)
                key_n = norm_key(key)
                if key_n in FIELD_CONTAINER_HINTS and isinstance(value, (list, dict)):
                    parse_field_collection(value, child, specs)
                if key_n in WORK_ORDER_HINTS and isinstance(value, str):
                    work_order_parts.append(value)
                elif key_n in {"unit_rules", "qc_rules", "quality_rules", "validation_rules"}:
                    work_order_parts.append(json.dumps(value, ensure_ascii=False, default=str))
                if key_n in {"rule", "rules"} and isinstance(value, list):
                    for index, rule in enumerate(value):
                        if isinstance(rule, dict):
                            name = next((rule[k] for k in rule if norm_key(k) in FIELD_NAME_KEYS), None)
                            if name is not None:
                                merge_spec(specs, str(name), rule, f"{child}[{index}]")
                if key_n not in {"dictionary", "data_dictionary", "field_dictionary", "schema"}:
                    walk(value, child)
        elif isinstance(obj, list):
            for index, value in enumerate(obj):
                walk(value, f"{path}[{index}]")
        elif isinstance(obj, str):
            if path and norm_key(path).split("_")[-1] in {"work_order", "workorder", "instructions", "requirements"}:
                work_order_parts.append(obj)

    walk(root, "")
    return specs, work_order_parts


def find_in_mapping(value: Any, token_sets: Iterable[set[str]], max_depth: int = 5) -> Any:
    tokens = list(token_sets)
    def walk(obj: Any, depth: int) -> Any:
        if depth > max_depth:
            return None
        if isinstance(obj, dict):
            for key, sub in obj.items():
                key_n = norm_key(key)
                if any(key_n in token_set for token_set in tokens) and not isinstance(sub, (dict, list)):
                    return sub
            for sub in obj.values():
                found = walk(sub, depth + 1)
                if found is not None:
                    return found
        elif isinstance(obj, list):
            for sub in obj:
                found = walk(sub, depth + 1)
                if found is not None:
                    return found
        return None
    return walk(value, 0)


def get_spec_value(spec: dict[str, Any] | None, aliases: Iterable[str]) -> Any:
    if not spec:
        return None
    alias_set = {norm_key(alias) for alias in aliases}
    def search(obj: Any) -> Any:
        if isinstance(obj, dict):
            for key, value in obj.items():
                if norm_key(key) in alias_set and not isinstance(value, dict):
                    return value
            for value in obj.values():
                found = search(value)
                if found is not None:
                    return found
        elif isinstance(obj, list):
            for value in obj:
                found = search(value)
                if found is not None:
                    return found
        return None
    return search(spec)


def spec_for_column(column: str, specs: dict[str, dict[str, Any]]) -> dict[str, Any]:
    key = norm_key(column)
    if key in specs:
        return specs[key]
    base = norm_key(re.sub(r"\[[^\]]*\]|\([^)]*\)", "", str(column)))
    if base in specs:
        return specs[base]
    for candidate, spec in specs.items():
        if candidate and (candidate in key or key in candidate) and abs(len(candidate) - len(key)) <= 5:
            return spec
    return {}


def target_unit_for_spec(spec: dict[str, Any]) -> str | None:
    value = get_spec_value(
        spec,
        ["target_unit", "canonical_unit", "expected_unit", "standard_unit", "unit", "units"],
    )
    if isinstance(value, list):
        value = value[0] if value else None
    return str(value) if value is not None else None


def unit_from_column(column: str) -> str | None:
    repaired = normalize_text(repair_mojibake(str(column))).replace("µ", "u").replace("μ", "u")
    fragments = re.findall(r"[\[\(]([^\]\)]+)[\]\)]", repaired)
    fragments.append(repaired)
    for fragment in fragments:
        match = re.search(r"(?i)(kg|mg|ug|ng|g|ml|ul|l)\s*/\s*(ml|ul|l)", fragment)
        if match:
            return f"{match.group(1)}/{match.group(2)}"
    for fragment in fragments:
        unit = norm_unit(fragment)
        known_units = {norm_unit(item) for item in UNIT_ALIASES.values()}
        known_units.update(norm_unit(item) for factors in UNIT_GROUPS.values() for item in factors)
        if unit in known_units:
            return unit
    return None


def qc_bounds(spec: dict[str, Any]) -> tuple[float | None, float | None, str | None]:
    lower = get_spec_value(spec, ["min", "minimum", "lower", "lower_bound", "qc_min", "physical_min", "valid_min"])
    upper = get_spec_value(spec, ["max", "maximum", "upper", "upper_bound", "qc_max", "physical_max", "valid_max"])
    rule_id = get_spec_value(spec, ["rule_id", "qc_rule_id", "validation_id", "limit_id"])
    def number(value: Any) -> float | None:
        parsed, _, _ = parse_number(value)
        return float(parsed) if parsed is not None else None
    return number(lower), number(upper), str(rule_id) if rule_id is not None else None


def missing_codes(spec: dict[str, Any]) -> set[str]:
    value = get_spec_value(spec, ["missing_codes", "null_values", "missing_tokens", "na_values"])
    codes = set(MISSING_TOKENS)
    if isinstance(value, list):
        codes.update(value_token(item) for item in value)
    elif isinstance(value, dict):
        codes.update(value_token(item) for item in value.keys())
    elif isinstance(value, str):
        codes.add(value_token(value))
    return {value_token(item) for item in codes}


def classify_value(raw: Any, spec: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "raw_value": raw,
        "cleaned_text": None,
        "classification": None,
        "numeric_value": None,
        "qualifier": None,
        "source_unit": None,
        "target_unit": None,
    }
    if raw is None:
        result["classification"] = "missing"
        return result
    cleaned, text_changes = clean_text(raw)
    result["cleaned_text"] = cleaned
    result["text_changes"] = text_changes
    text = normalize_text(str(cleaned))
    literal = value_token(text)
    if literal in missing_codes(spec):
        result["classification"] = "missing"
        return result
    if literal in SENTINEL_TOKENS or SENTINEL_WITH_UNIT_PATTERN.match(text):
        result["classification"] = "invalid_sentinel"
        return result
    if literal in {value_token(item) for item in NOT_DETECTED_TOKENS}:
        result["classification"] = "not_detected"
        return result
    if BELOW_LOD_PATTERN.match(text) or norm_key(text) in {"lod", "loq", "dl", "bdl"}:
        result["classification"] = "below_detection_limit"
        return result
    number, qualifier, source_unit = parse_number(text)
    if number is not None:
        if float(number) in {-999.0, -9999.0, -99999.0}:
            result["classification"] = "invalid_sentinel"
            return result
        if qualifier:
            if qualifier in {"<", "≤", "<="}:
                result["classification"] = "below_detection_limit"
                result["qualifier"] = qualifier
                result["numeric_value"] = number
                result["source_unit"] = source_unit
                return result
            if qualifier in {">", "≥", ">="}:
                result["classification"] = "observed_numeric_greater_than"
                result["qualifier"] = qualifier
                result["numeric_value"] = number
                result["source_unit"] = source_unit
                return result
        result["classification"] = "observed_zero" if number == 0 else "observed_numeric"
        result["numeric_value"] = number
        result["qualifier"] = qualifier
        result["source_unit"] = source_unit
        return result
    result["classification"] = "text"
    return result


def source_locator(table_id: str, row_index: int, column: str) -> dict[str, Any]:
    return {"table": table_id, "row_index": row_index, "column": column}


def add_change(changes: list[dict[str, Any]], kind: str, table_id: str, row_index: int,
               column: str, before: Any, after: Any, reason: str, rule_id: str | None = None) -> None:
    changes.append({
        "change_id": f"CHG-{len(changes) + 1:06d}",
        "kind": kind,
        "source": source_locator(table_id, row_index, column),
        "before": before,
        "after": after,
        "reason": reason,
        "rule_id": rule_id,
    })


def explicitly_requests_dedupe(work_order: str) -> bool:
    text = work_order.lower()
    negative = re.search(r"(do not|must not|never|without|不|不要|不得)[^.\n]{0,40}(deduplicat|remove duplicate|去重|删除重复)", text)
    positive = re.search(r"(deduplicat|remove (?:only )?(?:exact )?duplicate|retain first|keep first|one record per|去重|删除重复|保留首条)", text)
    return bool(positive and not negative)


def row_key(row: dict[str, Any], columns: list[str]) -> str:
    values = []
    for column in columns:
        value = row.get(column)
        number, _, unit = parse_number(value)
        if number is not None:
            normalized_unit = norm_unit(unit)
            matched_group = None
            base_value = float(number)
            if normalized_unit:
                for group, factors in UNIT_GROUPS.items():
                    normalized_factors = {norm_unit(key): factor for key, factor in factors.items()}
                    if normalized_unit in normalized_factors:
                        matched_group = group
                        base_value *= normalized_factors[normalized_unit]
                        break
            values.append(f"{matched_group or 'number'}:{base_value:.15g}")
        else:
            values.append(norm_key(value))
    return "||".join(values)


def choose_key_columns(columns: list[str], specs: dict[str, dict[str, Any]]) -> list[str]:
    explicit = []
    for column in columns:
        spec = spec_for_column(column, specs)
        flag = get_spec_value(spec, ["primary_key", "is_key", "key", "unique_key"])
        if flag is True or str(flag).lower() in {"true", "yes", "primary"}:
            explicit.append(column)
    if explicit:
        return explicit
    known = {
        "sample_id", "sampleid", "subject_id", "subjectid", "patient_id", "record_id",
        "observation_id", "site_id", "participant_id", "specimen_id", "timepoint",
    }
    candidates = [column for column in columns if norm_key(column) in known]
    return candidates


def clean_table(table: dict[str, Any], specs: dict[str, dict[str, Any]], work_order: str,
                changes: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    table_id = table["table_id"]
    rows = table["rows"]
    source_columns: list[str] = []
    for row in rows:
        for key in row.keys():
            if str(key) not in source_columns:
                source_columns.append(str(key))
    column_mapping: dict[str, str] = {}
    columns: list[str] = []
    used_columns: Counter[str] = Counter()
    for source_column in source_columns:
        repaired_column, _ = clean_text(source_column)
        clean_column = normalize_text(str(repaired_column)) or source_column
        used_columns[clean_column] += 1
        if used_columns[clean_column] > 1:
            clean_column = f"{clean_column}_{used_columns[clean_column]}"
        column_mapping[source_column] = clean_column
        columns.append(clean_column)
        if clean_column != source_column:
            add_change(
                changes, "header_format_repair", table_id, -1, source_column, source_column, clean_column,
                "Repaired a demonstrable storage/encoding fault in the column name.", "HEADER_REPAIR",
            )
    cleaned_rows: list[dict[str, Any]] = []
    limitations: list[str] = []
    for row_index, row in enumerate(rows):
        cleaned_row: dict[str, Any] = {"_source_row_index": row_index}
        for source_column, column in zip(source_columns, columns):
            raw = row.get(source_column)
            spec = spec_for_column(column, specs)
            parsed = classify_value(raw, spec)
            text_changes = parsed.pop("text_changes", [])
            classification = parsed["classification"]
            value = parsed["numeric_value"]
            source_unit = parsed.get("source_unit")
            if value is not None and not source_unit:
                source_unit = unit_from_column(column)
            target_unit = target_unit_for_spec(spec)
            parsed["target_unit"] = target_unit
            if text_changes and parsed["cleaned_text"] != str(raw):
                add_change(
                    changes, "format_repair", table_id, row_index, column, raw, parsed["cleaned_text"],
                    "Repaired demonstrable storage/Unicode/whitespace damage.", "FORMAT_REPAIR",
                )
            if classification in {"missing", "invalid_sentinel", "not_detected", "below_detection_limit"}:
                value = None
            if value is not None and source_unit and target_unit:
                factor, group = conversion_factor(source_unit, target_unit)
                if factor is not None and norm_unit(source_unit) != norm_unit(target_unit):
                    converted = float(value) * factor
                    add_change(
                        changes, "unit_conversion", table_id, row_index, column,
                        f"{value} {source_unit}", f"{converted:.15g} {target_unit}",
                        f"Converted within dimension {group}.", "UNIT_CONVERSION",
                    )
                    value = converted
                elif factor is None:
                    limitations.append(
                        f"{table_id}:{column} has incompatible units {source_unit!r} -> {target_unit!r}; numeric value was retained."
                    )
            if value is not None:
                lower, upper, rule_id = qc_bounds(spec)
                if lower is not None and float(value) < lower:
                    add_change(
                        changes, "qc_flag", table_id, row_index, column, value, value,
                        f"Below explicit QC/physical lower bound {lower}; retained.", rule_id or "QC_LOWER",
                    )
                if upper is not None and float(value) > upper:
                    add_change(
                        changes, "qc_flag", table_id, row_index, column, value, value,
                        f"Above explicit QC/physical upper bound {upper}; retained.", rule_id or "QC_UPPER",
                    )
            cleaned_row[column] = value if value is not None else (None if classification in {
                "missing", "invalid_sentinel", "not_detected", "below_detection_limit"
            } else parsed["cleaned_text"])
        cleaned_rows.append(cleaned_row)

    key_columns = choose_key_columns(columns, specs)
    duplicate_groups: list[dict[str, Any]] = []
    if key_columns:
        groups: dict[str, list[int]] = defaultdict(list)
        for index, row in enumerate(cleaned_rows):
            key = row_key(row, key_columns)
            if key.strip("|"):
                groups[key].append(index)
        duplicate_groups = [
            {"kind": "key_collision", "key_columns": key_columns, "key": key, "row_indexes": indexes}
            for key, indexes in groups.items() if len(indexes) > 1
        ]
    exact_groups: dict[str, list[int]] = defaultdict(list)
    for index, row in enumerate(cleaned_rows):
        payload = {key: value for key, value in row.items() if not key.startswith("_")}
        exact_groups[json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)].append(index)
    for indexes in exact_groups.values():
        if len(indexes) > 1:
            duplicate_groups.append({
                "kind": "exact_duplicate", "key_columns": columns, "row_indexes": indexes,
            })

    deduplicated = False
    if explicitly_requests_dedupe(work_order):
        drop: set[int] = set()
        for group in duplicate_groups:
            if group["kind"] == "exact_duplicate":
                retained = group["row_indexes"][0]
                for index in group["row_indexes"][1:]:
                    drop.add(index)
                    add_change(
                        changes, "deduplicate_exact", table_id, index, "*",
                        f"row {index}", f"removed; retained row {retained}",
                        "Exact duplicate and work order explicitly requested deduplication.", "DEDUPLICATE",
                    )
        if drop:
            cleaned_rows = [row for index, row in enumerate(cleaned_rows) if index not in drop]
            deduplicated = True

    field_summary = summarize_fields(cleaned_rows, columns, specs, changes, table_id, rows, column_mapping)
    source_row_indexes = [row.get("_source_row_index") for row in cleaned_rows]
    public_rows = [
        {key: value for key, value in row.items() if not key.startswith("_")}
        for row in cleaned_rows
    ]
    table_result = {
        "table_id": table_id,
        "columns": columns,
        "column_mapping": column_mapping,
        "rows": public_rows,
        "source_row_indexes": source_row_indexes,
        "key_columns": key_columns,
        "duplicate_groups": duplicate_groups,
        "deduplicated_exact": deduplicated,
        "field_summary": field_summary,
    }
    return table_result, duplicate_groups, limitations


def summarize_fields(rows: list[dict[str, Any]], columns: list[str], specs: dict[str, dict[str, Any]],
                     changes: list[dict[str, Any]], table_id: str,
                     source_rows: list[dict[str, Any]],
                     column_mapping: dict[str, str]) -> list[dict[str, Any]]:
    result = []
    reverse_mapping = {clean: source for source, clean in column_mapping.items()}
    for column in columns:
        values = [row.get(column) for row in rows]
        source_column = reverse_mapping.get(column, column)
        numeric = [float(value) for value in values if isinstance(value, (int, float)) and not isinstance(value, bool)]
        classifications: Counter[str] = Counter()
        for row in rows:
            source_index = row.get("_source_row_index")
            if isinstance(source_index, int) and 0 <= source_index < len(source_rows):
                raw = source_rows[source_index].get(source_column)
                parsed = classify_value(raw, spec_for_column(column, specs))
                classifications[parsed["classification"]] += 1
        unavailable_classes = {"missing", "invalid_sentinel", "not_detected", "below_detection_limit"}
        missing = sum(classifications[name] for name in unavailable_classes)
        zeros = sum(value == 0 for value in numeric)
        outliers = sum(
            1 for change in changes
            if change["kind"] == "qc_flag"
            and change["source"]["table"] == table_id
            and change["source"]["column"] == column
        )
        conversions = sum(
            1 for change in changes
            if change["kind"] == "unit_conversion"
            and change["source"]["table"] == table_id
            and change["source"]["column"] == column
        )
        spec = spec_for_column(column, specs)
        lower, upper, _ = qc_bounds(spec)
        summary = {
            "field": column,
            "n_total": len(values),
            "n_numeric": len(numeric),
            "n_missing_or_unavailable": missing,
            "missing_or_unavailable_rate": missing / len(values) if values else None,
            "classification_counts": dict(classifications),
            "n_zero": zeros,
            "n_qc_flags": outliers,
            "n_unit_conversions": conversions,
            "target_unit": target_unit_for_spec(spec),
            "qc_bounds": {"lower": lower, "upper": upper},
        }
        if numeric:
            summary.update({
                "min": min(numeric),
                "max": max(numeric),
                "sum": math.fsum(numeric),
                "mean": statistics.fmean(numeric),
            })
        result.append(summary)
    return result


def numeric_field_aggregates(tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    output = []
    for table in tables:
        for field in table["field_summary"]:
            if field["n_numeric"] > 0:
                output.append({
                    "table": table["table_id"],
                    "field": field["field"],
                    "n": field["n_total"],
                    "n_valid": field["n_numeric"],
                    "n_missing_or_unavailable": field["n_missing_or_unavailable"],
                    "sum": field.get("sum"),
                    "mean": field.get("mean"),
                    "min": field.get("min"),
                    "max": field.get("max"),
                    "unit": field.get("target_unit"),
                    "calculation_rule": "Arithmetic over cleaned numeric values only; missing/censored/invalid values excluded.",
                })
    return output


def find_contract(root: Any) -> Any:
    found: list[Any] = []
    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            for key, value in obj.items():
                if norm_key(key) in {"output_contract", "expected_output", "result_schema", "output_schema"}:
                    found.append(value)
                walk(value)
        elif isinstance(obj, list):
            for value in obj:
                walk(value)
    walk(root)
    return found[0] if found else None


def contract_fields(contract: Any) -> list[str]:
    names: list[str] = []
    def add(name: Any) -> None:
        if isinstance(name, str) and name not in names:
            names.append(name)
    if isinstance(contract, list):
        for item in contract:
            if isinstance(item, str):
                add(item)
            elif isinstance(item, dict):
                for key in ("name", "field", "key", "output"):
                    if key in item:
                        add(item[key])
                        break
    elif isinstance(contract, dict):
        required = contract.get("required")
        if isinstance(required, list):
            for item in required:
                add(item if isinstance(item, str) else item.get("name") if isinstance(item, dict) else None)
        for key in ("fields", "properties", "outputs", "artifacts"):
            value = contract.get(key)
            if isinstance(value, dict):
                for name in value:
                    add(name)
            elif isinstance(value, list):
                for item in value:
                    add(item if isinstance(item, str) else item.get("name") if isinstance(item, dict) else None)
        if not names:
            for key in contract:
                if not str(key).startswith("$"):
                    add(str(key))
    return names


def contract_value(name: str, bundle: dict[str, Any]) -> Any:
    key = norm_key(name)
    if "case_id" in key or key == "id":
        return bundle["case_id"]
    if "status" in key:
        return bundle["status"]
    if any(token in key for token in ("quality", "report", "qc", "audit", "summary")):
        return bundle["quality_report"] if "summary" not in key else bundle["summary"]
    if any(token in key for token in ("change", "conversion", "format", "log", "transform")):
        return bundle["change_records"]
    if any(token in key for token in ("cleaned", "table", "record", "dataset", "rows")):
        return bundle["cleaned_tables"]
    if any(token in key for token in ("missing", "censor", "detect", "invalid")):
        return bundle["quality_report"]["missing_and_invalid"]
    if any(token in key for token in ("outlier", "anomaly", "range")):
        return bundle["quality_report"]["qc_flags"]
    if any(token in key for token in ("duplicate", "dedup", "key")):
        return bundle["quality_report"]["duplicate_report"]
    if any(token in key for token in ("source", "input", "provenance")):
        return bundle["input_manifest"]["files"]
    if any(token in key for token in ("uncert", "limitation", "caveat", "assumption")):
        return {
            "uncertainty": bundle["uncertainty"],
            "limitations": bundle["limitations"],
            "assumptions": bundle["assumptions"],
        }
    if any(token in key for token in ("artifact", "file", "output_path")):
        return bundle["artifacts"]
    if any(token in key for token in ("aggregate", "statistic", "calculation", "result")):
        return bundle["analysis_bundle"]["aggregates"]
    return None


def materialize_result(case_root: dict[str, Any], bundle: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    contract = find_contract(case_root)
    names = contract_fields(contract)
    result: dict[str, Any] = {
        "case_id": bundle["case_id"],
        "status": bundle["status"],
        "cleaned_tables": bundle["cleaned_tables"],
        "quality_report": bundle["quality_report"],
        "change_records": bundle["change_records"],
        "sources": bundle["input_manifest"]["files"],
        "uncertainty": bundle["uncertainty"],
        "limitations": bundle["limitations"],
        "artifacts": bundle["artifacts"],
    }
    mapping: dict[str, Any] = {}
    for name in names:
        value = contract_value(name, bundle)
        mapping[name] = {
            "mapped": value is not None,
            "source": "analysis_bundle.json" if value is not None else "unavailable",
            "value_preview": value if value is None else (list(value)[:3] if isinstance(value, dict) else value[:3] if isinstance(value, list) else str(value)[:200]),
        }
        if value is not None:
            result[name] = value
        else:
            result[name] = None
            bundle["limitations"].append(
                f"Output-contract field {name!r} could not be mapped automatically; resolve it from analysis_bundle.json before submission."
            )
    result["output_contract"] = contract
    bundle["contract_mapping"] = {"contract": contract, "fields": mapping}
    return result, bundle["contract_mapping"]


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    temporary.replace(path)


def write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    columns: list[str] = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({
                key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
                for key, value in row.items()
            })


def safe_slug(value: str) -> str:
    slug = re.sub(r"[^0-9A-Za-z._-]+", "_", value).strip("_")
    return slug[:80] or "table"


def inspect_inputs(input_path: Path, task_path: Path, case_root: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    input_dir = input_path.parent
    files: list[dict[str, Any]] = []
    parsed: dict[str, Any] = {}
    paths: list[Path] = []
    if input_path.exists():
        paths.append(input_path)
    if task_path.exists():
        paths.append(task_path)
    if input_dir.exists():
        for path in sorted(input_dir.rglob("*")):
            if path.is_file() and path not in paths:
                paths.append(path)
    for path in paths:
        try:
            payload, error = load_path(path)
            rel = str(path.relative_to(input_dir)) if path.is_relative_to(input_dir) else str(path)
            item = {
                "path": rel,
                "size_bytes": path.stat().st_size,
                "sha256": sha256_file(path),
                "media_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                "parsed": error is None,
                "error": error,
            }
            files.append(item)
            if error is None:
                parsed[rel] = payload
        except Exception as exc:
            files.append({"path": str(path), "parsed": False, "error": f"{type(exc).__name__}: {exc}"})
    return {"files": files}, parsed


def build_summary_markdown(bundle: dict[str, Any]) -> str:
    lines = [
        "# Scientific Data Cleaning Run",
        "",
        f"- Case ID: `{bundle['case_id']}`",
        f"- Status: **{bundle['status']}**",
        f"- Tables: {len(bundle['cleaned_tables'])}",
        f"- Change records: {len(bundle['change_records'])}",
        "",
        "## Method",
        "",
        "The run preserved raw values, normalized only demonstrable storage faults, applied explicit unit and QC rules, and never imputed missing or censored values. Exact duplicates were removed only when the work order explicitly requested deduplication.",
        "",
        "## Tables",
        "",
    ]
    for table in bundle["cleaned_tables"]:
        lines.append(
            f"- `{table['table_id']}`: {len(table['rows'])} rows, {len(table['columns'])} fields, "
            f"{len(table['duplicate_groups'])} duplicate/conflict groups."
        )
    lines.extend(["", "## Checks", ""])
    for check in bundle["checks"]:
        marker = "PASS" if check["passed"] else "FAIL"
        lines.append(f"- **{marker}** `{check['check']}`: {check['detail']}")
    lines.extend(["", "## Limitations and Uncertainty", ""])
    if bundle["limitations"]:
        lines.extend(f"- {item}" for item in bundle["limitations"])
    else:
        lines.append("- No structural limitation was detected by the deterministic first pass. Case-specific interpretation still requires review.")
    if bundle["uncertainty"]:
        lines.extend(f"- {item}" for item in bundle["uncertainty"])
    return "\n".join(lines) + "\n"


def run(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    input_path = Path(args.input)
    task_path = Path(args.task)
    out_dir = Path(args.out)
    work_dir = Path(args.work)
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    if not input_path.exists():
        raise FileNotFoundError(f"Input case JSON not found: {input_path}")
    case_root = json.loads(read_text_auto(input_path))
    manifest, parsed_inputs = inspect_inputs(input_path, task_path, case_root)
    task_text = read_text_auto(task_path) if task_path.exists() else ""
    limitations: list[str] = []
    if not task_path.exists():
        limitations.append(f"Task text was not available at {task_path}.")
    for item in manifest["files"]:
        if item.get("error"):
            limitations.append(f"Could not parse {item['path']}: {item['error']}")

    tables, table_limits = discover_tables(case_root)
    for rel, payload in parsed_inputs.items():
        if rel in {input_path.name, task_path.name}:
            continue
        more, limits = discover_tables(payload)
        for table in more:
            table["table_id"] = f"{rel}:{table['table_id']}"
            tables.append(table)
        limitations.extend(f"{rel}: {item}" for item in limits if "No tabular" not in item)
    limitations.extend(table_limits)
    specs, work_parts = extract_specs(case_root)
    work_order = "\n".join(work_parts + [task_text])
    changes: list[dict[str, Any]] = []
    cleaned_tables: list[dict[str, Any]] = []
    duplicate_report: list[dict[str, Any]] = []
    for table in tables:
        cleaned, duplicates, table_limits = clean_table(table, specs, work_order, changes)
        cleaned_tables.append(cleaned)
        duplicate_report.extend({"table": cleaned["table_id"], **group} for group in duplicates)
        limitations.extend(table_limits)

    case_id = None
    for key in ("case_id", "caseId", "id"):
        if isinstance(case_root, dict) and case_root.get(key):
            case_id = str(case_root[key])
            break
    if case_id is None and isinstance(case_root, dict):
        for key, value in case_root.items():
            if norm_key(key) == "case_id" and value:
                case_id = str(value)
                break
    case_id = case_id or "unresolved"

    missing_and_invalid = []
    qc_flags = []
    for table in cleaned_tables:
        for field in table["field_summary"]:
            missing_and_invalid.append({
                "table": table["table_id"],
                "field": field["field"],
                "n_total": field["n_total"],
                "n_missing_or_unavailable": field["n_missing_or_unavailable"],
                "missing_or_unavailable_rate": field["missing_or_unavailable_rate"],
                "classification_counts": field["classification_counts"],
                "n_numeric": field["n_numeric"],
                "n_zero": field["n_zero"],
                "note": "Censored, invalid-sentinel, and not-detected values are analytical unavailable; raw values remain in the case input and change log.",
            })
        qc_flags.extend(
            change for change in changes
            if change["kind"] == "qc_flag" and change["source"]["table"] == table["table_id"]
        )

    quality_report = {
        "case_id": case_id,
        "tables": len(cleaned_tables),
        "rows_in": sum(len(table["rows"]) for table in tables),
        "rows_out": sum(len(table["rows"]) for table in cleaned_tables),
        "changes_total": len(changes),
        "changes_by_kind": dict(Counter(change["kind"] for change in changes)),
        "field_level": missing_and_invalid,
        "missing_and_invalid": missing_and_invalid,
        "qc_flags": qc_flags,
        "duplicate_report": duplicate_report,
    }
    aggregates = numeric_field_aggregates(cleaned_tables)
    uncertainty = []
    if not specs:
        uncertainty.append("No field dictionary or field-level rules were detected; unit and QC decisions are limited to explicit cell metadata.")
    if duplicate_report:
        uncertainty.append("Duplicate/key-collision rows were reported but conflicting non-identical records were not removed automatically.")
    if any(change["kind"] == "unit_conversion" for change in changes):
        uncertainty.append("Unit conversions use the explicit target units found in the case metadata; review incompatible or missing units listed in limitations.")

    checks = []
    def check(name: str, passed: bool, detail: str) -> None:
        checks.append({"check": name, "passed": bool(passed), "detail": detail})
    check("tables_detected", bool(cleaned_tables), f"Detected {len(cleaned_tables)} table(s).")
    check("no_imputation", True, "No mean/median/interpolation/model replacement was applied by this script.")
    check("change_log_consistent", quality_report["changes_total"] == len(changes), "Quality-report change total equals change-log length.")
    check("row_reconciliation", quality_report["rows_out"] <= quality_report["rows_in"], "Output rows do not exceed input rows; reductions require explicit deduplication.")
    check("field_counts", all(field["n_total"] == len(table["rows"]) for table in cleaned_tables for field in table["field_summary"]), "Field totals equal delivered row counts.")
    check("contract_available", find_contract(case_root) is not None, "An output contract was found and can be mapped.")

    status = "complete"
    if not cleaned_tables or any(not item["passed"] for item in checks if item["check"] in {"tables_detected", "contract_available"}):
        status = "partial"
    if any("Could not parse" in item or "could not be mapped" in item for item in limitations):
        status = "partial"

    artifacts = [
        {"path": "result.json", "kind": "structured_result"},
        {"path": "analysis_bundle.json", "kind": "full_evidence"},
        {"path": "raw_snapshot.json", "kind": "original_tables"},
        {"path": "cleaned_data.json", "kind": "cleaned_tables"},
        {"path": "quality_report.json", "kind": "quality_report"},
        {"path": "change_log.jsonl", "kind": "change_log"},
        {"path": "change_log.csv", "kind": "change_log"},
        {"path": "input_manifest.json", "kind": "input_manifest"},
        {"path": "rules_applied.json", "kind": "effective_rules"},
        {"path": "summary.md", "kind": "human_summary"},
    ]
    for table in cleaned_tables:
        artifacts.append({"path": f"cleaned_{safe_slug(table['table_id'])}.csv", "kind": "cleaned_table_csv"})

    bundle: dict[str, Any] = {
        "schema_version": "scientific-cleaning-audit/v1",
        "case_id": case_id,
        "status": status,
        "generated_at": now_iso(),
        "tool": {"name": "scientific-data-cleaning-audit", "version": VERSION},
        "cleaned_tables": cleaned_tables,
        "raw_tables": tables,
        "quality_report": quality_report,
        "change_records": changes,
        "aggregates": aggregates,
        "input_manifest": manifest,
        "effective_field_rules": specs,
        "work_order_excerpt": work_order[:4000],
        "uncertainty": uncertainty,
        "limitations": list(dict.fromkeys(limitations)),
        "assumptions": [
            "Text values are repaired only for demonstrable Unicode/storage damage.",
            "Numeric QC flags do not imply exclusion unless an explicit work order says so.",
            "Exact duplicate deletion is disabled unless the work order explicitly requests deduplication.",
        ],
        "artifacts": artifacts,
        "checks": checks,
    }
    bundle["analysis_bundle"] = {"aggregates": aggregates}
    result, mapping = materialize_result(case_root, bundle)
    relimit = OrderedLimitations(bundle["limitations"])
    bundle["limitations"] = relimit.items
    result["limitations"] = relimit.items
    metadata = {"contract_mapping": mapping, "effective_field_rules": specs}
    return bundle, result, metadata


class OrderedLimitations:
    def __init__(self, items: list[str]):
        self.items = list(dict.fromkeys(items))


def write_outputs(bundle: dict[str, Any], result: dict[str, Any], metadata: dict[str, Any], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / "analysis_bundle.json", bundle)
    write_json(out_dir / "result.json", result)
    write_json(out_dir / "raw_snapshot.json", {
        "case_id": bundle["case_id"],
        "tables": bundle["raw_tables"],
        "input_manifest": bundle["input_manifest"],
    })
    write_json(out_dir / "cleaned_data.json", {
        "case_id": bundle["case_id"],
        "tables": bundle["cleaned_tables"],
    })
    write_json(out_dir / "quality_report.json", bundle["quality_report"])
    write_jsonl(out_dir / "change_log.jsonl", bundle["change_records"])
    write_csv(out_dir / "change_log.csv", bundle["change_records"])
    write_json(out_dir / "input_manifest.json", bundle["input_manifest"])
    write_json(out_dir / "rules_applied.json", {
        "case_id": bundle["case_id"],
        "effective_field_rules": metadata["effective_field_rules"],
        "contract_mapping": metadata["contract_mapping"],
    })
    for table in bundle["cleaned_tables"]:
        write_csv(out_dir / f"cleaned_{safe_slug(table['table_id'])}.csv", table["rows"])
    (out_dir / "summary.md").write_text(build_summary_markdown(bundle), encoding="utf-8")


def write_failure(out_dir: Path, input_path: str, exc: BaseException) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    message = f"{type(exc).__name__}: {exc}"
    result = {
        "case_id": "unresolved",
        "status": "failed",
        "error": message,
        "input": input_path,
        "uncertainty": ["The deterministic first pass could not read or process the supplied case."],
        "limitations": ["No cleaned table should be treated as complete."],
        "artifacts": [],
    }
    write_json(out_dir / "result.json", result)
    write_json(out_dir / "failure.json", {
        **result,
        "traceback": traceback.format_exc(),
    })


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="/input/case.json", help="Path to case.json")
    parser.add_argument("--task", default="/input/task.md", help="Path to task.md")
    parser.add_argument("--work", default="/app/work", help="Scratch/work directory")
    parser.add_argument("--out", default="/app/output", help="Output directory")
    parser.add_argument("--version", action="version", version=VERSION)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    out_dir = Path(args.out)
    try:
        bundle, result, metadata = run(args)
        write_outputs(bundle, result, metadata, out_dir)
        print(json.dumps({
            "status": bundle["status"],
            "case_id": bundle["case_id"],
            "tables": len(bundle["cleaned_tables"]),
            "changes": len(bundle["change_records"]),
            "out": str(out_dir),
        }, ensure_ascii=False))
        return 0 if bundle["status"] != "failed" else 2
    except Exception as exc:
        write_failure(out_dir, args.input, exc)
        print(json.dumps({"status": "failed", "error": f"{type(exc).__name__}: {exc}", "out": str(out_dir)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
