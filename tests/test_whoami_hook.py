import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'catalog/hooks/whoami/whoami-hook.py'


def create_id_token(claims) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')
    return f'header.{payload}.signature'


def create_codex_home(folder, account='personal', harness='full', auth=None) -> Path:
    home = Path(folder) / 'runtime/codex' / account / harness
    home.mkdir(parents=True)
    if auth is not None:
        (home / 'auth.json').write_text(auth if isinstance(auth, str) else json.dumps(auth))
    return home


class WhoamiHook(unittest.TestCase):
    def run_hook(self, home) -> str:
        env = {key: value for key, value in os.environ.items() if key != 'CODEX_HOME'}
        if home is not None:
            env['CODEX_HOME'] = str(home)
        result = subprocess.run([sys.executable, '-I', str(SCRIPT)], input='{"source": "startup"}',
                                text=True, capture_output=True, env=env)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return result.stdout

    def test_account_harness_and_email(self):
        with tempfile.TemporaryDirectory() as folder:
            token = create_id_token({'email': 'user@example.com'})
            home = create_codex_home(folder, auth={'tokens': {'id_token': token, 'access_token': 'secret-access'}})
            output = self.run_hook(home)
        self.assertEqual(json.loads(output),
                         {'systemMessage': 'spellbook: codex · personal/full · user@example.com'})
        self.assertNotIn('secret-access', output)

    def test_missing_or_broken_login_shows_account_only(self):
        for auth in (None, 'not json', {'tokens': {}}, {'tokens': {'id_token': 'no-dots'}},
                     {'tokens': {'id_token': create_id_token({'sub': 'x'})}}):
            with self.subTest(auth=auth), tempfile.TemporaryDirectory() as folder:
                output = self.run_hook(create_codex_home(folder, auth=auth))
                self.assertEqual(json.loads(output), {'systemMessage': 'spellbook: codex · personal/full'})

    def test_email_with_terminal_controls_is_dropped(self):
        with tempfile.TemporaryDirectory() as folder:
            token = create_id_token({'email': 'user@example.com\x1b[31m'})
            output = self.run_hook(create_codex_home(folder, auth={'tokens': {'id_token': token}}))
        self.assertEqual(json.loads(output), {'systemMessage': 'spellbook: codex · personal/full'})

    def test_no_codex_home_or_foreign_layout_prints_nothing(self):
        self.assertEqual(self.run_hook(None), '')
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(self.run_hook(Path(folder)), '')


if __name__ == '__main__':
    unittest.main()
