import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'engine'))
from spellbook_lib.boot import collect_rules, build_context, merge_project_rules, main


class Boot(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def rule_set(self, name, files):
        directory = self.root / name
        directory.mkdir()
        for filename, content in files.items():
            (directory / filename).write_text(content, encoding='utf-8')
        return directory

    def test_collects_profile_order_then_filename_and_estimates_utf8_bytes(self):
        first = self.rule_set('first', {'z.md': 'abcdefgh', 'a.md': 'ééé', 'ignore.txt': 'ignored'})
        second = self.rule_set('second', {'b.md': '12345678901'})
        rules = collect_rules({'first': first, 'second': second})
        self.assertEqual([(r.rule_set, r.path.name, r.bytes, r.tokens) for r in rules],
                         [('first', 'a.md', 6, 1), ('first', 'z.md', 8, 2), ('second', 'b.md', 11, 2)])
        self.assertIn('ééé', build_context(rules, []))

    def test_budget_preserves_core_and_drops_whole_files_in_reverse_order(self):
        from contextlib import redirect_stderr
        core = self.rule_set('core', {'a.md': 'CORE' * 1000})
        extra = self.rule_set('extra', {'a.md': 'A' * 4000, 'z.md': 'Z' * 4000})
        rules = collect_rules({'core': core, 'extra': extra})
        errors = io.StringIO()
        with redirect_stderr(errors):
            context = build_context(rules, [])
        self.assertLessEqual(len(context), 9500)
        warning = context.splitlines()[0]
        self.assertIn('9500', warning)
        self.assertIn('extra/z.md', warning)
        self.assertIn('dropped: extra/z.md', warning)
        self.assertEqual(errors.getvalue().strip(), warning)
        self.assertIn('CORE' * 1000, context)
        self.assertIn('A' * 4000, context)
        self.assertNotIn('Z' * 4000, context)

    def test_reverse_profile_order_keeps_core_even_when_core_is_last(self):
        from contextlib import redirect_stderr
        first = self.rule_set('first', {'a.md': 'FIRST' * 700})
        last = self.rule_set('last', {'a.md': 'LAST' * 900})
        core = self.rule_set('core', {'a.md': 'CORE' * 900})
        with redirect_stderr(io.StringIO()):
            context = build_context(collect_rules({'first': first, 'last': last, 'core': core}), [])
        self.assertIn('dropped: last/a.md', context.splitlines()[0])
        self.assertIn('FIRST' * 700, context)
        self.assertIn('CORE' * 900, context)
        self.assertLessEqual(len(context), 9500)

    def test_oversized_core_fails_explicitly_without_truncation(self):
        from contextlib import redirect_stderr
        core = self.rule_set('core', {'a.md': 'C' * 10000})
        with redirect_stderr(io.StringIO()), self.assertRaisesRegex(ValueError, 'preserving core'):
            build_context(collect_rules({'core': core}), [])

    def test_under_budget_is_unchanged(self):
        rules = collect_rules({'core': self.rule_set('core', {'a.md': 'é'})})
        self.assertEqual(build_context(rules, ['notice']), 'notice\n\n## core/a.md\n\né')

    def run_hook(self, *, project=False, ignored=(), profile='full', payload=None, project_default='project-dev', replace_home=False, outside_rule=False):
        global_root = ROOT
        active_root = self.root / 'project' if project else global_root
        home_rules = {} if profile == 'vanilla' else {'home': self.rule_set('home', {'home.md': 'HOME RULE'})}
        if outside_rule:
            secret = self.root / 'credentials'
            secret.write_text('PRIVATE CREDENTIALS', encoding='utf-8')
            (home_rules['home'] / 'x.md').symlink_to(secret)
        project_rules = {('home' if replace_home else 'project'): self.rule_set('project-rules', {'local.md': 'PROJECT RULE'})} if project else {}
        active = SimpleNamespace(root=active_root, scope='project' if project else 'global', ignored=ignored)
        calls = []

        def resolve_profile(selection, name, global_path):
            calls.append((selection.root, name))
            return SimpleNamespace(pieces={'rules': project_rules if selection.root == active_root and project and name == project_default else home_rules})

        resolver = SimpleNamespace(resolve=lambda *args: active, resolve_profile=resolve_profile,
                                   project_profile=lambda selection: project_default)
        output = io.StringIO()
        code = main(['--harness', str(global_root), '--profile', profile],
                    io.StringIO(json.dumps(payload if payload is not None else {'cwd': str(self.root)})), output, resolver)
        return code, output.getvalue(), calls

    def test_session_start_injects_home_rules(self):
        code, output, calls = self.run_hook()
        self.assertEqual(code, 0)
        envelope = json.loads(output)['hookSpecificOutput']
        self.assertEqual(envelope['hookEventName'], 'SessionStart')
        self.assertIn('HOME RULE', envelope['additionalContext'])

    def test_orca_appends_trusted_project_rules(self):
        code, output, calls = self.run_hook(project=True)
        self.assertEqual(code, 0)
        context = json.loads(output)['hookSpecificOutput']['additionalContext']
        self.assertLess(context.index('HOME RULE'), context.index('PROJECT RULE'))
        self.assertEqual(calls, [(ROOT, 'full'), (self.root / 'project', 'project-dev')])

    def test_untrusted_install_gets_one_notice_line(self):
        ignored = self.root / 'untrusted\nname' / '.spellbook'
        code, output, calls = self.run_hook(ignored=(ignored,))
        context = json.loads(output)['hookSpecificOutput']['additionalContext']
        self.assertEqual(context.count('Untrusted project harness at'), 1)
        self.assertIn('The user can trust it by running spellbook trust in their own terminal.', context)
        self.assertNotIn('untrusted\nname', context)
        self.assertEqual(len(calls), 1)

    def test_invalid_cwd_is_rejected_before_resolution(self):
        for payload in ({}, {'cwd': None}, {'cwd': ''}, {'cwd': 'relative'}, []):
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, 'cwd'):
                main(['--harness', str(ROOT), '--profile', 'full'],
                     io.StringIO(json.dumps(payload)), io.StringIO(), None)

    def test_missing_rule_set_names_the_path_and_rule(self):
        with self.assertRaisesRegex(ValueError, 'absent.*missing'):
            collect_rules({'missing': self.root / 'absent'})

    def test_merge_is_additive_but_preserves_core_without_mutation(self):
        home = {'core': Path('home-core'), 'style': Path('home-style')}
        project = {'core': Path('project-core'), 'work': Path('project-work')}
        merged = merge_project_rules(home, project)
        self.assertEqual(list(merged), ['core', 'style', 'work'])
        self.assertEqual(merged['core'], Path('home-core'))
        self.assertEqual(home['core'], Path('home-core'))

    def test_empty_profile_has_zero_estimated_tokens(self):
        self.assertEqual(collect_rules({}), [])
        self.assertEqual(build_context([], []), '')

    def test_project_core_cannot_replace_global_position(self):
        merged = merge_project_rules({'core': Path('global'), 'style': Path('style')},
                                     {'core': Path('project')})
        self.assertEqual(list(merged.items()), [('core', Path('global')), ('style', Path('style'))])

    def test_project_core_without_profile_core_is_ignored_with_notice(self):
        from contextlib import redirect_stderr
        errors = io.StringIO()
        with redirect_stderr(errors):
            merged = merge_project_rules({}, {'core': Path('project/core'), 'extra': Path('extra')})
        self.assertEqual(merged, {'extra': Path('extra')})
        self.assertIn('core', errors.getvalue())
        self.assertIn('ignored', errors.getvalue())

    def test_new_project_rule_set_is_appended(self):
        merged = merge_project_rules({'style': Path('style')}, {'work': Path('work')})
        self.assertEqual(list(merged.items()), [('style', Path('style')), ('work', Path('work'))])

    def test_direct_entrypoint_requires_harness_and_profile(self):
        result = subprocess.run([sys.executable, '-I', str(ROOT / 'engine' / 'boot-hook')],
                                input='{}', capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')
        self.assertIn('--harness, --profile', result.stderr)

    def test_project_without_default_does_not_merge(self):
        code, output, calls = self.run_hook(project=True, project_default=None)
        self.assertEqual(code, 0)
        context = json.loads(output)['hookSpecificOutput']['additionalContext']
        self.assertIn('HOME RULE', context)
        self.assertNotIn('PROJECT RULE', context)
        self.assertEqual(calls, [(ROOT, 'full')])

    def test_project_default_replaces_same_name_rule_set(self):
        code, output, calls = self.run_hook(project=True, replace_home=True)
        self.assertEqual(code, 0)
        context = json.loads(output)['hookSpecificOutput']['additionalContext']
        self.assertIn('PROJECT RULE', context)
        self.assertNotIn('HOME RULE', context)
        self.assertEqual(calls[-1], (self.root / 'project', 'project-dev'))

    def test_boot_behavior_does_not_depend_on_runtime_profile_name(self):
        code, output, calls = self.run_hook(project=True, profile='vanilla')
        self.assertEqual(code, 0)
        self.assertIn('PROJECT RULE', json.loads(output)['hookSpecificOutput']['additionalContext'])
        self.assertEqual(calls[-1], (self.root / 'project', 'project-dev'))

    def test_outside_rule_symlink_is_skipped_with_notice_and_regular_file_loads(self):
        directory = self.rule_set('safe', {'regular.md': 'REGULAR RULE'})
        secret = self.root / 'credentials'
        secret.write_text('PRIVATE CREDENTIALS', encoding='utf-8')
        (directory / 'x.md').symlink_to(secret)
        notices = []
        rules = collect_rules({'safe': directory}, notices)
        self.assertEqual([rule.path.name for rule in rules], ['regular.md'])
        self.assertEqual(notices, ['rule file x.md skipped: points outside its rule set'])
        context = build_context(rules, notices)
        self.assertIn('REGULAR RULE', context)
        self.assertIn(notices[0], context)
        self.assertNotIn('PRIVATE CREDENTIALS', context)

    def test_session_start_reports_outside_rule_without_injecting_its_contents(self):
        code, output, calls = self.run_hook(outside_rule=True)
        self.assertEqual(code, 0)
        context = json.loads(output)['hookSpecificOutput']['additionalContext']
        self.assertNotIn('PRIVATE CREDENTIALS', context)
        self.assertIn('HOME RULE', context)
        self.assertIn('rule file x.md skipped: points outside its rule set', context)

    def test_nonregular_and_dangling_rule_entries_are_skipped(self):
        directory = self.rule_set('mixed', {'regular.md': 'REGULAR RULE'})
        (directory / 'directory.md').mkdir()
        (directory / 'dangling.md').symlink_to(self.root / 'missing')
        notices = []
        rules = collect_rules({'mixed': directory}, notices)
        self.assertEqual([rule.path.name for rule in rules], ['regular.md'])
        self.assertEqual(notices, [
            'rule file dangling.md skipped: points outside its rule set',
            'rule file directory.md skipped: points outside its rule set',
        ])

    def test_rule_symlink_inside_canonical_rule_set_is_allowed(self):
        directory = self.rule_set('inside', {'regular.md': 'REGULAR RULE'})
        (directory / 'alias.md').symlink_to(directory / 'regular.md')
        notices = []
        rules = collect_rules({'inside': directory}, notices)
        self.assertEqual(len(rules), 2)
        self.assertEqual(notices, [])
        self.assertIn('REGULAR RULE', build_context(rules, notices))
