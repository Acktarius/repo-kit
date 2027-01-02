"""Black-box tests for the distributable AF/AV checker."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = (
    ROOT
    / "modules"
    / "base"
    / "files"
    / ".cursor"
    / "skills"
    / "af-av"
    / "scripts"
    / "af_av_check.py"
)

AF_CHAIN = """\
# Analyse fonctionnelle

| ID | Type | Definition | AI weight | Human weight | Effective weight | Depends on | Rationale |
| --- | --- | --- | --- | --- | --- | --- | --- |
| FP1 | FP | Serve the user | 5 |  | 5 | FC1 | fails if unmet |
| FC1 | FC | Keep state | 3 |  | 3 | FC2 | |
| FC2 | FC | Store bytes | 2 |  | 2 | EXT:os | |
| FC3 | FC | Side constraint | 3 |  | 3 | FP1 | |
| FC9 | FC | Unrelated extra | 2 |  | 2 |  | |
"""

AV_OK = """\
# Analyse de la valeur

## Criteria

| ID | Criterion | From function | Weight |
| --- | --- | --- | --- |
| C1 | Serve the user | FP1 | 5 |
| C2 | Store bytes | FC2 | 2 |

## Alternatives

| ID | Alternative | Notes |
| --- | --- | --- |
| A1 | Current choice | |
| A2 | Do nothing | |

## Scoring (1-5, proposed scores marked)

| Criterion | Weight | A1 | A2 |
| --- | --- | --- | --- |
| C1 | 5 | 4 | 3 |
| C2 | 2 | 5 | 1 |
| **Total** | | 30 | 17 |

## Cost and value

