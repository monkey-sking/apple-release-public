"""Real index/history checks and private-environment loading, without signing."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        self.env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1",
                        GIT_CONFIG_GLOBAL=os.devnull)
        for name in ("scripts", ".githooks", "lib", "bin", "config"):
            shutil.copytree(ROOT / name, self.repo / name)
        for p in (self.repo / ".githooks").iterdir():
            p.chmod(0o755)
        self.git("init", "-q")
        self.git("config", "user.name", "Publication test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "core.hooksPath", ".githooks")
        self.git("add", ".")
        self.git("commit", "-qm", "Safe baseline")

    def git(self, *args, check=True):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env,
                              text=True, capture_output=True, check=check)

    def stage(self, name, text):
        p = self.repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        self.git("add", "-f", name)
        return p

    def test_private_shared_and_project_files_are_blocked(self):
        for name in ("config/shared.env", "config/projects/myapp.env"):
            with self.subTest(name=name):
                self.stage(name, "export SETTING=value\n")
                result = self.git("commit", "-qm", "Private", check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("private staged path", result.stderr)
                self.git("update-index", "--force-remove", name)

    def test_private_link_is_blocked(self):
        (self.repo / "config/shared.env").symlink_to("/private/shared.env")
        self.git("add", "-f", "config/shared.env")
        self.assertNotEqual(self.git("commit", "-qm", "Link", check=False).returncode, 0)

    def test_staged_key_cannot_be_hidden_by_worktree(self):
        key = "AQ." + "aB7cD9" * 9
        p = self.stage("settings.txt", key)
        p.write_text("safe")
        result = self.git("commit", "-qm", "Hidden key", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(key, result.stderr)

    def test_deleted_historical_config_blocks_push(self):
        self.stage("config/shared.env", "export SETTING=value\n")
        self.git("-c", "core.hooksPath=/dev/null", "commit", "-qm", "Unsafe")
        self.git("rm", "config/shared.env")
        self.git("commit", "-qm", "Delete tip")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        result = subprocess.run(
            ["sh", ".githooks/pre-push", "origin", "unused"],
            input=f"refs/heads/main {sha} refs/heads/main {'0' * 40}\n",
            cwd=self.repo, env=self.env, text=True, capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("private historical path", result.stderr)

    def test_private_shared_link_and_project_override_load(self):
        private = self.repo / "fixture-private"
        private.mkdir()
        (private / "shared.env").write_text("export FIXTURE_SHARED=loaded\n")
        (private / "example.env").write_text("export FIXTURE_PROJECT=loaded\n")
        (self.repo / "config/shared.env").symlink_to(private / "shared.env")
        (self.repo / "config/projects/example.env").symlink_to(private / "example.env")
        result = subprocess.run(
            ["bash", "-c", 'source "$APPLE_RELEASE_HOME/lib/common.sh"; '
             'apple_release_load_project_env example >/dev/null; '
             'test "$FIXTURE_SHARED:$FIXTURE_PROJECT" = loaded:loaded'],
            env=dict(self.env, APPLE_RELEASE_HOME=str(self.repo)),
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_fingerprint_fails_before_security_calls(self):
        command = (
            'source "$APPLE_RELEASE_HOME/lib/ios-testflight.sh"; '
            'security() { echo SECURITY_CALLED; }; apple_release_ios_preflight'
        )
        result = subprocess.run(
            ["bash", "-c", command],
            env=dict(self.env, APPLE_RELEASE_HOME=str(self.repo),
                     APPLE_DISTRIBUTION_FINGERPRINT=""),
            text=True, capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Configure APPLE_DISTRIBUTION_FINGERPRINT", result.stderr)
        self.assertNotIn("SECURITY_CALLED", result.stdout)

    def test_bootstrap_escapes_profile_and_rejects_path_traversal(self):
        marker = self.repo / "should-not-exist"
        profile = f'Profile "$(touch {marker})"'
        env = dict(self.env, APPLE_RELEASE_HOME=str(self.repo))
        result = subprocess.run(
            ["bash", str(self.repo / "bin/bootstrap-project-config.sh"),
             "example", "ios-testflight", "com.example.app", profile],
            env=env, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        subprocess.run(["bash", "-c", 'source "$1"', "fixture",
                        str(self.repo / "config/projects/example.env")],
                       check=True, env=env)
        self.assertFalse(marker.exists())
        self.assertEqual((self.repo / "config/projects/example.env").stat().st_mode & 0o777, 0o600)
        result = subprocess.run(
            ["bash", str(self.repo / "bin/bootstrap-project-config.sh"),
             "../escape", "ios-testflight", "com.example.app"],
            env=env, capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.repo / "config/escape.env").exists())

    def _install_argv_logging_stubs(self):
        stub_dir = self.repo / "stub-bin"
        stub_dir.mkdir(exist_ok=True)
        argv_log = self.repo / "verify_argv.log"
        stdin_log = self.repo / "verify_stdin.log"
        argv_log.write_text("")
        stdin_log.write_text("")

        security_stub = stub_dir / "security"
        security_stub.write_text(
            "#!/bin/bash\n"
            "set -euo pipefail\n"
            "printf 'security argv: %s\\n' \"$*\" >> \"$VERIFY_ARGV_LOG\"\n"
            "if [[ -r /proc/$$/cmdline ]]; then\n"
            "  printf 'security cmdline: %s\\n' \"$(tr '\\0' ' ' < /proc/$$/cmdline)\" >> \"$VERIFY_ARGV_LOG\"\n"
            "fi\n"
            "if [[ \"${1:-}\" == \"-i\" ]]; then\n"
            "  while IFS= read -r line; do\n"
            "    printf 'security stdin: %s\\n' \"$line\" >> \"$VERIFY_STDIN_LOG\"\n"
            "  done\n"
            "  exit \"${STUB_SECURITY_EXIT:-0}\"\n"
            "fi\n"
            "if [[ \"${1:-}\" == \"find-identity\" ]]; then\n"
            "  printf '  1) %s \"Apple Distribution: Example\"\\n' \"${APPLE_DISTRIBUTION_FINGERPRINT:-}\" \n"
            "  printf '  2) %s \"Developer ID Application: Example\"\\n' \"${APPLE_DEVELOPER_ID_FINGERPRINT:-}\" \n"
            "fi\n"
            "exit \"${STUB_SECURITY_EXIT:-0}\"\n"
        )
        security_stub.chmod(0o755)

        xcrun_stub = stub_dir / "xcrun"
        xcrun_stub.write_text(
            "#!/bin/bash\n"
            "set -euo pipefail\n"
            "printf 'xcrun argv: %s\\n' \"$*\" >> \"$VERIFY_ARGV_LOG\"\n"
            "if [[ -r /proc/$$/cmdline ]]; then\n"
            "  printf 'xcrun cmdline: %s\\n' \"$(tr '\\0' ' ' < /proc/$$/cmdline)\" >> \"$VERIFY_ARGV_LOG\"\n"
            "fi\n"
            "if [[ \"$*\" == *\"--apple-id\"* && \"$*\" != *\"--password\"* ]]; then\n"
            "  printf 'App-specific password: '\n"
            "  IFS= read -r pw\n"
            "  printf 'xcrun stdin: %s\\n' \"$pw\" >> \"$VERIFY_STDIN_LOG\"\n"
            "fi\n"
            "exit 0\n"
        )
        xcrun_stub.chmod(0o755)

        env = dict(
            self.env,
            PATH=f"{stub_dir}:{self.env.get('PATH', '')}",
            APPLE_RELEASE_HOME=str(self.repo),
            VERIFY_ARGV_LOG=str(argv_log),
            VERIFY_STDIN_LOG=str(stdin_log),
        )
        return env, argv_log, stdin_log

    def test_no_plaintext_passwords_in_child_argv_across_all_entry_points(self):
        env, argv_log, stdin_log = self._install_argv_logging_stubs()

        unlock_marker = "INERT_UNLOCK_SECRET_MARKER"
        shared_marker = "INERT_SHARED_KEYCHAIN_SECRET_MARKER"
        store_marker = "INERT_STORE_SECRET_MARKER"
        notary_marker = "INERT_NOTARY_SECRET_MARKER"

        # 1. apple_release_unlock_keychain
        res = subprocess.run(
            ["bash", "-c", 'source "$APPLE_RELEASE_HOME/lib/common.sh"; apple_release_unlock_keychain'],
            env=dict(
                env,
                SIGNING_KEYCHAIN=str(self.repo / "unlock.keychain-db"),
                SIGNING_KEYCHAIN_PASSWORD=unlock_marker,
            ),
            text=True, capture_output=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

        # 2. bin/setup-shared-signing-keychain.sh
        material_dir = self.repo / "material"
        material_dir.mkdir()
        for fname in (
            "apple-distribution.key",
            "apple-distribution.cer",
            "developer-id-application.key",
            "developer-id-application.cer",
        ):
            (material_dir / fname).write_text("dummy")
        signing_dir = self.repo / "signing"
        signing_dir.mkdir()
        pw_file = signing_dir / "shared.password"
        pw_file.write_text(shared_marker + "\n")
        res = subprocess.run(
            ["bash", str(self.repo / "bin/setup-shared-signing-keychain.sh")],
            env=dict(
                env,
                APPLE_RELEASE_REISSUE_DIR=str(material_dir),
                APPLE_RELEASE_SIGNING_DIR=str(signing_dir),
                SIGNING_KEYCHAIN=str(signing_dir / "shared.keychain-db"),
                SIGNING_KEYCHAIN_PASSWORD_FILE=str(pw_file),
                APPLE_DISTRIBUTION_FINGERPRINT="DIST_TEST_FP",
                APPLE_DEVELOPER_ID_FINGERPRINT="DEVID_TEST_FP",
            ),
            text=True, capture_output=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

        # 3. bin/store-signing-keychain-password.sh
        res = subprocess.run(
            ["bash", str(self.repo / "bin/store-signing-keychain-password.sh")],
            env=dict(
                env,
                SIGNING_KEYCHAIN=str(self.repo / "login.keychain-db"),
                SIGNING_KEYCHAIN_PASSWORD=store_marker,
                SIGNING_KEYCHAIN_PASSWORD_ITEM="TEST_SIGNING_ITEM",
                SIGNING_KEYCHAIN_PASSWORD_ACCOUNT="testuser",
            ),
            text=True, capture_output=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

        # 4a. bin/setup-notary-profile.sh (Apple ID mode via PTY bridge)
        res = subprocess.run(
            ["bash", str(self.repo / "bin/setup-notary-profile.sh")],
            env=dict(
                env,
                NOTARY_PROFILE="TestNotaryProfile",
                SIGNING_KEYCHAIN=str(self.repo / "login.keychain-db"),
                SIGNING_KEYCHAIN_PASSWORD=unlock_marker,
                APPLE_ID="test@example.invalid",
                TEAM_ID="TEAM123456",
                APPLE_APP_PASSWORD=notary_marker,
            ),
            text=True, capture_output=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn(notary_marker, res.stdout)

        # 4b. bin/setup-notary-profile.sh (App Store Connect API key mode)
        res = subprocess.run(
            ["bash", str(self.repo / "bin/setup-notary-profile.sh")],
            env=dict(
                env,
                NOTARY_PROFILE="TestNotaryApiProfile",
                SIGNING_KEYCHAIN=str(self.repo / "login.keychain-db"),
                ASC_KEY_FILEPATH=str(self.repo / "AuthKey.p8"),
                ASC_KEY_ID="KEYID12345",
                ASC_ISSUER_ID="00000000-0000-0000-0000-000000000000",
            ),
            text=True, capture_output=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

        argv_text = argv_log.read_text()
        stdin_text = stdin_log.read_text()

        for marker in (unlock_marker, shared_marker, store_marker, notary_marker):
            self.assertNotIn(marker, argv_text, f"Secret marker leaked into argv: {marker}")
            self.assertIn(marker, stdin_text, f"Expected secret marker on stdin: {marker}")

        self.assertNotIn("--password", argv_text)
        self.assertIn("--key", argv_text)
        self.assertIn("--key-id", argv_text)
        self.assertIn("--issuer", argv_text)

    def test_security_stdin_escaping_newline_rejection_and_exit_status(self):
        env, argv_log, stdin_log = self._install_argv_logging_stubs()
        tricky_secret = 'p@ss "quoted" \\backslash\\ \'single\' $HOME end'
        tricky_path = str(self.repo / "dir with space" / "test.keychain-db")

        res = subprocess.run(
            [
                "bash", "-c",
                'source "$APPLE_RELEASE_HOME/lib/common.sh"; '
                'apple_release_security_stdin unlock-keychain -p "$1" "$2"',
                "test", tricky_secret, tricky_path,
            ],
            env=env, text=True, capture_output=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn(tricky_secret, argv_log.read_text())

        stdin_lines = [
            line.removeprefix("security stdin: ")
            for line in stdin_log.read_text().splitlines()
            if line.startswith("security stdin: ")
        ]
        self.assertEqual(len(stdin_lines), 1)
        self.assertEqual(
            shlex.split(stdin_lines[0]),
            ["unlock-keychain", "-p", tricky_secret, tricky_path],
        )

        # Newlines must be rejected without invoking security
        argv_before = argv_log.read_text()
        res = subprocess.run(
            [
                "bash", "-c",
                'source "$APPLE_RELEASE_HOME/lib/common.sh"; '
                'apple_release_security_stdin unlock-keychain -p "$1" "$2"',
                "test", "bad\nline", tricky_path,
            ],
            env=env, text=True, capture_output=True,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(argv_log.read_text(), argv_before)

        # Non-zero exit status from security -i must propagate
        res = subprocess.run(
            [
                "bash", "-c",
                'source "$APPLE_RELEASE_HOME/lib/common.sh"; '
                'apple_release_security_stdin unlock-keychain -p "$1" "$2"',
                "test", "INERT_FAIL_SECRET", tricky_path,
            ],
            env=dict(env, STUB_SECURITY_EXIT="42"),
            text=True, capture_output=True,
        )
        self.assertEqual(res.returncode, 42)

    def test_setup_notary_profile_fails_clearly_noninteractive_without_api_key_or_password(self):
        env, _, _ = self._install_argv_logging_stubs()
        res = subprocess.run(
            ["bash", str(self.repo / "bin/setup-notary-profile.sh")],
            stdin=subprocess.DEVNULL,
            env=dict(
                env,
                NOTARY_PROFILE="TestNotaryProfile",
                SIGNING_KEYCHAIN=str(self.repo / "login.keychain-db"),
                APPLE_ID="test@example.invalid",
                TEAM_ID="TEAM123456",
            ),
            text=True, capture_output=True,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("ASC_KEY_FILEPATH", res.stderr)
        self.assertIn("ASC_KEY_ID", res.stderr)
        self.assertIn("ASC_ISSUER_ID", res.stderr)


if __name__ == "__main__":
    unittest.main()
