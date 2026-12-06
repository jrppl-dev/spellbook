import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'catalog/statusline/default/statusline.sh'


class Statusline(unittest.TestCase):
    def run_script(self, value, **environment):
        result = subprocess.run(['bash', str(SCRIPT)], input=value, text=True,
                                capture_output=True, env={**os.environ, **environment})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        return re.sub(r'\x1b\[[0-9;]*m', '', result.stdout)

    @unittest.skipUnless(shutil.which('jq'), 'jq required for populated status')
    def test_sample_rows_and_handoff(self):
        with tempfile.TemporaryDirectory() as folder:
            transcript = Path(folder) / 'transcript.jsonl'
            transcript.write_text(json.dumps({'message': {'content': [
                {'type': 'tool_use', 'name': 'Skill', 'input': {'skill': 'research'}},
                {'type': 'tool_use', 'name': 'Agent', 'input': {'subagent_type': 'Explore'}},
                {'type': 'tool_use', 'name': 'mcp__sample__read', 'input': {}}]}}) + '\n')
            value = {'model': {'display_name': 'Sample model'},
                     'context_window': {'used_percentage': 80, 'context_window_size': 200000},
                     'rate_limits': {'five_hour': {'used_percentage': 25},
                                     'seven_day': {'used_percentage': 40}},
                     'transcript_path': str(transcript), 'cwd': folder}
            output = self.run_script(json.dumps(value),
                                     CLAUDE_CONFIG_DIR=f'{folder}/runtime/claude/sample/full')
            rows = output.splitlines()
            self.assertIn('👤 sample/full · 🤖 Sample model', rows[0])
            # No current_usage in the payload: tokens are estimated from the window and marked with "~".
            self.assertIn('▓▓▓▓▓▓▓▓▓▓ ~160k/150k 🔴 handoff now', rows[0])
            self.assertIn('5h 75% left', rows[0])
            self.assertIn('week 60% left', rows[0])
            self.assertEqual(rows[1], '📚 research · 🤝 Explore · 🔌 sample')
            self.assertEqual(rows[2], '📋 copy: /spell:handoff <slug>')

    @unittest.skipUnless(shutil.which('jq'), 'jq required for populated status')
    def test_external_text_and_poisoned_cache_strip_terminal_controls(self):
        controls = ''.join(chr(code) for code in (*range(32), *range(127, 160)))
        payload = controls + '\x1b]0;poison\x07\x1b[31m\x9b32m'
        with tempfile.TemporaryDirectory() as folder:
            transcript = Path(folder) / 'transcript.jsonl'
            transcript.write_text(json.dumps({'message': {'content': [
                {'type': 'tool_use', 'name': 'Skill', 'input': {'skill': 'skill' + payload}},
                {'type': 'tool_use', 'name': 'Agent', 'input': {'subagent_type': 'agent' + payload}},
                {'type': 'tool_use', 'name': 'Task', 'input': {'subagent_type': 'task' + payload}},
                {'type': 'tool_use', 'name': 'mcp__server' + payload + '__read', 'input': {}}]}}) + '\n')
            value = json.dumps({'model': {'display_name': 'model' + payload},
                                'context_window': {'used_percentage': 10},
                                'transcript_path': str(transcript)})
            output = self.run_script(value, TMPDIR=folder)
            for label in ('model', 'skill', 'agent', 'task', 'server'):
                self.assertIn(label + ']0;poison[31m32m', output)
            self.assertNotRegex(output.replace('\n', ''), r'[\x00-\x1f\x7f-\x9f]')
            cache_dir = Path(folder) / f'cc-statusline-{os.getuid()}'
            caches = list(cache_dir.iterdir())
            self.assertEqual(len(caches), 1)
            caches[0].write_text(f'{transcript.stat().st_size}\npoisoned' + payload + '\n')
            output = self.run_script(value, TMPDIR=folder)
            self.assertIn('poisoned]0;poison[31m32m', output)
            self.assertNotRegex(output.replace('\n', ''), r'[\x00-\x1f\x7f-\x9f]')

    def test_empty_input(self):
        self.assertEqual(self.run_script('', CLAUDE_CONFIG_DIR=''), '')

    def test_missing_jq(self):
        with tempfile.TemporaryDirectory() as folder:
            # cat is needed to consume stdin; jq is deliberately absent.
            Path(folder, 'cat').symlink_to(shutil.which('cat'))
            result = subprocess.run(['/bin/bash', str(SCRIPT)], input='{}', text=True,
                                    capture_output=True, env={**os.environ, 'PATH': folder})
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
