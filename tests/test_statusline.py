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
        # A new session has no controlling terminal, so width comes only from the environment given here.
        # The theme is pinned so the theme saved in this install never changes what the tests see.
        result = subprocess.run(['bash', str(SCRIPT)], input=value, text=True, capture_output=True,
                                start_new_session=True,
                                env={**os.environ, 'COLUMNS': '', 'STATUSLINE_WIDTH': '',
                                     'STATUSLINE_THEME': 'matrix', **environment})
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
            self.assertEqual(rows[0], '▌OPERATOR   sample/full')
            self.assertIn('▌CONSTRUCT  ' + 'Sample model'.ljust(27) + ' ┃ SIGNAL ', rows[1])
            # No current_usage in the payload: tokens are estimated from the window and marked with "~".
            self.assertIn('━' * 20 + ' ~160k/150k !! FIND AN EXIT', rows[1])
            self.assertIn('▌UPLINK     5H ' + '━' * 20 + ' 75% ┃ WEEK   ' + '━' * 20 + ' 60%', rows[2])
            # Right cells and their gauges start in the same column on every row.
            self.assertEqual(rows[1].index('┃'), rows[2].index('┃'))
            self.assertEqual(rows[1].index('━'), rows[2].index('━', rows[2].index('┃')))
            self.assertEqual(rows[3], '▌PROGRAMS   SKILL research ┃ AGENT Explore ┃ MCP sample')
            self.assertEqual(rows[4], '▌EXIT       copy: /spell:handoff <slug>')

    @unittest.skipUnless(shutil.which('jq'), 'jq required for populated status')
    def test_rows_padded_with_rain_to_width(self):
        value = json.dumps({'model': {'display_name': 'Sample model'},
                            'rate_limits': {'five_hour': {'used_percentage': 10}}})
        with tempfile.TemporaryDirectory() as folder:
            rows = self.run_script(value, STATUSLINE_WIDTH='100', CLAUDE_CONFIG_DIR='', HOME=folder).splitlines()
            narrow = self.run_script(value, STATUSLINE_WIDTH='20', CLAUDE_CONFIG_DIR='', HOME=folder).splitlines()
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertEqual(len(row), 96, row)
        self.assertTrue(rows[0].startswith('▌CONSTRUCT  Sample model '))
        self.assertEqual(narrow[0], '▌CONSTRUCT  Sample model')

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
            output = self.run_script(value, TMPDIR=folder, CLAUDE_CONFIG_DIR='', HOME=folder)
            for label in ('model', 'skill', 'agent', 'task', 'server'):
                self.assertIn(label + ']0;poison[31m32m', output)
            self.assertNotRegex(output.replace('\n', ''), r'[\x00-\x1f\x7f-\x9f]')
            cache_dir = Path(folder) / f'cc-statusline-{os.getuid()}'
            caches = list(cache_dir.iterdir())
            self.assertEqual(len(caches), 1)
            caches[0].write_text(f'{transcript.stat().st_size}\npoisoned' + payload + '\n')
            output = self.run_script(value, TMPDIR=folder, CLAUDE_CONFIG_DIR='', HOME=folder)
            self.assertIn('poisoned]0;poison[31m32m', output)
            self.assertNotRegex(output.replace('\n', ''), r'[\x00-\x1f\x7f-\x9f]')

    @unittest.skipUnless(shutil.which('jq'), 'jq required for populated status')
    def test_login_email_from_config_dir(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / 'runtime/claude/sample/full'
            config.mkdir(parents=True)
            (config / '.claude.json').write_text(json.dumps(
                {'oauthAccount': {'emailAddress': 'user@example.com\x1b[31m'}}))
            value = json.dumps({'model': {'display_name': 'Sample model'}})
            output = self.run_script(value, CLAUDE_CONFIG_DIR=str(config), HOME=folder)
            self.assertIn('▌OPERATOR   sample/full ┃ user@example.com[31m', output)
            self.assertNotIn('\x1b', output)

    @unittest.skipUnless(shutil.which('jq'), 'jq required for populated status')
    def test_missing_login_omits_email(self):
        with tempfile.TemporaryDirectory() as folder:
            value = json.dumps({'model': {'display_name': 'Sample model'}})
            output = self.run_script(value, CLAUDE_CONFIG_DIR='', HOME=folder)
            self.assertNotIn('OPERATOR', output)
            self.assertIn('▌CONSTRUCT  Sample model', output)

    @unittest.skipUnless(shutil.which('jq'), 'jq required for populated status')
    def test_fallout_theme_changes_titles_glyphs_and_filler(self):
        value = json.dumps({'model': {'display_name': 'Sample model'},
                            'context_window': {'used_percentage': 50},
                            'rate_limits': {'five_hour': {'used_percentage': 25},
                                            'seven_day': {'used_percentage': 40}}})
        with tempfile.TemporaryDirectory() as folder:
            rows = self.run_script(value, STATUSLINE_THEME='fallout', STATUSLINE_WIDTH='100',
                                   CLAUDE_CONFIG_DIR='', HOME=folder).splitlines()
        self.assertTrue(rows[0].startswith('> TERMINAL  Sample model'), rows[0])
        self.assertIn(' | RADS ' + '█' * 10 + '░' * 10 + ' 50% rads', rows[0])
        self.assertIn('> STATUS    AP ' + '█' * 15 + '░' * 5 + ' 75% | HP   ' + '█' * 12 + '░' * 8 + ' 60%', rows[1])
        self.assertEqual(rows[0].index('|'), rows[1].index('|'))
        self.assertEqual(rows[0].index('█'), rows[1].index('█', rows[1].index('|')))
        self.assertTrue(rows[2].startswith('> PERKS     no perks equipped  · · '), rows[2])
        for row in rows:
            self.assertEqual(len(row), 96, row)

    @unittest.skipUnless(shutil.which('jq'), 'jq required for populated status')
    def test_saved_theme_selects_the_look_and_bad_names_fall_back_to_matrix(self):
        value = json.dumps({'model': {'display_name': 'Sample model'}})
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'state').mkdir()
            saved = Path(folder) / 'state/statusline-theme'
            looks = {}
            for name in ('fallout\n', 'fallout', 'missing\n', '../themes/fallout\n', ''):
                saved.write_text(name)
                looks[name] = self.run_script(value, STATUSLINE_THEME='', SPELLBOOK_ROOT=folder,
                                              CLAUDE_CONFIG_DIR='', HOME=folder)
            saved.unlink()
            looks['none'] = self.run_script(value, STATUSLINE_THEME='', SPELLBOOK_ROOT=folder,
                                            CLAUDE_CONFIG_DIR='', HOME=folder)
            looks['env'] = self.run_script(value, STATUSLINE_THEME='Bad Name', SPELLBOOK_ROOT=folder,
                                           CLAUDE_CONFIG_DIR='', HOME=folder)
        self.assertIn('> TERMINAL  Sample model', looks['fallout\n'])
        self.assertIn('> TERMINAL  Sample model', looks['fallout'])
        for name in ('missing\n', '../themes/fallout\n', '', 'none', 'env'):
            self.assertIn('▌CONSTRUCT  Sample model', looks[name], name)

    def test_empty_input(self):
        self.assertEqual(self.run_script('', CLAUDE_CONFIG_DIR=''), '')

    def test_missing_jq(self):
        with tempfile.TemporaryDirectory() as folder:
            # cat is needed to consume stdin; jq is deliberately absent.
            Path(folder, 'cat').symlink_to(shutil.which('cat'))
            result = subprocess.run(['/bin/bash', str(SCRIPT)], input='{}', text=True,
                                    capture_output=True, env={**os.environ, 'PATH': folder})
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
