"""Exercise the embedded required-scanner reader without changing owner files."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

HOOK = Path(__file__).resolve().parents[1] / 'engine/git-hooks/static-scan'


class RequiredScanner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        (self.home / '.config/git').mkdir(parents=True)
        self.source = HOOK.read_text().split("required=$(python3 -I -c '", 1)[1].split("') ||", 1)[0]

    def read(self, **environment):
        # Patch only account lookup; Git really reads the temporary files.
        wrapper = ('import pwd, types; pwd.getpwuid = lambda uid: '
                   f'types.SimpleNamespace(pw_dir={str(self.home)!r}); exec({self.source!r})')
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        env.update(environment)
        return subprocess.run(['python3', '-I', '-c', wrapper], env=env,
                              capture_output=True, text=True)

    def config(self, path, value):
        (self.home / path).write_text('[pre-push]\nrequireScanner = ' + value + '\n')

    def test_real_home_requirement_survives_redirected_environment(self):
        self.config('.gitconfig', 'true')
        for env in ({'HOME': '/tmp'}, {'XDG_CONFIG_HOME': '/tmp'},
                    {'HOME': '/tmp', 'XDG_CONFIG_HOME': '/tmp',
                     'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_COUNT': '1',
                     'GIT_CONFIG_KEY_0': 'pre-push.requireScanner', 'GIT_CONFIG_VALUE_0': 'false'}):
            with self.subTest(env=env):
                result = self.read(**env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), 'true')

    def test_either_real_home_config_can_require_scanner(self):
        for first, second in (('true', 'false'), ('false', 'true')):
            self.config('.gitconfig', first)
            self.config('.config/git/config', second)
            result = self.read(HOME='/tmp', XDG_CONFIG_HOME='/tmp')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), 'true')

    def test_missing_and_false_are_optional(self):
        for value in (None, 'false'):
            if value:
                self.config('.gitconfig', value)
            result = self.read()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotEqual(result.stdout.strip(), 'true')

    def test_read_error_in_either_file_blocks_even_when_other_is_true(self):
        for first, second in (('true', 'invalid-bool'), ('invalid-bool', 'true')):
            self.config('.gitconfig', first)
            self.config('.config/git/config', second)
            self.assertNotEqual(self.read().returncode, 0)