| Alternative | Cost estimate | Weighted score | Value / cost |
| --- | --- | --- | --- |
| A1 | 2 | 30 | 15 |
| A2 | 1 | 17 | 17 |
"""


class AfAvCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.af = self.tmp / "af.md"
        self.av = self.tmp / "av.md"

    def tearDown(self) -> None:
        for path in sorted(self.tmp.rglob("*"), reverse=True):
            if path.is_file() or path.is_symlink():
                path.unlink()
            elif path.is_dir():
                path.rmdir()
        self.tmp.rmdir()

    def write_af(self, text: str = AF_CHAIN) -> None:
        self.af.write_text(text, encoding="utf-8")

    def write_av(self, text: str = AV_OK) -> None:
        self.av.write_text(text, encoding="utf-8")

    def run_check(self, *args: str) -> subprocess.CompletedProcess[str]:
        cmd = [
            "python3",
            str(SCRIPT),
            "--af",
            str(self.af),
            "--av",
            str(self.av),
            *args,
        ]
        return subprocess.run(cmd, capture_output=True, text=True, check=False)

    def test_valid_af_without_av_passes(self) -> None:
        self.write_af()
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("AV file absent", result.stdout)
        self.assertIn("OK: 5 functions", result.stdout)

    def test_validate_only_does_not_modify_files(self) -> None:
        stale = AF_CHAIN.replace("| 5 |  | 5 | FC1 |", "| 5 |  | 1 | FC1 |")
        self.write_af(stale)
        before = self.af.read_bytes()
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("stale Effective weight", result.stdout)
        self.assertEqual(self.af.read_bytes(), before)

    def test_write_refreshes_effective_weight_only(self) -> None:
        text = AF_CHAIN.replace("| 3 |  | 3 | FC2 |", "| 3 | 4 | 3 | FC2 |")
        self.write_af(text)
        result = self.run_check("--write")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        updated = self.af.read_text(encoding="utf-8")
        self.assertIn("| FC1 | FC | Keep state | 3 | 4 | 4 | FC2 |", updated)
        self.assertIn("| FP1 | FP | Serve the user | 5 |  | 5 | FC1 |", updated)
        self.assertIn("<!-- af-av:mermaid:start -->", updated)
        again = self.run_check()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)

    def test_human_weight_wins(self) -> None:
        text = AF_CHAIN.replace("| FC2 | FC | Store bytes | 2 |  | 2 | EXT:os |",
                                "| FC2 | FC | Store bytes | 2 | 4 | 4 | EXT:os |")
        self.write_af(text)
        result = self.run_check("--functions", "FC2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(result.stdout, r"FC2\tFC\t4\tselected")

    def test_duplicate_and_invalid_ids(self) -> None:
        self.write_af(
            AF_CHAIN.replace("| FC9 | FC | Unrelated extra | 2 |  | 2 |  | |",
                             "| FC9 | FC | Unrelated extra | 2 |  | 2 |  | |\n"
                             "| FC9 | FC | Duplicate | 2 |  | 2 |  | |\n"
                             "| BAD | FC | Bad id | 2 |  | 2 |  | |")
        )
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("duplicate ID FC9", result.stdout)
        self.assertIn("invalid function ID", result.stdout)

    def test_bad_weight_and_unknown_dependency(self) -> None:
        self.write_af(
            AF_CHAIN.replace("| FC2 | FC | Store bytes | 2 |  | 2 | EXT:os |",
                             "| FC2 | FC | Store bytes | 9 |  | 9 | FC8 |")
        )
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("weight must be an integer 1-5", result.stdout)
        self.assertIn("unknown ID FC8", result.stdout)

    def test_cycle_is_reported(self) -> None:
        self.write_af(AF_CHAIN.replace("| FC2 | FC | Store bytes | 2 |  | 2 | EXT:os |",
                                       "| FC2 | FC | Store bytes | 2 |  | 2 | FP1 |"))
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("dependency cycle", result.stdout)

    def test_transitive_dependents_and_critical_gate(self) -> None:
        self.write_af()
        result = self.run_check("--functions", "FC2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Selected: FC2", result.stdout)
        self.assertNotIn("Blocks-on-conflict", result.stdout)
        self.assertRegex(
            result.stdout,
            r"FP1\tFP\t5\tdependent-transitive\tFC1\tFC3\tyes\tFP1 \(w5\)\tFP1 --> FC1 --> FC2",
        )
        self.assertRegex(
            result.stdout,
            r"FC2\tFC\t2\tselected\t-\tFC1\tyes\tFP1 \(w5\) via FP1 --> FC1 --> FC2\tFC2",
        )
        self.assertIn("FC3\tFC\t3\tdependent-transitive", result.stdout)
        self.assertNotRegex(result.stdout, r"(?m)^FC9\t")

    def test_transitive_dependencies_stay_directional(self) -> None:
        self.write_af()
        result = self.run_check("--functions", "FP1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("FC2\tFC\t2\tdepends-on-transitive", result.stdout)
        self.assertIn("FC3\tFC\t3\tdependent", result.stdout)
        self.assertNotRegex(result.stdout, r"(?m)^FC9\t")

    def test_does_not_walk_connected_component(self) -> None:
        self.write_af(
            AF_CHAIN.replace(
                "| FC9 | FC | Unrelated extra | 2 |  | 2 |  | |",
                "| FC8 | FC | Sibling dependency | 2 |  | 2 |  | |\n"
                "| FC9 | FC | Unrelated extra | 2 |  | 2 |  | |",
            ).replace("| FP1 | FP | Serve the user | 5 |  | 5 | FC1 | fails if unmet |",
                      "| FP1 | FP | Serve the user | 5 |  | 5 | FC1, FC8 | fails if unmet |")
        )
        result = self.run_check("--functions", "FC2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("FP1\tFP\t5\tdependent-transitive", result.stdout)
        self.assertNotRegex(result.stdout, r"(?m)^FC8\t")
        self.assertNotRegex(result.stdout, r"(?m)^FC9\t")

    def test_low_weight_without_critical_dependent(self) -> None:
        self.write_af(
            """\
