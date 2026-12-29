"""Runs the real deploy step with real rsync. Only npm, ssh and the ssh key tools are fakes.

The fake ssh runs the remote command on this machine, with /data/websites moved into a temporary folder.
"""

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ACTION = Path(__file__).resolve().parent.parent
HOST = "decaf.test"
DAY = 24 * 60 * 60

FAKES = {
    "ssh-agent": "#!/bin/sh\n",
    "ssh-add": "#!/bin/sh\ncat > /dev/null\n",
    # `npm run build` copies the release prepared by the test.
    "npm": """#!/bin/sh
echo "$*" >> "$TEST_ROOT/npm.log"
if [ "$1" = run ]; then rm -rf build && cp -R "$TEST_ROOT/release" build; fi
""",
    # Like the real one, joins the arguments and lets a shell parse them again.
    "ssh": """#!/usr/bin/env python3
import json, os, subprocess, sys
root = os.environ["TEST_ROOT"]
with open(f"{root}/ssh.log", "a") as log:
    print(json.dumps(sys.argv[1:]), file=log)
args = sys.argv[1:]
while args[0].startswith("-"):
    args = args[2:]
command = " ".join(args[1:])
if "/data/websites/" not in command:
    sys.exit("fake ssh: unexpected command")
if os.environ.get("CUT_LIST") and "cat >" in command:
    command = f"head -c 5 | (\\n{command}\\n)"
sys.exit(subprocess.run(["sh", "-c", command.replace("/data/websites/", f"{root}/server/")]).returncode)
""",
    # SKIP_FILE leaves one file out and fails, like a lost connection. AGE_DAYS makes the uploaded files old.
    "rsync": """#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
real = os.environ["REAL_RSYNC"]
if args[0] == "--server":
    os.execv(real, [real, *args])
root = os.environ["TEST_ROOT"]
with open(f"{root}/rsync.log", "a") as log:
    print(json.dumps(args), file=log)
skip = os.environ.get("SKIP_FILE")
code = subprocess.run([real, *([f"--exclude={skip}"] if skip else []), *args]).returncode
if os.environ.get("AGE_DAYS"):
    age = f"{os.environ['AGE_DAYS']} days ago"
    subprocess.run(["find", f"{root}/server", "-exec", "touch", "-h", "-d", age, "{}", "+"], check=True)
sys.exit(12 if skip else code)
""",
}


class DeployTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.htdocs = self.root / "server" / HOST / "htdocs"
        self.app = self.htdocs / "webapps/demo/production"
        self.htdocs.mkdir(parents=True)
        bin_folder = self.root / "bin"
        bin_folder.mkdir()
        for name, script in FAKES.items():
            (bin_folder / name).write_text(script)
            (bin_folder / name).chmod(0o755)

    def deploy(self, *files, keep="", inputs=None, **env):
        """Build a release with these files and deploy it from a fresh checkout."""
        for folder in ("release", "checkout"):
            shutil.rmtree(self.root / folder, ignore_errors=True)
            (self.root / folder).mkdir()
        for name in files:
            path = self.root / "release" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"content of {name}")
        for log in ("npm.log", "ssh.log", "rsync.log"):
            (self.root / log).write_text("")
        return subprocess.run(
            [ACTION / "run-build-and-deploy.sh"],
            cwd=self.root / "checkout",
            env={
                "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}",
                "TEST_ROOT": str(self.root),
                "REAL_RSYNC": shutil.which("rsync"),
                "RSYNC_PROTECT_ARGS": "0",
                "GITHUB_ACTION_PATH": str(ACTION),
                "GITHUB_OUTPUT": str(self.root / "output"),
                "GITHUB_REF": "refs/pull/42/merge",
                "INPUT_APP_NAME": "demo",
                "INPUT_REMOTE_HOST": HOST,
                "INPUT_REMOTE_USER": "deployer",
                "INPUT_REMOTE_PORT": "2222",
                "INPUT_REMOTE_KEY": "key",
                "INPUT_BUILD_FOLDER": "build",
                "INPUT_BUILD_SCRIPT": "build",
                "INPUT_KEEP_ASSETS_DAYS": keep,
                **(inputs or {"INPUT_PRODUCTION": "true"}),
                **env,
            },
            capture_output=True,
            text=True,
        )

    def deploy_ok(self, *files, **options):
        result = self.deploy(*files, **options)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def pass_days(self, days):
        for path in self.htdocs.rglob("*"):
            changed = path.lstat().st_mtime - days * DAY
            os.utime(path, (changed, changed), follow_symlinks=False)

    def calls(self, name):
        return [json.loads(line) for line in (self.root / f"{name}.log").read_text().splitlines()]

    def files(self, folder=None):
        folder = folder or self.app
        return {str(path.relative_to(folder)) for path in folder.rglob("*") if path.is_file()}

    def assert_assets(self, *names):
        self.assertEqual(self.files(self.app / "assets"), {".in-use", *names})


