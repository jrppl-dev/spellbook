import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / 'catalog/hooks/handoff-resume/handoff-resume-hook.py'


class CodexHandoff(unittest.TestCase):
    def test_saved_note_loads_once_for_same_home_and_project(self):
        with tempfile.TemporaryDirectory(dir=ROOT, prefix='.t9-') as temporary:
            root = Path(temporary)
            home = root / 'home'
            home.mkdir()
            note = root / 'note.md'
            note.write_text('Next Steps: verify the saved work')
            env = dict(os.environ, CODEX_HOME=str(home))
            def run(args, payload=None, environment=env):
                result = subprocess.run([sys.executable, '-I', str(HOOK), *args],
                                        input=json.dumps(payload) if payload else None,
                                        env=environment, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout
            run(['record', '--slug', 'saved', '--path', str(note), '--cwd', str(root)])
            payload = {'cwd': str(root), 'source': 'startup'}
            self.assertEqual(json.loads(run(['session-start'], dict(payload, source='resume'))), {})
            self.assertEqual(json.loads(run(['session-start'], dict(payload, cwd=str(home)))), {})
            loaded = json.loads(run(['session-start'], payload))
            self.assertIn('verify the saved work', loaded['hookSpecificOutput']['additionalContext'])
            self.assertEqual(json.loads(run(['session-start'], payload)), {})
