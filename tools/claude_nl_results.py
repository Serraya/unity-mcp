"""Shared result rules for the manually dispatched Claude NL/T/GO suite."""

from pathlib import Path
import re
import xml.etree.ElementTree as ET


REQUIRED_IDS = (
    *(f"NL-{i}" for i in range(5)),
    *(f"T-{letter}" for letter in "ABCDEFGHIJ"),
    *(f"GO-{i}" for i in range(11)),
)
CASE_ID = re.compile(r"\b(NL-\d+|T-[A-Z]|GO-\d+)\b")


def fragment_paths() -> list[Path]:
    # Both locations are accepted by the coverage checks. Equal basenames
    # are separate evidence, not permission to discard one result.
    return sorted(Path("reports").glob("*_results.xml")) + sorted(
        Path("reports/_staging").glob("*_results.xml")
    )


def id_from_filename(path: Path) -> str | None:
    match = re.fullmatch(r"(NL|GO)-?(\d+)_results\.xml", path.name, re.I)
    if match:
        return f"{match[1].upper()}-{int(match[2])}"
    match = re.fullmatch(r"T-?([A-J])_results\.xml", path.name, re.I)
    return f"T-{match[1].upper()}" if match else None


def id_from_case(case: ET.Element) -> str | None:
    # Free-form system-out can mention other tests; it never proves their execution.
    match = CASE_ID.match(case.get("name", "").strip())
    return match[1] if match else None


def outcome(case: ET.Element) -> str:
    for tag in ("error", "failure", "skipped"):
        if case.find(tag) is not None:
            return tag
    return "passed"


def badge(case: ET.Element) -> str:
    return {"passed": "PASS", "skipped": "SKIPPED"}.get(outcome(case), "FAIL")


def required_results(cases: list[ET.Element]) -> dict[str, list[ET.Element]]:
    """Keep all occurrences so an alias cannot mask a skip or failure."""
    results = {tid: [] for tid in REQUIRED_IDS}
    for case in cases:
        tid = id_from_case(case)
        if tid in results:
            results[tid].append(case)
    return results


def required_status(matches: list[ET.Element]) -> str:
    if not matches:
        return "MISSING"
    if len(matches) != 1:
        return "DUPLICATE"
    return badge(matches[0])