class WithoutTheSetting(DeployTest):
    def test_runs_the_same_commands_as_before_the_setting_existed(self):
        self.deploy_ok("index.html", "assets/a.js", "assets/fonts/a.woff")
        self.deploy_ok("index.html", "assets/b.js", inputs={"INPUT_PRODUCTION": "true", "INPUT_PREVIEW": "true"})
        self.assertEqual(self.files(), {"index.html", "assets/b.js"})
        paths = [f"/webapps/demo/{segment}" for segment in ("production", "preview-42")]
        self.assertEqual(
            self.calls("rsync"),
            [
                [
                    "-avzr",
                    "--delete",
                    f"--rsync-path=mkdir -p /data/websites/{HOST}/htdocs{path} && rsync",
                    "-e ssh -o StrictHostKeyChecking=no -p 2222",
                    f"dist{path}/",
                    f"deployer@{HOST}:/data/websites/{HOST}/htdocs{path}",
                ]
                for path in paths
            ],
        )
        remote_commands = [" ".join(call) for call in self.calls("ssh")]
        self.assertEqual(len(remote_commands), len(paths))
        for command in remote_commands:
            self.assertIn("&& rsync --server", command)


class WithTheSetting(DeployTest):
    def test_rejects_anything_but_a_positive_whole_number_before_the_build(self):
        for value in ("0", "-1", "1.5", "abc", "30 days", " ", "--help", "٣٠", "30\n", "9" * 20):
            with self.subTest(value=value):
                result = self.deploy("index.html", keep=value)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("keep_assets_days must be a positive whole number", result.stderr)
                self.assertEqual((self.root / "npm.log").read_text(), "")
                self.assertEqual(self.calls("ssh"), [])

    def test_first_use_counts_from_the_deploy_that_replaced_the_files(self):
        self.deploy_ok("index.html", "assets/a.js", "assets/fonts/a.woff")
        self.pass_days(90)
        self.deploy_ok("index.html", "assets/b.js", keep="30")
        self.assert_assets("a.js", "fonts/a.woff", "b.js")
        self.pass_days(30)
        self.deploy_ok("index.html", "assets/c.js", keep="30")
        self.assert_assets("a.js", "fonts/a.woff", "b.js", "c.js")
        self.pass_days(2)
        self.deploy_ok("index.html", "assets/d.js", keep="30")
        self.assert_assets("b.js", "c.js", "d.js")

    def test_a_release_that_was_live_for_long_is_kept_and_an_older_one_goes(self):
        self.deploy_ok("assets/a.js", keep="30")
        self.deploy_ok("assets/b.js", keep="30")
        self.pass_days(90)
        self.deploy_ok("assets/c.js", keep="30")
        self.assert_assets("b.js", "c.js")

    def test_quick_deploys_do_not_restart_the_clock_of_older_files(self):
        self.deploy_ok("assets/a.js", keep="30")
        self.deploy_ok("assets/b.js", keep="30")
        self.pass_days(20)
        self.deploy_ok("assets/c.js", keep="30")
        self.deploy_ok("assets/d.js", keep="30")
        self.assert_assets("a.js", "b.js", "c.js", "d.js")
        self.pass_days(12)
        self.deploy_ok("assets/e.js", keep="30")
        self.assert_assets("b.js", "c.js", "d.js", "e.js")

    def test_never_prunes_the_current_build(self):
        names = ["a.js", "with space.js", "-rf.js", "it's.js", "$(touch x).js", "new\nline.js", "fonts/a.woff"]
        self.deploy_ok(*(f"assets/{name}" for name in names), keep="1", AGE_DAYS="400")
        self.assert_assets(*names)
        self.deploy_ok(*(f"assets/{name}" for name in names), keep="1", AGE_DAYS="400")
        self.assert_assets(*names)

    def test_a_list_cut_short_fails_the_deploy_and_prunes_nothing(self):
        result = self.deploy("assets/a.js", "assets/b.js", keep="1", AGE_DAYS="400", CUT_LIST="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertLessEqual({"a.js", "b.js"}, self.files(self.app / "assets"))
        self.deploy_ok("assets/c.js", keep="1")
        self.assertLessEqual({"a.js", "b.js", "c.js"}, self.files(self.app / "assets"))

    def test_a_failed_upload_that_is_run_again(self):
        self.deploy_ok("index.html", "assets/a.js", keep="30")
        self.pass_days(90)
        result = self.deploy("index.html", "assets/b1.js", "assets/b2.js", keep="30", SKIP_FILE="b2.js")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.files(), {"index.html", "assets/a.js", "assets/b1.js"})
        self.deploy_ok("index.html", "assets/b1.js", "assets/b2.js", keep="30")
        self.assert_assets("a.js", "b1.js", "b2.js")

    def test_a_failed_upload_that_stays_for_long_counts_as_live(self):
        self.deploy_ok("index.html", "assets/a.js", keep="30")
        self.deploy("index.html", "assets/b1.js", "assets/b2.js", keep="30", SKIP_FILE="b2.js")
        self.pass_days(90)
        self.deploy_ok("index.html", "assets/c.js", keep="30")
        self.assert_assets("a.js", "b1.js", "c.js")

    def test_rollback_to_an_older_build(self):
        self.deploy_ok("assets/a.js", keep="30")
        self.deploy_ok("assets/b.js", keep="30")
        self.pass_days(20)
        self.deploy_ok("assets/a.js", keep="30")
        self.assert_assets("a.js", "b.js")
        self.pass_days(20)
        self.deploy_ok("assets/a.js", keep="30")
        self.assert_assets("a.js", "b.js")
        self.pass_days(32)
        self.deploy_ok("assets/c.js", keep="30")
        self.assert_assets("a.js", "c.js")

    def test_never_writes_its_list_through_a_link(self):
        self.deploy_ok("index.html", "assets/a.js", keep="30")
        for name in (".in-use", ".in-use.new"):
            (self.app / "assets" / name).unlink(missing_ok=True)
            (self.app / "assets" / name).symlink_to("../index.html")
        self.deploy_ok("index.html", "assets/b.js", keep="30")
        self.assertEqual((self.app / "index.html").read_text(), "content of index.html")
        self.assert_assets("a.js", "b.js")

    def test_switching_off_cleans_up_and_switching_on_again_starts_over(self):
        self.deploy_ok("assets/a.js", keep="30")
        self.deploy_ok("assets/b.js", keep="30")
        self.deploy_ok("assets/c.js")
        self.assertEqual(self.files(), {"assets/c.js"})
        self.pass_days(90)
        self.deploy_ok("assets/d.js", keep="30")
        self.assert_assets("c.js", "d.js")

    def test_an_app_without_assets(self):
        self.deploy_ok("index.html", "old.js", keep="30")
        self.deploy_ok("index.html", "new.js", keep="30")
        self.assertEqual(self.files(), {"index.html", "new.js"})
        self.assertFalse((self.app / "assets").exists())

    def test_a_build_that_no_longer_has_assets(self):
        self.deploy_ok("index.html", "assets/a.js", keep="30")
        self.pass_days(90)
        self.deploy_ok("index.html", keep="30")
        self.assert_assets("a.js")
        self.pass_days(32)
        self.deploy_ok("index.html", keep="30")
        self.assert_assets()

    def test_other_files_behave_as_before(self):
        other = self.htdocs / "webapps/other/production/assets/other.js"
        preview = self.htdocs / "webapps/demo/preview-1/assets/preview.js"
        for path in (other, preview):
            path.parent.mkdir(parents=True)
            path.write_text("not ours")
        self.deploy_ok("index.html", "old.html", "static/assets/old.js", "assets/a.js", keep="1")
        self.deploy_ok("index.html", "static/new.js", "assets/b.js", keep="1", AGE_DAYS="400")
        self.assertEqual(self.files() - {"assets/.in-use"}, {"index.html", "static/new.js", "assets/b.js"})
        self.assertTrue(other.exists())
        self.assertTrue(preview.exists())

    def test_never_follows_a_link_out_of_the_assets_folder(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "precious.js").write_text("not ours")
        os.utime(outside / "precious.js", (0, 0))
        self.app.mkdir(parents=True)
        (self.app / "assets").symlink_to(outside)
        self.deploy_ok("index.html", keep="1")
        self.assertFalse((self.app / "assets").is_symlink())
        (self.app / "assets").mkdir()
        (self.app / "assets/link").symlink_to(outside)
        self.deploy_ok("index.html", "assets/a.js", keep="1", AGE_DAYS="400")
        self.assertEqual(self.files(outside), {"precious.js"})
        self.assertEqual((outside / "precious.js").stat().st_mtime, 0)

    def test_an_old_link_expires_and_its_target_stays(self):
        outside = self.root / "precious.js"
        outside.write_text("not ours")
        self.deploy_ok("assets/a.js", keep="30")
        (self.app / "assets/link.js").symlink_to(outside)
        self.pass_days(32)
        self.deploy_ok("assets/a.js", keep="30")
        self.assertFalse((self.app / "assets/link.js").is_symlink())
        self.assertEqual(outside.read_text(), "not ours")

    def test_rejects_a_build_with_the_names_of_its_own_list(self):
        self.deploy_ok("index.html", "assets/a.js", keep="30")
        for name in (".in-use", ".in-use.new"):
            with self.subTest(name=name):
                result = self.deploy("index.html", f"assets/{name}", keep="30")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Rename it in the build", result.stderr)
                self.assertEqual(self.calls("ssh"), [])
                self.assert_assets("a.js")

    def test_each_segment_has_its_own_assets(self):
        both = {"INPUT_PREVIEW": "true", "INPUT_VERSION": "v1.2.3"}
        preview, version = (self.htdocs / "webapps/demo" / name / "assets" for name in ("preview-42", "v1.2.3"))
        self.deploy_ok("assets/a.js", keep="30", inputs=both)
        self.deploy_ok("assets/b.js", keep="30", inputs={"INPUT_PREVIEW": "true"})
        self.assertEqual(self.files(preview), {".in-use", "a.js", "b.js"})
        self.assertEqual(self.files(version), {".in-use", "a.js"})
        self.pass_days(90)
        self.deploy_ok("assets/c.js", keep="30", inputs=both)
        self.assertEqual(self.files(preview), {".in-use", "b.js", "c.js"})
        self.assertEqual(self.files(version), {".in-use", "a.js", "c.js"})

    def test_connects_with_the_same_options_as_the_upload(self):
        self.deploy_ok("assets/a.js", keep="30")
        mark, upload, prune = self.calls("ssh")
        for call in (mark, prune):
            self.assertEqual(call[:-1], ["-o", "StrictHostKeyChecking=no", "-p", "2222", f"deployer@{HOST}"])
        self.assertEqual(upload[:7], ["-o", "StrictHostKeyChecking=no", "-p", "2222", "-l", "deployer", HOST])


if __name__ == "__main__":
    unittest.main()
