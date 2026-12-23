import json
import os
import pty
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import tomllib

ROOT = Path(__file__).resolve().parents[1]


class Launcher(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='.t6-', dir=ROOT)
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve() / 'home'
        self.global_root = self.home / '.spellbook'
        for name in ('engine', 'catalog', 'profiles'):
            shutil.copytree(ROOT / name, self.global_root / name,
                            ignore=shutil.ignore_patterns('skills') if name == 'catalog' else None)
        # Offline fixtures: launcher tests must not depend on installed vendors.
        # These launcher fixtures exercise a single fake plugin; catalog activation is
        # covered separately by ShippedPluginProfiles.
        full = self.global_root / "profiles/full.toml"
        text, count = re.subn(r'(?m)^plugins\s*=.*$', 'plugins = ["spells"]', full.read_text())
        self.assertEqual(count, 1, 'profiles/full.toml needs one plugins line')
        full.write_text(text)
        for skill in ('tdd', 'grilling', 'research', 'caveman'):
            source = self.global_root / 'catalog/skills' / skill
            source.mkdir(parents=True)
            (source / 'SKILL.md').write_text('test skill\n')
        plugins = self.global_root / 'local/plugins'
        plugins.mkdir(parents=True)
        (plugins / 'spells.toml').write_text('name="spells"\nsource={git="https://example.test/spells.git"}\nmarketplace="spell"\nplugins=["spell"]')
        (self.global_root / 'local/rules/personal').mkdir(parents=True)
        (self.global_root / 'local/rules/personal/rule.md').write_text('owner private rule')
        (self.global_root / 'local/settings').mkdir()
        (self.global_root / 'local/settings/personal.json').write_text('{}')
        self.cwd = self.home / 'project/src'
        self.cwd.mkdir(parents=True)
        self.bin = self.home / 'bin'
        self.bin.mkdir()
        for tool in ('claude', 'codex'):
            exe = self.bin / tool
            exe.write_text(f'#!{sys.executable}\nimport json, os, sys\n'
                           'from pathlib import Path\n'
                           'if sys.argv[1:2] == ["plugin"]:\n'
                           ' p=Path(os.environ["CLAUDE_CONFIG_DIR"])/"plugins"; p.mkdir(exist_ok=True)\n'
                           ' with (p/"calls").open("a") as f: f.write(json.dumps(sys.argv[1:])+"\\n")\n'
                           ' if os.getenv("TEST_PLUGIN_FAIL"): print("fixture install failed",file=sys.stderr); sys.exit(1)\n'
                           ' if sys.argv[2] == "install": (p/"installed_plugins.json").write_text(json.dumps({"version":2,"plugins":{sys.argv[3]:[{"scope":"user","installPath":"cache"}]}}))\n'
                           ' sys.exit(0)\n'
                           'print(json.dumps({"args":sys.argv[1:], "claude":os.getenv("CLAUDE_CONFIG_DIR"), "codex":os.getenv("CODEX_HOME"), "session":os.getenv("SPELLBOOK_SESSION")}))\n')
            exe.chmod(0o755)
        self.env = {**os.environ, 'HOME': str(self.home), 'PATH': str(self.bin) + os.pathsep + os.environ['PATH']}
        self.env.pop('SPELLBOOK_SESSION', None)

    def cli(self, *args, **kwargs):
        # Model an owner terminal; the real runner may descend from Codex.
        wrapper = ("import sys,runpy; from pathlib import Path; "
                   "sys.path.insert(0,str(Path(sys.argv[1]).parent)); "
                   "import spellbook_lib.owner as owner; owner.agent_ancestor=lambda:False; "
                   "sys.argv=sys.argv[1:]; runpy.run_path(sys.argv[0],run_name='__main__')")
        command = [sys.executable, '-I', '-c', wrapper, str(self.global_root / 'engine/spellbook'), *args]
        env = kwargs.get('env', self.env)
        interactive_default = args[0] in ('init', 'trust', 'untrust', 'use', 'save', 'add-tool')
        if kwargs.get('interactive', interactive_default):
            directory = ((self.cwd / args[1]).resolve() if len(args) > 1 else self.cwd) if args[0] in ('init', 'trust', 'untrust') else self.cwd
            default_confirmation = 'y' if args[0] == 'save' else directory.name
            master, slave = pty.openpty()
            try:
                process = subprocess.Popen(command, stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           cwd=self.cwd, env=env, text=True)
                try:
                    os.write(master, (kwargs.get('confirmation', default_confirmation) + '\n').encode())
                    stdout, stderr = process.communicate(timeout=10)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.communicate()
                return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
            finally:
                os.close(master)
                os.close(slave)
        return subprocess.run(command, cwd=self.cwd, env=env, text=True, capture_output=True)

    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_missing_tool_prompts_only_an_owner_and_relaunches_with_same_account(self):
        target = self.global_root / 'local/profiles/work-dev.toml'
        target.parent.mkdir()
        original = '# work setup\ntools = [ "claude" ] # clients\n'
        target.write_text(original)
        (self.global_root / 'local/folder-profiles').write_text(f'{self.cwd} work work-dev\n')
        noninteractive = self.cli('codex')
        self.assertIn('spellbook add-tool codex --harness work-dev', noninteractive.stderr)
        self.assertEqual(noninteractive.returncode, 1)
        declined = self.cli('codex', interactive=True, confirmation='')
        self.assertIn("Add 'codex' to harness 'work-dev'?", declined.stderr)
        self.assertEqual(declined.returncode, 1)
        managed_env = {**self.env, 'SPELLBOOK_SESSION': '1'}
        refused = self.cli('add-tool', 'codex', '--harness', 'work-dev', env=managed_env)
        self.assertEqual(refused.returncode, 1)
        self.assertIn('owner-only', refused.stderr)
        self.assertEqual(target.read_text(), original)
        result = self.ok(self.cli('codex', interactive=True))
        self.assertEqual(json.loads(result.stdout)['codex'],
                         str(self.global_root / 'runtime/codex/work/work-dev'))
        self.assertEqual(target.read_text(), original.replace('"claude"', '"claude", "codex"'))
        self.assertEqual(json.loads(self.ok(self.cli('claude')).stdout)['claude'],
                         str(self.global_root / 'runtime/claude/work/work-dev'))

    def test_add_tool_keeps_multiline_toml_and_is_idempotent(self):
        target = self.global_root / 'profiles/partial.toml'
        original = target.read_text().replace('tools    = ["claude"]',
                                             'tools    = [\n  "claude", # keep\n]')
        self.assertNotEqual(target.read_text(), original)
        target.write_text(original)
        self.ok(self.cli('add-tool', 'codex', '--harness', 'partial'))
        expected = original.replace('"claude"', '"claude", "codex"')
        self.assertEqual(target.read_text(), expected)
        self.assertIn('already supports codex',
                      self.ok(self.cli('add-tool', 'codex', '--harness', 'partial', interactive=False)).stderr)
        self.assertEqual(target.read_text(), expected)

    def test_vanilla_launch_has_no_rules_or_skills_and_scoped_environment(self):
        self.env['CLAUDE_CONFIG_DIR'] = '/inherited/orca'
        result = self.ok(self.cli('claude', '--profile', 'vanilla', '--model', 'test'))
        payload = json.loads(result.stdout)
        runtime = self.global_root / 'runtime/claude/personal/vanilla'
        self.assertEqual(payload['claude'], str(runtime))
        self.assertEqual(payload['args'], ['--model', 'test'])
        self.assertEqual(self.env['CLAUDE_CONFIG_DIR'], '/inherited/orca')
        self.assertEqual(list((runtime / 'skills').iterdir()), [])
        settings = json.loads((runtime / 'settings.json').read_text())
        self.assertNotIn('SessionStart', settings['hooks'])
        self.assertFalse((runtime / 'CLAUDE.md').exists())
        self.assertIn('log in once', result.stderr)
        self.assertNotIn('log in once', self.ok(self.cli('claude', '--profile', 'vanilla')).stderr)

    def test_project_init_trust_use_and_launch_from_subfolder(self):
        project = self.home / 'project'
        harness = project / '.spellbook'
        self.ok(self.cli('init', str(project)))
        self.assertFalse((harness / 'engine').exists())
        self.assertTrue((harness / 'catalog/rules').is_dir())
        ignored = self.ok(self.cli('claude', '--profile', 'vanilla'))
        self.assertIn('Untrusted project harness at', ignored.stderr)
        self.ok(self.cli('trust', str(project)))
        self.cwd = project
        self.ok(self.cli('use', 'vanilla'))
        self.cwd = project / 'src'
        payload = json.loads(self.ok(self.cli('claude')).stdout)
        self.assertEqual(payload['claude'], str(harness / 'runtime/claude/personal/vanilla'))
        self.assertEqual((harness / 'local/folder-profiles').read_text().strip(), '. personal vanilla')
        overridden = json.loads(self.ok(self.cli('claude', '--profile', 'partial')).stdout)
        self.assertEqual(overridden['claude'], str(harness / 'runtime/claude/personal/partial'))
        self.ok(self.cli('untrust', str(project)))
        result = self.ok(self.cli('claude', '--profile', 'vanilla'))
        self.assertIn('Untrusted project harness at', result.stderr)
        self.assertEqual(json.loads(result.stdout)['claude'], str(self.global_root / 'runtime/claude/personal/vanilla'))

    def boot(self, profile, harness=None):
        return subprocess.run([sys.executable, '-I', str(self.global_root / 'engine/boot-hook'),
                               '--harness', str(harness or self.global_root), '--profile', profile],
                              input=json.dumps({'cwd': str(self.cwd)}), env=self.env, capture_output=True, text=True)

    def test_session_start_real_entrypoint_merges_project_default_and_reports_untrusted(self):
        project = self.home / 'project'
        harness = project / '.spellbook'
        self.ok(self.cli('init', str(project)))
        ignored = self.ok(self.boot('full'))
        self.assertIn('Untrusted project harness at', json.loads(ignored.stdout)['hookSpecificOutput']['additionalContext'])
        self.ok(self.cli('trust', str(project)))
        (harness / 'profiles/project.toml').write_text('tools=["claude"]\nrules=["project"]\nhooks=["boot"]')
        rules = harness / 'local/rules/project'
        rules.mkdir(parents=True)
        (rules / 'test.md').write_text('PROJECT RULE MARKER')
        (harness / 'local/folder-profiles').write_text('. project\n')
        result = self.ok(self.boot('full'))
        self.assertIn('PROJECT RULE MARKER', json.loads(result.stdout)['hookSpecificOutput']['additionalContext'])
        vanilla = self.ok(self.boot('vanilla', harness))
        self.assertEqual(json.loads(vanilla.stdout)['hookSpecificOutput']['additionalContext'], '')

    def test_show_and_sync_reject_oversized_core_before_rendering(self):
        (self.global_root / 'catalog/rules/core/huge.md').write_text('C' * 9501)
        for args in (('show', 'full'), ('sync', '--harness', 'full', '--tool', 'claude')):
            with self.subTest(args=args):
                result = self.cli(*args)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('core rules', result.stderr)
                self.assertIn('9500', result.stderr)
        self.assertFalse((self.global_root / 'runtime').exists())

    def test_sync_is_idempotent_and_force_rebuilds_preserving_foreign_hooks(self):
        first = self.ok(self.cli('sync', '--profile', 'vanilla', '--tool', 'claude'))
        runtime = self.global_root / 'runtime/claude/personal/vanilla'
        settings = runtime / 'settings.json'
        self.assertIn(str(runtime), first.stdout)
        stamp = settings.stat().st_mtime_ns
        self.ok(self.cli('sync', '--profile', 'vanilla', '--tool', 'claude'))
        self.assertEqual(settings.stat().st_mtime_ns, stamp)
        value = json.loads(settings.read_text())
        foreign = {'hooks': [{'type': 'command', 'command': '/opt/orca/boot'}]}
        value['hooks']['SessionStart'] = [foreign]
        settings.write_text(json.dumps(value))
        stamp = settings.stat().st_mtime_ns
        self.ok(self.cli('sync', '--profile', 'vanilla', '--tool', 'claude', '--force'))
        self.assertNotEqual(settings.stat().st_mtime_ns, stamp)
        self.assertEqual(json.loads(settings.read_text())['hooks']['SessionStart'], [foreign])

    def test_draft_add_and_save_profile_and_show(self):
        self.ok(self.cli('use', 'vanilla'))
        self.ok(self.cli('add', 'skill', 'tdd'))
        self.ok(self.cli('add', 'rule', 'core'))
        self.ok(self.cli('add', 'skill', 'tdd'))
        draft = self.global_root / 'state/draft.toml'
        self.assertTrue(draft.is_file())
        self.ok(self.cli('save', 'custom'))
        shown = self.ok(self.cli('show', 'custom')).stdout
        self.assertIn('skills    tdd', shown)
        self.assertIn('rules     core', shown)
        self.assertIn('boot', shown)
        self.assertIn('custom', self.ok(self.cli('list')).stdout)
        self.assertFalse(draft.exists())
        self.ok(self.cli('sync', '--profile', 'custom', '--tool', 'claude'))
        self.assertTrue((self.global_root / 'runtime/claude/personal/custom/skills/tdd').is_symlink())
        rejected = self.cli('add', 'rule', '../escape')
        self.assertNotEqual(rejected.returncode, 0)
        self.assertFalse(draft.exists())

    def test_draft_add_save_preserves_links_table_and_absence(self):
        recipe = self.global_root / 'profiles/vanilla.toml'
        original = recipe.read_text()
        for index, links in enumerate((None, {}, {'factory.env': '~/projects/factory/.env'})):
            with self.subTest(links=links):
                table = '' if links is None else '\n[links]\n' + ''.join(
                    f'{json.dumps(name)} = {json.dumps(target)}\n' for name, target in links.items())
                recipe.write_text(original + table)
                self.ok(self.cli('use', 'vanilla'))
                self.ok(self.cli('add', 'skill', 'tdd'))
                draft = self.global_root / 'state/draft.toml'
                self.assertEqual(tomllib.loads(draft.read_text()).get('links'), links)
                self.ok(self.cli('save', f'custom-{index}'))
                saved = tomllib.loads((self.global_root / f'profiles/custom-{index}.toml').read_text())
                self.assertEqual(saved.get('links'), links)
                self.assertIn('tdd', saved['skills'])
                self.assertFalse(draft.exists())

    def test_zsh_wrappers_leave_parent_environment_unchanged(self):
        result = subprocess.run(['/bin/zsh', '-f', '-c',
                                 'source "$1"; unset _spellbook_executable; claude --profile vanilla --version; print -r -- "parent:${CLAUDE_CONFIG_DIR-unset}"',
                                 'zsh', str(self.global_root / 'engine/init.zsh')], cwd=self.cwd,
                                env=self.env, capture_output=True, text=True)
        self.ok(result)
        lines = result.stdout.splitlines()
        self.assertEqual(json.loads(lines[0])['args'], ['--version'])
        self.assertEqual(lines[1], 'parent:' + self.env.get('CLAUDE_CONFIG_DIR', 'unset'))

    def test_prepare_runs_each_time_and_failure_stops_launch(self):
        from test_render_plugins import marketplace
        source = self.global_root / 'local/plugins/spells'
        marketplace(source, 'spell', ('spell',))
        (source / 'bin').mkdir()
        script = source / 'bin/skills-sync'
        script.write_text('#!/bin/sh\necho prepared >> calls\n')
        script.chmod(0o755)
        (source.parent / 'spells.toml').write_text(
            'name="spells"\nsource={path="spells"}\nmarketplace="spell"\nplugins=["spell"]\n'
            'prepare=["bin/skills-sync", "--claude-if-stale"]\n')
        self.ok(self.cli('sync', '--tool', 'claude'))
        self.ok(self.cli('claude', '--version'))
        self.assertEqual((source / 'calls').read_text().splitlines(), ['prepared', 'prepared'])
        script.write_text('#!/bin/sh\necho preparation-failed >&2\nexit 7\n')
        failed = self.cli('claude', '--version')
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn('preparation-failed', failed.stderr)
        self.assertNotIn('"args"', failed.stdout)

    def test_sync_and_launch_install_only_when_missing(self):
        runtime = self.global_root / 'runtime/claude/personal/full'
        for command in [('sync', '--tool', 'claude'), ('claude', '--version')]:
            if runtime.exists():
                shutil.rmtree(runtime)
            self.ok(self.cli(*command))
            self.ok(self.cli(*command))
            calls = [json.loads(line) for line in (runtime / 'plugins/calls').read_text().splitlines()]
            self.assertEqual(sum(call[1] == 'install' for call in calls), 1)
            (runtime / 'plugins/installed_plugins.json').unlink()
            failed = self.cli(*command, env={**self.env, 'TEST_PLUGIN_FAIL': '1'})
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn('fixture install failed', failed.stderr)

    def test_snapshot_wrappers_with_space_in_path(self):
        directory = self.home / 'engine with space'
        directory.mkdir()
        shutil.copy(ROOT / 'engine/init.zsh', directory)
        executable = directory / 'spellbook'
        executable.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n')
        executable.chmod(0o755)
        result = subprocess.run(['/bin/zsh', '-f', '-c',
            'source "$1"; unset _spellbook_executable; spellbook hello; claude world; codex test',
            'zsh', str(directory / 'init.zsh')], capture_output=True, text=True)
        self.ok(result)
        self.assertEqual(result.stdout.splitlines(), ['hello', 'claude world', 'codex test'])

    def test_snapshot_wrappers_with_newline_in_path(self):
        directory = self.home / 'engine\nwith newline'
        directory.mkdir()
        shutil.copy(ROOT / 'engine/init.zsh', directory)
        executable = directory / 'spellbook'
        executable.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n')
        executable.chmod(0o755)
        result = subprocess.run(['/bin/zsh', '-f', '-c',
            'source "$1"; unset _spellbook_executable; spellbook hello; claude world; codex test',
            'zsh', str(directory / 'init.zsh')], capture_output=True, text=True)
        self.ok(result)
        self.assertEqual(result.stdout.splitlines(), ['hello', 'claude world', 'codex test'])

    def test_launch_rejects_tools_mismatch_missing_python_and_missing_executable(self):
        (self.global_root / 'profiles/only-codex.toml').write_text('tools=["codex"]')
        mismatch = self.cli('claude', '--profile', 'only-codex')
        self.assertNotEqual(mismatch.returncode, 0)
        self.assertIn('not listed in tools', mismatch.stderr)
        env = {**self.env, 'PATH': str(self.bin)}
        missing = self.cli('claude', '--profile', 'vanilla', env=env)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn('python3 must be on PATH', missing.stderr)
        (self.bin / 'python3').symlink_to(sys.executable)
        (self.bin / 'claude').unlink()
        missing = self.cli('claude', '--profile', 'vanilla', env=env)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn('claude is not on PATH', missing.stderr)
        self.assertFalse((self.global_root / 'runtime').exists())

    def test_codex_launch_passes_home_and_arguments(self):
        # Native Codex rendering belongs to T9; only the process environment is T6.
        (self.global_root / 'catalog/hooks/guards/codex.json').write_text('{}')
        result = self.ok(self.cli('codex', '--profile=vanilla', '--', '--profile', 'tool-profile'))
        self.assertEqual(json.loads(result.stdout)['codex'], str(self.global_root / 'runtime/codex/personal/vanilla'))
        self.assertEqual(json.loads(result.stdout)['session'], '1')
        self.assertEqual(json.loads(result.stdout)['args'], ['--profile', 'tool-profile'])

    def test_global_folder_mapping_and_explicit_empty_profile(self):
        project = self.home / 'project'
        self.cwd = project
        self.ok(self.cli('use', 'vanilla'))
        self.cwd = project / 'src'
        self.assertEqual(json.loads(self.ok(self.cli('claude')).stdout)['claude'],
                         str(self.global_root / 'runtime/claude/personal/vanilla'))
        result = self.cli('claude', '--profile=')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('profile name', result.stderr)

    def test_project_mapping_rejects_escape_and_missing_mapping_does_not_merge(self):
        project = self.home / 'project'
        harness = project / '.spellbook'
        self.ok(self.cli('init', str(project)))
        self.ok(self.cli('trust', str(project)))
        result = self.ok(self.boot('vanilla'))
        self.assertEqual(json.loads(result.stdout)['hookSpecificOutput']['additionalContext'], '')
        (harness / 'local/folder-profiles').write_text('../elsewhere vanilla\n')
        invalid = self.cli('claude')
        self.assertNotEqual(invalid.returncode, 0)
        self.assertIn('inside the project', invalid.stderr)

    def test_owner_mutations_require_tty_even_without_session_marker(self):
        project = self.home / 'project'
        for args in (('trust', str(project)), ('untrust', str(project)), ('init', str(project)),
                     ('use', 'vanilla'), ('save', 'custom')):
            with self.subTest(command=args[0]):
                result = self.cli(*args, interactive=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('trust changes are owner-only: run this in your own terminal', result.stderr)
        self.assertFalse((self.global_root / 'local/trusted-folders').exists())
        self.assertFalse((project / '.spellbook').exists())
        self.assertFalse((self.global_root / 'local/folder-profiles').exists())
        self.assertFalse((self.global_root / 'profiles/custom.toml').exists())

    def test_session_marker_refuses_owner_mutations_even_with_tty(self):
        project = self.home / 'project'
        env = {**self.env, 'SPELLBOOK_SESSION': ''}
        for args in (('trust', str(project)), ('untrust', str(project)), ('init', str(project)),
                     ('use', 'vanilla'), ('save', 'custom')):
            with self.subTest(command=args[0]):
                result = self.cli(*args, env=env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('trust changes are owner-only: run this in your own terminal', result.stderr)
        self.assertFalse((self.global_root / 'local/trusted-folders').exists())
        self.assertFalse((project / '.spellbook').exists())

    def test_owner_confirmation_requires_correct_folder_name(self):
        project = self.home / 'project'
        refused = self.cli('trust', str(project), confirmation='wrong')
        self.assertNotEqual(refused.returncode, 0)
        self.assertFalse((self.global_root / 'local/trusted-folders').exists())
        self.ok(self.cli('trust', str(project)))
        self.assertEqual((self.global_root / 'local/trusted-folders').read_text(), str(project) + '\n')
        self.ok(self.cli('untrust', str(project)))
        self.assertEqual((self.global_root / 'local/trusted-folders').read_text(), '')

    def test_launcher_sets_session_marker_only_in_child_environment(self):
        result = self.ok(self.cli('claude', '--profile', 'vanilla'))
        self.assertEqual(json.loads(result.stdout)['session'], '1')
        self.assertNotIn('SPELLBOOK_SESSION', self.env)

    def test_add_remains_available_in_a_session_without_tty(self):
        result = self.ok(self.cli('add', 'skill', 'tdd', env={**self.env, 'SPELLBOOK_SESSION': '1'}, interactive=False))
        self.assertEqual(result.stdout, '')
        self.assertTrue((self.global_root / 'state/draft.toml').is_file())
