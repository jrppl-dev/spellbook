"""Owner-private recipes use the same selection paths as public recipes."""
import unittest
import test_launcher


class PrivateProfiles(unittest.TestCase):
    setUp = test_launcher.Launcher.setUp
    cli = test_launcher.Launcher.cli
    ok = test_launcher.Launcher.ok

    def test_private_recipes_shadow_and_list_show_map_in_global_and_trusted_project(self):
        project = self.home / 'project'
        for scope in ('global', 'project'):
            with self.subTest(scope=scope):
                if scope == 'project':
                    self.ok(self.cli('init', str(project)))
                    self.ok(self.cli('trust', str(project)))
                    self.cwd = project
                    root = project / '.spellbook'
                else:
                    root = self.global_root
                (root / 'profiles/demo.toml').write_text('tools=["claude"]')
                private = root / 'local/profiles'
                private.mkdir(parents=True, exist_ok=True)
                (private / 'demo.toml').write_text('tools=["codex"]')
                (private / 'private-only.toml').write_text('tools=["codex"]')
                names = self.ok(self.cli('list')).stdout.split()
                self.assertEqual(names.count('demo'), 1)
                self.assertIn('private-only', names)
                self.assertIn('tools     codex', self.ok(self.cli('show', 'demo')).stdout)
                self.ok(self.cli('use', '--account', 'work', 'demo'))
                result = self.ok(self.cli('sync', '--tool', 'codex'))
                self.assertEqual(result.stdout.strip(), str(root / 'runtime/codex/work/demo'))
                for name in ('demo', 'private-only'):
                    failure = self.cli('sync', '--account', name, '--harness', 'vanilla', '--tool', 'codex')
                    self.assertNotEqual(failure.returncode, 0)
                    self.assertIn('conflicts with a harness', failure.stderr)