| ID | Type | Definition | AI weight | Human weight | Effective weight | Depends on | Rationale |
| --- | --- | --- | --- | --- | --- | --- | --- |
| FP1 | FP | Serve the user | 3 |  | 3 | FC2 | |
| FC2 | FC | Store bytes | 2 |  | 2 |  | |
"""
        )
        result = self.run_check("--functions", "FC2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(result.stdout, r"FC2\tFC\t2\tselected\t-\tFP1\tno\t-")

    def test_external_elements_are_not_functions(self) -> None:
        self.write_af()
        result = self.run_check("--functions", "EXT:os")
        self.assertEqual(result.returncode, 1)
        self.assertIn("unknown function(s): EXT:os", result.stdout)

    def test_missing_af_with_av_does_not_pass_gate(self) -> None:
        self.write_av()
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing AF basis", result.stdout)
        self.assertIn("function-weight gate cannot pass", result.stdout)

    def test_valid_av_totals(self) -> None:
        self.write_af()
        self.write_av()
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_av_unknown_and_missing_function_refs(self) -> None:
        self.write_af()
        self.write_av(AV_OK.replace("| C2 | Store bytes | FC2 | 2 |",
                                    "| C2 | Store bytes |  | 2 |"))
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing From function", result.stdout)

        self.write_av(AV_OK.replace("| C2 | Store bytes | FC2 | 2 |",
                                    "| C2 | Store bytes | FC8 | 2 |"))
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("unknown function FC8", result.stdout)

    def test_av_weight_must_match_af_mapping(self) -> None:
        self.write_af()
        self.write_av(AV_OK.replace("| C1 | Serve the user | FP1 | 5 |",
                                    "| C1 | Serve the user | FP1 | 3 |"))
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not match AF mapping", result.stdout)

    def test_blank_scores_are_not_zero(self) -> None:
        self.write_af()
        self.write_av(
            AV_OK.replace("| C2 | 2 | 5 | 1 |", "| C2 | 2 |  | 1 |").replace(
                "| **Total** | | 30 | 17 |", "| **Total** | | 20 | 17 |"
            )
        )
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("blanks are not zero", result.stdout)

    def test_wrong_weighted_total(self) -> None:
        self.write_af()
        self.write_av(AV_OK.replace("| **Total** | | 30 | 17 |", "| **Total** | | 99 | 17 |"))
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not match weighted total 30", result.stdout)

    def test_missing_scoring_criterion_cannot_complete_total(self) -> None:
        self.write_af()
        self.write_av(
            AV_OK.replace("| C2 | 2 | 5 | 1 |\n", "").replace(
                "| **Total** | | 30 | 17 |", "| **Total** | | 20 | 15 |"
            ).replace("| A1 | 2 | 30 | 15 |", "| A1 | 2 | 20 | 10 |").replace(
                "| A2 | 1 | 17 | 17 |", "| A2 | 1 | 15 | 15 |"
            )
        )
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing criterion C2", result.stdout)
        self.assertIn("blanks are not zero", result.stdout)

    def test_unknown_scoring_criterion_is_rejected(self) -> None:
        self.write_af()
        self.write_av(AV_OK.replace("| C2 | 2 | 5 | 1 |", "| C9 | 2 | 5 | 1 |"))
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("unknown criterion ID", result.stdout)
        self.assertIn("missing criterion C2", result.stdout)

    def test_duplicate_scoring_criterion_is_rejected(self) -> None:
        self.write_af()
        self.write_av(AV_OK.replace("| C2 | 2 | 5 | 1 |", "| C1 | 5 | 4 | 3 |\n| C2 | 2 | 5 | 1 |"))
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("duplicate criterion C1", result.stdout)

    def test_invalid_scoring_weight_is_rejected(self) -> None:
        self.write_af()
        self.write_av(AV_OK.replace("| C1 | 5 | 4 | 3 |", "| C1 | 9 | 4 | 3 |"))
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("av scoring C1: weight must be an integer 1-5", result.stdout)

        self.write_av(AV_OK.replace("| C1 | 5 | 4 | 3 |", "| C1 |  | 4 | 3 |"))
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("av scoring C1: weight must be an integer 1-5", result.stdout)

        self.write_av(AV_OK.replace("| C2 | 2 | 5 | 1 |", "| C2 | 4 | 5 | 1 |"))
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not match criteria weight 2", result.stdout)

    def test_unknown_score_cannot_complete_total(self) -> None:
        self.write_af()
        self.write_av(
            AV_OK.replace("| C2 | 2 | 5 | 1 |", "| C2 | 2 | unknown | 1 |").replace(
                "| **Total** | | 30 | 17 |", "| **Total** | | 20 | 17 |"
            )
        )
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("blanks are not zero", result.stdout)

    def test_function_mapped_to_two_criteria_is_double_counting(self) -> None:
        self.write_af()
        self.write_av(
            AV_OK.replace("| C2 | Store bytes | FC2 | 2 |",
                          "| C2 | Store bytes | FP1 | 5 |")
            .replace("| C2 | 2 | 5 | 1 |", "| C2 | 5 | 5 | 1 |")
            .replace("| **Total** | | 30 | 17 |", "| **Total** | | 45 | 20 |")
            .replace("| A1 | 2 | 30 | 15 |", "| A1 | 2 | 45 | 22.5 |")
            .replace("| A2 | 1 | 17 | 17 |", "| A2 | 1 | 20 | 20 |")
        )
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("already mapped", result.stdout)

    def test_malformed_row(self) -> None:
        self.write_af(
            AF_CHAIN.replace(
                "| FC9 | FC | Unrelated extra | 2 |  | 2 |  | |",
                "| FC9 | FC | Unrelated extra | 2 |",
            )
        )
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("malformed row", result.stdout)


if __name__ == "__main__":
    unittest.main()
