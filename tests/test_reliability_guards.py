"""Regression tests for keychain, cache, verification, preflight, and history guards."""
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def write_executable(path: Path, content: str) -> Path:
    path.write_text(content)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class ReliabilityGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.stub_bin = self.root / "stub-bin"
        self.stub_bin.mkdir()
        self.base_env = {
            "PATH": f"{self.stub_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(self.home),
            "APPLE_RELEASE_HOME": str(ROOT),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }

    def current_user(self) -> str:
        return subprocess.check_output(["id", "-un"], text=True).strip()

    def test_store_signing_keychain_password_avoids_deadlock_and_unset_user(self):
        log_file = self.root / "security.log"
        stdin_log = self.root / "security.stdin"
        write_executable(
            self.stub_bin / "security",
            "#!/bin/bash\n"
            f"printf '%s\\n' \"$*\" >> {log_file}\n"
            "if [[ \"${1:-}\" == \"-i\" ]]; then\n"
            f"  while IFS= read -r line; do printf '%s\\n' \"$line\" >> {stdin_log}; done\n"
            "fi\n",
        )

        # Create a shared.env pointing SIGNING_KEYCHAIN to a custom keychain.
        shared_env = self.root / "shared.env"
        custom_keychain = self.root / "custom-signing.keychain-db"
        shared_env.write_text(
            f'export SIGNING_KEYCHAIN="{custom_keychain}"\n'
            'export SIGNING_KEYCHAIN_PASSWORD_ITEM="CUSTOM_ITEM"\n'
        )

        env = dict(
            self.base_env,
            APPLE_RELEASE_SHARED_ENV=str(shared_env),
            SIGNING_KEYCHAIN_PASSWORD="fixture-unlock-password",
        )
        # Ensure USER is unset to exercise set -u guard.
        env.pop("USER", None)

        result = subprocess.run(
            ["bash", str(ROOT / "bin/store-signing-keychain-password.sh")],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

        expected_login_keychain = str(self.home / "Library/Keychains/login.keychain-db")
        expected_user = self.current_user()
        logged = log_file.read_text()
        commands_logged = logged + "\n" + stdin_log.read_text()
        self.assertIn(f"-U -s CUSTOM_ITEM -a {expected_user}", commands_logged)
        self.assertIn(expected_login_keychain, logged)
        self.assertNotIn(str(custom_keychain), commands_logged)
        self.assertNotIn(env["SIGNING_KEYCHAIN_PASSWORD"], logged)

        # Explicit SIGNING_KEYCHAIN_PASSWORD_KEYCHAIN override is honored.
        override_keychain = self.root / "password-store.keychain-db"
        log_file.unlink()
        env["SIGNING_KEYCHAIN_PASSWORD_KEYCHAIN"] = str(override_keychain)
        result = subprocess.run(
            ["bash", str(ROOT / "bin/store-signing-keychain-password.sh")],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(str(override_keychain), log_file.read_text())

    def test_post_reissue_check_handles_unset_user(self):
        log_file = self.root / "security.log"
        write_executable(
            self.stub_bin / "security",
            f"#!/bin/bash\nprintf '%s\\n' \"$*\" >> {log_file}\n",
        )
        write_executable(
            self.stub_bin / "xcrun",
            "#!/bin/bash\necho 'notarytool stub'\n",
        )

        env = dict(
            self.base_env,
            APPLE_DISTRIBUTION_FINGERPRINT="DIST_FP_FIXTURE",
            APPLE_DEVELOPER_ID_FINGERPRINT="DEVID_FP_FIXTURE",
            SIGNING_KEYCHAIN_PASSWORD_FILE="",
            SIGNING_KEYCHAIN_PASSWORD_ACCOUNT="",
        )
        env.pop("USER", None)

        result = subprocess.run(
            ["bash", str(ROOT / "bin/post-reissue-check.sh")],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        expected_user = self.current_user()
        self.assertIn(
            f"find-generic-password -s SIGNING_KEYCHAIN_PASSWORD -a {expected_user}",
            log_file.read_text(),
        )

    def test_unlock_keychain_propagates_failure_without_leaking_password(self):
        write_executable(
            self.stub_bin / "security",
            "#!/bin/bash\n"
            "if [[ \"${1:-}\" == '-i' ]]; then\n"
            "  IFS= read -r line\n"
            "  if [[ \"$line\" == *'unlock-keychain'* ]]; then\n"
            "    echo 'security: SecKeychainUnlock: The user name or passphrase you entered is not correct.' >&2\n"
            "    exit 36\n"
            "  fi\n"
            "  exit 0\n"
            "fi\n"
            "if [[ \"$1\" == 'unlock-keychain' ]]; then\n"
            "  echo 'security: SecKeychainUnlock: The user name or passphrase you entered is not correct.' >&2\n"
            "  exit 36\n"
            "fi\n",
        )
        secret_pw = "super-secret-unlock-pw-123"
        env = dict(
            self.base_env,
            SIGNING_KEYCHAIN=str(self.root / "signing.keychain-db"),
            SIGNING_KEYCHAIN_PASSWORD=secret_pw,
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                'source "$APPLE_RELEASE_HOME/lib/common.sh"; apple_release_unlock_keychain',
            ],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Failed to unlock signing keychain", result.stderr)
        self.assertIn("SecKeychainUnlock", result.stderr)
        self.assertNotIn(secret_pw, result.stdout)
        self.assertNotIn(secret_pw, result.stderr)

    def test_require_identity_uses_fixed_string_matching(self):
        write_executable(
            self.stub_bin / "security",
            "#!/bin/bash\n"
            'echo \'  1) ABCDEF123456 "Developer ID Application: Acme IncX (TEAMID)"\'\n',
        )
        # Regex dot '.' in "Acme Inc." must NOT match "Acme IncX".
        fail_result = subprocess.run(
            [
                "bash",
                "-c",
                'source "$APPLE_RELEASE_HOME/lib/common.sh"; '
                'apple_release_require_identity "Acme Inc."',
            ],
            env=self.base_env,
            text=True,
            capture_output=True,
        )
        self.assertNotEqual(fail_result.returncode, 0)

        # Exact literal substring must match.
        ok_result = subprocess.run(
            [
                "bash",
                "-c",
                'source "$APPLE_RELEASE_HOME/lib/common.sh"; '
                'apple_release_require_identity "Acme IncX (TEAMID)"',
            ],
            env=self.base_env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(ok_result.returncode, 0, ok_result.stderr)

    def test_install_profile_uses_tmpdir_and_cleans_up_on_error_and_success(self):
        tmpdir = self.root / "custom-tmp"
        tmpdir.mkdir()
        profile = self.root / "fixture.mobileprovision"
        profile.write_text("dummy-profile-content")

        # Failure path: security cms writes temp plist then fails; temp dir must be cleaned up.
        write_executable(
            self.stub_bin / "security",
            "#!/bin/bash\n"
            "out=''\n"
            "while [[ $# -gt 0 ]]; do\n"
            "  if [[ \"$1\" == '-o' ]]; then out=\"$2\"; shift 2; else shift; fi\n"
            "done\n"
            "[[ -n \"$out\" ]] && echo 'partial' > \"$out\"\n"
            "exit 1\n",
        )
        env = dict(self.base_env, TMPDIR=f"{tmpdir}/")
        fail_result = subprocess.run(
            [
                "bash",
                "-c",
                'source "$APPLE_RELEASE_HOME/lib/common.sh"; '
                f'apple_release_install_profile_if_present "{profile}"',
            ],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertNotEqual(fail_result.returncode, 0)
        self.assertEqual(list(tmpdir.iterdir()), [])

        # Success path: installs to both directories and cleans up temp dir.
        write_executable(
            self.stub_bin / "security",
            "#!/bin/bash\n"
            "out=''\n"
            "while [[ $# -gt 0 ]]; do\n"
            "  if [[ \"$1\" == '-o' ]]; then out=\"$2\"; shift 2; else shift; fi\n"
            "done\n"
            "[[ -n \"$out\" ]] && echo '<plist/>' > \"$out\"\n",
        )
        plistbuddy = write_executable(
            self.stub_bin / "fake-plistbuddy",
            "#!/bin/bash\necho '11111111-2222-3333-4444-555555555555'\n",
        )
        env["APPLE_RELEASE_PLISTBUDDY"] = str(plistbuddy)
        ok_result = subprocess.run(
            [
                "bash",
                "-c",
                'source "$APPLE_RELEASE_HOME/lib/common.sh"; '
                f'apple_release_install_profile_if_present "{profile}"',
            ],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(ok_result.returncode, 0, ok_result.stderr)
        self.assertEqual(list(tmpdir.iterdir()), [])
        uuid_file = "11111111-2222-3333-4444-555555555555.mobileprovision"
        self.assertTrue(
            (self.home / "Library/MobileDevice/Provisioning Profiles" / uuid_file).is_file()
        )
        self.assertTrue(
            (self.home / "Library/Developer/Xcode/UserData/Provisioning Profiles" / uuid_file).is_file()
        )

    def test_require_stable_cache_path_does_not_bypass_on_spaces(self):
        rejected_paths = [
            "/Users/dev/My Projects/app-20260725",
            "/Users/dev/My Projects/review-123",
            "/Users/dev/My Projects/v2-release",
        ]
        for path in rejected_paths:
            with self.subTest(rejected=path):
                result = subprocess.run(
                    [
                        "bash",
                        "-c",
                        'source "$APPLE_RELEASE_HOME/lib/build-cache.sh"; '
                        'apple_release_require_stable_cache_path "$1"',
                        "fixture",
                        path,
                    ],
                    env=self.base_env,
                    text=True,
                    capture_output=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Refusing task-specific permanent build path", result.stderr)

        allowed_paths = [
            "/Users/dev/My Projects/app/ios-testflight",
            "/tmp/app-20260725",
            "/private/tmp/review-123",
        ]
        for path in allowed_paths:
            with self.subTest(allowed=path):
                result = subprocess.run(
                    [
                        "bash",
                        "-c",
                        'source "$APPLE_RELEASE_HOME/lib/build-cache.sh"; '
                        'apple_release_require_stable_cache_path "$1"',
                        "fixture",
                        path,
                    ],
                    env=self.base_env,
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_artifact_verification_propagates_sha256_failures(self):
        ipa_path = self.root / "App.ipa"
        with zipfile.ZipFile(ipa_path, "w") as zf:
            zf.writestr("Payload/App.app/Info.plist", "fixture")

        app_dir = self.root / "App.app"
        app_dir.mkdir()
        (app_dir / "Info.plist").write_text("fixture")

        fake_codesign = write_executable(self.stub_bin / "fake-codesign", "#!/bin/bash\nexit 0\n")
        env = dict(self.base_env, APPLE_RELEASE_CODESIGN=str(fake_codesign))

        cases = [
            ("summary", f'apple_release_print_artifact_summary "IPA" "{ipa_path}"'),
            ("ipa", f'apple_release_verify_ipa "{ipa_path}"'),
            ("app", f'apple_release_verify_app "{app_dir}"'),
        ]
        for name, call in cases:
            with self.subTest(case=name):
                script = (
                    'set -euo pipefail; '
                    'source "$APPLE_RELEASE_HOME/lib/artifact-verification.sh"; '
                    'apple_release_sha256() { return 42; }; '
                    f'{call}'
                )
                result = subprocess.run(
                    ["bash", "-c", script],
                    env=env,
                    text=True,
                    capture_output=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("SHA-256:", result.stdout)

    def test_reissue_preflight_succeeds_with_missing_downloads_dir(self):
        write_executable(self.stub_bin / "security", "#!/bin/bash\nexit 0\n")
        missing_downloads = self.root / "does-not-exist-downloads"
        env = dict(
            self.base_env,
            APPLE_RELEASE_DOWNLOADS_DIR=str(missing_downloads),
        )
        result = subprocess.run(
            ["bash", str(ROOT / "bin/reissue-preflight.sh")],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("downloads directory not found", result.stdout)
        self.assertIn("Next rebuild order:", result.stdout)

    def test_check_public_history_case_insensitive_paths_and_encrypted_key(self):
        repo = self.root / "history-repo"
        repo.mkdir()
        for name in ("scripts", ".githooks", "config"):
            shutil.copytree(ROOT / name, repo / name)
        for hook in (repo / ".githooks").iterdir():
            hook.chmod(0o755)

        def git(*args, check=True):
            return subprocess.run(
                ["git", *args],
                cwd=repo,
                env=self.base_env,
                text=True,
                capture_output=True,
                check=check,
            )

        git("init", "-q")
        git("config", "user.name", "Guard test")
        git("config", "user.email", "test@example.invalid")
        git("config", "core.hooksPath", ".githooks")
        git("add", ".")
        git("commit", "-qm", "Baseline")

        blocked_paths = [
            "Config/Shared.env",
            "PRIVATE/notes.txt",
            "Backups/snap.txt",
            "Logs/build.log",
            "Docs/Reference/guide.md",
            "Docs/Recovery/steps.md",
            "Config/Projects/MyApp.env",
            ".VENV/pyvenv.cfg",
        ]
        for rel in blocked_paths:
            with self.subTest(blocked_path=rel):
                target = repo / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("safe content\n")
                git("add", "-f", rel)
                result = git("commit", "-qm", "Should block", check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("private staged path", result.stderr)
                for index_path in git("ls-files").stdout.splitlines():
                    if index_path.lower() == rel.lower():
                        git("update-index", "--force-remove", index_path)

        # PKCS#8 encrypted private key header must be blocked.
        encrypted_header = "-----BEGIN " + "ENCRYPTED PRIVATE KEY-----\nMIIFDjBABgkqhkiG9w0BBQ0wMzAb\n"
        key_file = repo / "notes.txt"
        key_file.write_text(encrypted_header)
        git("add", "-f", "notes.txt")
        result = git("commit", "-qm", "Should block encrypted key", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("likely secret", result.stderr)


if __name__ == "__main__":
    unittest.main()
