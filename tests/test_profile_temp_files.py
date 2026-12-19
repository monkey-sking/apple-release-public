"""Regression tests for safe temporary decoded provisioning profile handling."""
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXED_TMP_PLIST = Path("/tmp/apple_release_profile.plist")


class ProfileTempFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work_dir = Path(self.temp.name)
        self.fake_home = self.work_dir / "fake_home"
        self.stub_bin = self.work_dir / "stub_bin"
        self.tmpdir = self.work_dir / "tmpdir"
        self.log_file = self.work_dir / "security.log"
        self.stub_bin.mkdir()
        self.tmpdir.mkdir()

        self.mobiledevice_dir = (
            self.fake_home / "Library/MobileDevice/Provisioning Profiles"
        )
        self.xcode_dir = (
            self.fake_home / "Library/Developer/Xcode/UserData/Provisioning Profiles"
        )
        self.mobiledevice_dir.mkdir(parents=True)
        self.xcode_dir.mkdir(parents=True)
        (self.mobiledevice_dir / "b-second.mobileprovision").write_text("dummy-b\n")
        (self.mobiledevice_dir / "a-first.provisionprofile").write_text("dummy-a\n")
        (self.xcode_dir / "c-xcode.mobileprovision").write_text("dummy-c\n")

    def _write_stub_security(self, cms_exit_code=0):
        stub = self.stub_bin / "security"
        stub.write_text(
            "#!/bin/bash\n"
            "set -euo pipefail\n"
            f'printf "%s\\n" "$*" >> "{self.log_file}"\n'
            'if [[ "${1:-}" == "cms" ]]; then\n'
            '  out_path=""\n'
            "  shift\n"
            "  while [[ $# -gt 0 ]]; do\n"
            '    if [[ "$1" == "-o" ]]; then\n'
            '      out_path="${2:-}"\n'
            "      shift 2\n"
            "      continue\n"
            "    fi\n"
            "    shift\n"
            "  done\n"
            '  if [[ -z "$out_path" ]]; then\n'
            '    echo "missing -o output path" >&2\n'
            "    exit 99\n"
            "  fi\n"
            '  printf "<plist><dict><key>UUID</key><string>TEST-UUID</string></dict></plist>\\n" > "$out_path"\n'
            f"  exit {cms_exit_code}\n"
            "fi\n"
            "exit 0\n"
        )
        stub.chmod(0o755)

    def _base_env(self):
        return dict(
            os.environ,
            PATH=f"{self.stub_bin}:{os.environ.get('PATH', '')}",
            HOME=str(self.fake_home),
            TMPDIR=str(self.tmpdir),
            APPLE_RELEASE_HOME=str(ROOT),
        )

    def _install_fixed_tmp_symlink(self, target):
        if FIXED_TMP_PLIST.exists() or FIXED_TMP_PLIST.is_symlink():
            self.skipTest(f"{FIXED_TMP_PLIST} already exists on host")
        FIXED_TMP_PLIST.symlink_to(target)
        self.addCleanup(lambda: FIXED_TMP_PLIST.unlink(missing_ok=True))

    def test_scripts_do_not_follow_predictable_tmp_symlink_or_leave_temp_files(self):
        self._write_stub_security(cms_exit_code=0)
        canary = self.work_dir / "canary.txt"
        canary.write_text("ORIGINAL_CANARY_CONTENT\n")
        self._install_fixed_tmp_symlink(canary)

        list_res = subprocess.run(
            ["bash", str(ROOT / "bin/list-stale-local-profiles.sh")],
            env=self._base_env(),
            text=True,
            capture_output=True,
        )
        self.assertEqual(list_res.returncode, 0, list_res.stderr)
        self.assertEqual(canary.read_text(), "ORIGINAL_CANARY_CONTENT\n")
        self.assertTrue(FIXED_TMP_PLIST.is_symlink())
        self.assertEqual(list(self.tmpdir.iterdir()), [])
        # Verify sorting and output format are preserved
        mobile_section = list_res.stdout.split("=== Xcode UserData:")[0]
        first_idx = mobile_section.index("a-first.provisionprofile")
        second_idx = mobile_section.index("b-second.mobileprovision")
        self.assertLess(first_idx, second_idx)
        self.assertIn("<unknown> | <no-uuid> | <no-app-id> |", mobile_section)

        inspect_res = subprocess.run(
            ["bash", str(ROOT / "bin/inspect-local-state.sh")],
            env=self._base_env(),
            text=True,
            capture_output=True,
        )
        self.assertEqual(inspect_res.returncode, 0, inspect_res.stderr)
        self.assertEqual(canary.read_text(), "ORIGINAL_CANARY_CONTENT\n")
        self.assertTrue(FIXED_TMP_PLIST.is_symlink())
        self.assertEqual(list(self.tmpdir.iterdir()), [])
        self.assertIn("=== profiles: MobileDevice ===", inspect_res.stdout)
        self.assertIn("<unknown> | <no-uuid> | <no-app-id>", inspect_res.stdout)

        cms_calls = [
            line for line in self.log_file.read_text().splitlines()
            if line.startswith("cms ")
        ]
        self.assertGreaterEqual(len(cms_calls), 5)
        for call in cms_calls:
            self.assertIn("-o ", call)
            self.assertIn(str(self.tmpdir), call)
            self.assertNotIn(str(FIXED_TMP_PLIST), call)

    def test_scripts_clean_up_temp_files_when_security_cms_fails(self):
        self._write_stub_security(cms_exit_code=1)

        for script in (
            ROOT / "bin/list-stale-local-profiles.sh",
            ROOT / "bin/inspect-local-state.sh",
        ):
            with self.subTest(script=script.name):
                res = subprocess.run(
                    ["bash", str(script)],
                    env=self._base_env(),
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(list(self.tmpdir.iterdir()), [])

    def test_install_profile_cleans_up_temp_dir_on_early_exit(self):
        profile = self.work_dir / "sample.mobileprovision"
        profile.write_text("dummy-profile\n")

        for cms_exit_code in (1, 0):
            with self.subTest(cms_exit_code=cms_exit_code):
                self._write_stub_security(cms_exit_code=cms_exit_code)
                res = subprocess.run(
                    [
                        "bash",
                        "-c",
                        'source "$APPLE_RELEASE_HOME/lib/common.sh"; '
                        'apple_release_install_profile_if_present "$1"',
                        "fixture",
                        str(profile),
                    ],
                    env=self._base_env(),
                    text=True,
                    capture_output=True,
                )
                # Under set -e, either security cms fails (code 1) or PlistBuddy
                # fails on non-macOS hosts (code 0 -> PlistBuddy missing).
                if cms_exit_code == 1 or not Path("/usr/libexec/PlistBuddy").exists():
                    self.assertNotEqual(res.returncode, 0)
                self.assertEqual(list(self.tmpdir.iterdir()), [])

    def test_temp_dir_created_with_private_permissions(self):
        stub = self.stub_bin / "security"
        mode_file = self.work_dir / "temp_dir_mode.txt"
        stub.write_text(
            "#!/bin/bash\n"
            "set -euo pipefail\n"
            'if [[ "${1:-}" == "cms" ]]; then\n'
            '  out_path=""\n'
            "  shift\n"
            "  while [[ $# -gt 0 ]]; do\n"
            '    if [[ "$1" == "-o" ]]; then\n'
            '      out_path="${2:-}"\n'
            "      shift 2\n"
            "      continue\n"
            "    fi\n"
            "    shift\n"
            "  done\n"
            f'  dirname "$out_path" > "{mode_file}"\n'
            '  python3 -c \'import os, sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777))\' "$(dirname "$out_path")" >> "'
            + str(mode_file)
            + '"\n'
            '  printf "<plist/>\\n" > "$out_path"\n'
            "fi\n"
            "exit 0\n"
        )
        stub.chmod(0o755)

        res = subprocess.run(
            ["bash", str(ROOT / "bin/list-stale-local-profiles.sh")],
            env=self._base_env(),
            text=True,
            capture_output=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = mode_file.read_text().splitlines()
        self.assertEqual(lines[1], oct(stat.S_IRWXU))
        self.assertEqual(list(self.tmpdir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
