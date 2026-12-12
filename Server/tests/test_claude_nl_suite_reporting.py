"""Exercise the manual workflow's actual reporting steps without Unity or Claude."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest
import yaml


WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/claude-nl-suite.yml"
REQUIRED_IDS = (
    [f"NL-{i}" for i in range(5)]
    + [f"T-{letter}" for letter in "ABCDEFGHIJ"]
    + [f"GO-{i}" for i in range(11)]
)
DASH = "\u2014"


def testcase(test_id, outcome=None):
    case = ET.Element("testcase", name=f"{test_id} - fixture", classname="UnityMCP.NL-T")
    if outcome:
        node = ET.SubElement(case, outcome, message=f"fixture {outcome}")
        node.text = f"{outcome} evidence"
    return ET.tostring(case, encoding="unicode")


@pytest.fixture(scope="module")
def reporting_steps():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return {step["name"]: step["run"] for step in workflow["jobs"]["nl-suite"]["steps"] if "run" in step}


@pytest.fixture
def run_report(tmp_path, reporting_steps):
    reports = tmp_path / "reports"
    (reports / "_staging").mkdir(parents=True)
    helper = WORKFLOW.parents[2] / "tools/claude_nl_results.py"
    (tmp_path / "tools").mkdir()
    shutil.copyfile(helper, tmp_path / "tools" / helper.name)
    env = {
        "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
        "JUNIT_OUT": "reports/junit-nl-suite.xml",
        "MD_OUT": "reports/junit-nl-suite.md",
        "GITHUB_STEP_SUMMARY": str(tmp_path / "job-summary.md"),
    }

    def run_step(name):
        return subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", reporting_steps[name]],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def build(overrides=None, omitted=()):
        skeleton = run_step("Create report skeletons")
        assert skeleton.returncode == 0, skeleton.stderr
        fragments = {f"{tid}_results.xml": testcase(tid) for tid in REQUIRED_IDS if tid not in omitted}
        fragments.update(overrides or {})
        for filename, xml in fragments.items():
            (reports / filename).write_text(xml, encoding="utf-8")
        for name in ("Re-assert T coverage (post-retry)", "Assert T coverage (after promotion)"):
            result = run_step(name)
            missing_t = any(tid.startswith("T-") and f"_staging/{tid}_results.xml" not in fragments for tid in omitted)
            assert result.returncode == int(missing_t), f"{name}: {result.stdout}\n{result.stderr}"
        for name in (
            "Canonicalize testcase names (NL/T prefixes)",
            "Backfill missing NL/T tests (fail placeholders)",
            "Normalize/assemble JUnit in-place (single file)",
            "Guard: ensure GO fragments merged into JUnit",
            "Build markdown summary from JUnit",
        ):
            result = run_step(name)
            assert result.returncode == 0, f"{name}: {result.stdout}\n{result.stderr}"
        gate = run_step("Fail CI if NL/T incomplete or failed")
        summary = run_step("NL/T details -> Job Summary")
        assert summary.returncode == 0, summary.stderr
        return (
            ET.parse(reports / "junit-nl-suite.xml").getroot().find("testsuite"),
            (reports / "junit-nl-suite.md").read_text(encoding="utf-8"),
            gate,
            (tmp_path / "job-summary.md").read_text(encoding="utf-8"),
        )

    return build


@pytest.mark.parametrize(
    ("outcome", "counts", "badge", "expected_exit"),
    [
        (None, (0, 0, 0), "PASS", 0),
        ("skipped", (0, 0, 1), "SKIPPED", 1),
        ("failure", (1, 0, 0), "FAIL", 1),
        ("error", (0, 1, 0), "FAIL", 1),
    ],
)
def test_required_outcomes_reach_counts_reports_and_gate(run_report, outcome, counts, badge, expected_exit):
    suite, markdown, gate, job_summary = run_report({"NL-0_results.xml": testcase("NL-0", outcome)})
    failures, errors, skipped = counts
    assert suite.get("tests") == "26"
    assert tuple(int(suite.get(key)) for key in ("failures", "errors", "skipped")) == counts
    assert f"Totals: {26 - failures - errors - skipped} passed, {failures + errors} failed, {skipped} skipped, 26 total" in markdown
    assert f"### NL-0 {DASH} fixture {DASH} {badge}" in markdown
    assert gate.returncode == expected_exit, gate.stdout + gate.stderr
    if outcome:
        assert "- [ ] NL-0" in markdown
        assert f"- Message: fixture {outcome}" in markdown
        assert f"- Detail: {outcome} evidence" in markdown
        assert badge in job_summary
        assert "All tests passed" not in job_summary
        assert "NL-0" in gate.stdout
        if outcome == "skipped":
            assert f"- [ ] NL-0 {DASH} fixture (skipped)" in markdown
            assert "Skipped required NL/T tests in JUnit: NL-0" in gate.stdout
    else:
        assert "- [x] NL-0" in markdown
        assert "All tests passed" in job_summary


def test_empty_skip_element_fails_the_required_case_gate(run_report):
    suite, markdown, gate, job_summary = run_report({"NL-0_results.xml": "<testcase><skipped/></testcase>"})
    assert suite.get("skipped") == "1"
    assert "25 passed, 0 failed, 1 skipped, 26 total" in markdown
    assert "- [ ] NL-0 (skipped)" in job_summary
    assert f"### NL-0 {DASH} SKIPPED" in job_summary
    assert "All tests passed" not in job_summary
    assert gate.returncode == 1
    assert "Skipped required NL/T tests in JUnit: NL-0" in gate.stdout


@pytest.mark.parametrize(
    "alias, outcome, badge",
    [
        ("NL-00", "skipped", "SKIPPED"),  # Passing alias sorts before the skipped case.
        ("NL0", "skipped", "SKIPPED"),    # Same evidence in the opposite order.
        ("NL-00", "failure", "FAIL"),
        ("NL-00", None, "PASS"),
    ],
)
def test_duplicate_required_id_is_ambiguous_in_either_order(run_report, alias, outcome, badge):
    suite, markdown, gate, job_summary = run_report({
        f"{alias}_results.xml": '<testcase name="alias"/>',
        "NL-0_results.xml": testcase("NL-0", outcome),
    })
    assert suite.get("tests") == "27"
    assert suite.get("skipped") == ("1" if outcome == "skipped" else "0")
    assert suite.get("failures") == ("1" if outcome == "failure" else "0")
    assert gate.returncode == 1, gate.stdout + gate.stderr
    assert "Duplicate required test IDs in JUnit: NL-0" in gate.stdout
    assert "- [ ] NL-0 (duplicate" in job_summary
    assert "- [x] NL-0" not in job_summary
    assert "All tests passed" not in job_summary
    assert f"### NL-0 {DASH} alias {DASH} PASS" in markdown
    assert f"### NL-0 {DASH} fixture {DASH} {badge}" in markdown
    if outcome:
        assert f"- Message: fixture {outcome}" in job_summary


@pytest.mark.parametrize(
    "fragment",
    [
        "<testsuite>" + testcase("NL-0") + testcase("NL-0", "failure") + "</testsuite>",
        "<testsuite>" + testcase("NL-0") + "</testsuite>",
        "<testsuite/>",
    ],
    ids=["pass-then-failure", "wrapped-case", "no-cases"],
)
def test_fragment_contract_violation_is_not_silently_accepted(run_report, tmp_path, fragment):
    suite, markdown, gate, job_summary = run_report({"NL-0_results.xml": fragment})
    case = next(tc for tc in suite.findall("testcase") if tc.get("name").startswith("NL-0"))
    assert case.find("failure") is not None
    assert "malformed fragment" in markdown
    assert "exactly one <testcase> root" in markdown
    assert "malformed fragment" in job_summary
    assert gate.returncode == 1, gate.stdout + gate.stderr
    assert (tmp_path / "reports/NL-0_results.xml").read_text(encoding="utf-8") == fragment
    assert "reports/NL-0_results.xml" in case.findtext("failure")


def test_concatenated_cases_preserve_original_and_fail(run_report, tmp_path):
    fragment = testcase("NL-0") + testcase("NL-0", "failure")
    suite, markdown, gate, job_summary = run_report({"NL-0_results.xml": fragment})
    assert suite.get("failures") == "1"
    assert "malformed xml" in markdown
    assert "malformed xml" in job_summary
    assert gate.returncode == 1
    assert (tmp_path / "reports/NL-0_results.xml").read_text(encoding="utf-8") == fragment


@pytest.mark.parametrize("outcome", ["skipped", "failure"])
def test_staged_nonpass_is_not_shadowed_by_a_primary_pass(run_report, outcome):
    suite, markdown, gate, job_summary = run_report({
        "_staging/GO-10_results.xml": testcase("GO-10", outcome),
    })
    assert suite.get("tests") == "27"
    assert suite.get("skipped" if outcome == "skipped" else "failures") == "1"
    assert "- [ ] GO-10 (duplicate: 2 results)" in markdown
    assert f"- Message: fixture {outcome}" in job_summary
    assert "All tests passed" not in job_summary
    assert gate.returncode == 1
    assert "Duplicate required test IDs in JUnit: GO-10" in gate.stdout


@pytest.mark.parametrize("outcome", [None, "skipped"])
def test_staged_results_are_not_replaced_by_backfill(run_report, outcome):
    suite, markdown, gate, job_summary = run_report(
        {"_staging/T-J_results.xml": testcase("T-J", outcome)},
        omitted=("T-J",),
    )
    assert suite.get("tests") == "26"
    assert suite.get("skipped") == ("1" if outcome else "0")
    assert suite.get("failures") == "0"
    assert "not produced" not in markdown
    if outcome:
        assert "fixture skipped" in job_summary
        assert gate.returncode == 1
        assert "Skipped required NL/T tests in JUnit: T-J" in gate.stdout
    else:
        assert "All tests passed" in job_summary
        assert gate.returncode == 0


def test_originals_in_both_fragment_directories_are_uploaded():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["nl-suite"]["steps"]
    upload = next(step for step in steps if step.get("name", "").startswith("Upload artifacts"))
    assert upload["if"] == "always()"
    assert {"reports/*_results.xml", "reports/_staging/*_results.xml"} <= set(upload["with"]["path"].splitlines())


def test_missing_required_case_is_backfilled_as_failure(run_report):
    suite, markdown, gate, job_summary = run_report(omitted=("T-J",))
    assert suite.get("tests") == "26"
    assert suite.get("failures") == "1"
    assert "not produced" in markdown
    assert "not produced" in job_summary
    assert gate.returncode == 1
    assert "T-J" in gate.stdout


def test_unrelated_output_cannot_supply_a_missing_required_case(run_report):
    suite, markdown, gate, job_summary = run_report(
        {"extra_results.xml": '<testcase name="unmapped"><system-out>did not run NL-0</system-out></testcase>'},
        omitted=("NL-0",),
    )
    assert suite.get("failures") == "1"
    assert "not produced" in markdown
    assert "- [ ] NL-0 (fail)" in job_summary
    assert "All tests passed" not in job_summary
    assert gate.returncode == 1
    assert "NL-0" in gate.stdout


def test_unmapped_skipped_case_is_displayed_without_passing_badge(run_report):
    suite, markdown, gate, job_summary = run_report({"extra_results.xml": testcase("unmapped", "skipped")})
    assert suite.get("tests") == "27"
    assert suite.get("skipped") == "1"
    assert re.search(r"### unmapped - fixture .* SKIPPED", markdown)
    assert "All tests passed" not in job_summary
    assert gate.returncode == 0, "Only required cases determine the final required-case gate"
