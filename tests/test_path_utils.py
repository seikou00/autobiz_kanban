"""Regression tests for cross-platform path identity and containment."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from hooks.code_shell_analysis import analyze_script
from hooks.path_utils import absolute_path, normalize_path, path_within, resolve_path, same_path


class PathUtilsTest(unittest.TestCase):
    def test_windows_drive_and_git_bash_spellings_are_equivalent(self) -> None:
        expected = "d:/code/lu83.10_finappoint"
        for value in (
            r"D:\CODE\LU83.10_FinAppoint",
            "d:/code/lu83.10_finappoint",
            "/d/code/LU83.10_FinAppoint",
        ):
            with self.subTest(value=value):
                self.assertEqual(normalize_path(value), expected)
                self.assertTrue(absolute_path(value))
        self.assertEqual(normalize_path("D:\\"), "d:/")
        self.assertEqual(normalize_path("D:/"), "d:/")
        self.assertEqual(normalize_path("/d/"), "d:/")

    def test_drive_relative_path_is_not_absolute(self) -> None:
        self.assertFalse(absolute_path("D:relative"))
        self.assertEqual(normalize_path("D:relative"), "d:relative")

    def test_component_boundary_and_relative_resolution(self) -> None:
        self.assertTrue(path_within("d:/repo-a/module", "D:\\REPO-A"))
        self.assertFalse(path_within("d:/repo-ab", "D:\\REPO-A"))
        self.assertEqual(resolve_path("module", "D:/"), "d:/module")

    def test_shell_cd_handles_drive_root_and_backslash_spellings(self) -> None:
        analysis = analyze_script('cd "D:\\CODE\\Repo" && mvn compile', r"D:\\")
        self.assertEqual(analysis.issues, [])
        self.assertEqual(analysis.invocations[0].cwd, "d:/code/repo")

    def test_posix_case_is_preserved(self) -> None:
        self.assertEqual(normalize_path("/tmp/CaseSensitive"), Path("/tmp/CaseSensitive").resolve().as_posix())
        self.assertFalse(path_within("/tmp/CaseSensitive/module", "/tmp/casesensitive"))

    def test_samefile_fallback_and_symlink_containment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "Repo"
            root.mkdir()
            child = root / "module"
            child.mkdir()
            alias = Path(directory) / "alias"
            try:
                alias.symlink_to(root, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"symlinks unavailable: {exc}")
            self.assertTrue(same_path(alias, root))
            self.assertTrue(path_within(alias / "module", root))


if __name__ == "__main__":
    unittest.main()
