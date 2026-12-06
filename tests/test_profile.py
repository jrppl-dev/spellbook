import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))
from spellbook_lib.profile import ProfileError, load_profile  # noqa: E402

CLI = ROOT / "engine" / "spellbook"


def write(directory: Path, name: str, text: str) -> Path:
    path = directory / f"{name}.toml"
    path.write_text(text)
    return path


class LoadProfile(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)

    def test_shipped_profiles_load(self):
        for name in ("full", "partial", "vanilla"):
            with self.subTest(name=name):
                load_profile(ROOT / "profiles" / f"{name}.toml")

    def test_vanilla_has_only_guards(self):
        vanilla = load_profile(ROOT / "profiles" / "vanilla.toml")
        self.assertEqual(vanilla.hooks, ("guards",))
        self.assertEqual((vanilla.rules, vanilla.skills, vanilla.plugins, vanilla.settings), ((), (), (), ()))

    def test_piece_kinds_default_to_none(self):
        profile = load_profile(write(self.dir, "x-only", 'tools = ["claude"]\nskills = ["x"]\n'))
        self.assertEqual(profile.skills, ("x",))
        self.assertEqual(profile.rules, ())

    def test_rejects(self):
        cases = {
            "no-tools": ('skills = []\n', "tools"),
            "bad-tool": ('tools = ["cursor"]\n', "cursor"),
            "unknown-key": ('tools = ["claude"]\nlayers = []\n', "unknown keys"),
            "dupe": ('tools = ["claude"]\nskills = ["x", "x"]\n', "twice"),
            "bad-name": ('tools = ["claude"]\nskills = ["X Y"]\n', "X Y"),
            "many-statuslines": ('tools=["claude"]\nstatusline=["one", "two"]', "one piece name"),
            "bad-statusline": ('tools=["claude"]\nstatusline="../outside"', "one piece name"),
            "not-list": ('tools = ["claude"]\nskills = "x"\n', "list of names"),
            "rules-no-boot": ('tools = ["claude"]\nrules = ["core"]\nhooks = ["guards"]\n', "boot"),
            "bad-toml": ('tools = [\n', "TOML"),
        }
        for name, (text, message) in cases.items():
            with self.subTest(name=name), self.assertRaisesRegex(ProfileError, message):
                load_profile(write(self.dir, name, text))

    def test_rejects_bad_file_name_and_missing_file(self):
        with self.assertRaisesRegex(ProfileError, "profile name"):
            load_profile(write(self.dir, "Bad Name", 'tools = ["claude"]\n'))
        with self.assertRaisesRegex(ProfileError, "no such profile"):
            load_profile(self.dir / "absent.toml")


class Cli(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-I", str(CLI), *args], capture_output=True, text=True)

    def test_list_names_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            harness = home / ".spellbook"
            for name in ("engine", "profiles"):
                shutil.copytree(ROOT / name, harness / name)
            command = [sys.executable, "-I", str(harness / "engine/spellbook"), "list"]
            def names():
                result = subprocess.run(command, cwd=home, env={**os.environ, "HOME": str(home)},
                                        capture_output=True, text=True, check=True)
                return result.stdout.split()
            self.assertEqual(names(), ["full", "partial", "vanilla"])
            private = harness / "local/profiles"
            private.mkdir(parents=True)
            write(private, "work-dev", 'tools = ["claude"]\n')
            self.assertEqual(names(), ["full", "partial", "vanilla", "work-dev"])

    def test_show_prints_pieces(self):
        result = self.run_cli("show", "vanilla")
        self.assertEqual(result.returncode, 0)
        self.assertIn("hooks     guards", result.stdout)
        self.assertIn("rules     -", result.stdout)
        self.assertIn("boot context: 0 chars / 9500", result.stdout)

    def test_show_unknown_profile_fails(self):
        result = self.run_cli("show", "nope")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no such profile", result.stderr)

    def test_orca_requires_owner_terminal(self):
        result = self.run_cli('orca')
        self.assertEqual(result.returncode, 1)
        self.assertIn('owner-only', result.stderr)


if __name__ == "__main__":
    unittest.main()
