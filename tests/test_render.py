import json
import io
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))
from spellbook_lib.resolve import Active, ResolveError, resolve_profile
from spellbook_lib.render import RenderError, render


def link_skills(skills, dest, tool):
    dest.mkdir(exist_ok=True)
    for entry in dest.iterdir():
        if entry.is_symlink() and entry.name not in skills:
            entry.unlink()
    for name, source in skills.items():
        path = dest / name
        if not path.is_symlink():
            path.symlink_to(source, target_is_directory=True)


class Render(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='.t2-', dir=Path(__file__).resolve().parents[1])
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root / 'profiles').mkdir()
        guard = self.root / 'catalog/hooks/guards'
        guard.mkdir(parents=True)
        (guard / 'claude.json').write_text(json.dumps({'PreToolUse': [{'matcher': 'Bash', 'hooks': [
            {'type': 'command', 'command': 'python3 -I {piece}/guard.py'}]}]}))
        (guard / 'guard.py').write_text('pass')
        (self.root / 'catalog/settings').mkdir()
        (self.root / 'catalog/settings/permissions.json').write_text('{}')
        self.recipe = self.root / 'profiles/vanilla.toml'
        self.recipe.write_text('tools=["claude"]\nhooks=["guards"]')

    def resolved(self):
        return resolve_profile(Active(self.root, 'global'), 'vanilla', self.root)

    def link_recipe(self, target, tools='"claude"'):
        self.recipe.write_text(f'tools=[{tools}]\n[links]\n"factory.env" = {json.dumps(str(target))}\n')

    def test_env_links_refresh_remove_and_keep_unmanaged(self):
        target = self.root / 'factory.env'
        target.write_text('private')
        self.link_recipe(target)
        runtime = render(self.resolved(), 'claude', link_skills)
        self.assertEqual((runtime / 'factory.env').readlink(), target)
        (runtime / 'foreign.env').symlink_to(target)
        (runtime / 'session.data').write_text('keep')
        other = self.root / 'other.env'
        other.write_text('other')
        self.link_recipe(other)
        render(self.resolved(), 'claude', link_skills)
        self.assertEqual((runtime / 'factory.env').readlink(), other)
        self.recipe.write_text('tools=["claude"]')
        render(self.resolved(), 'claude', link_skills)
        self.assertFalse((runtime / 'factory.env').is_symlink())
        self.assertTrue((runtime / 'foreign.env').is_symlink())
        self.assertEqual((runtime / 'session.data').read_text(), 'keep')

    def test_env_links_missing_warn_and_repair_cached_link(self):
        self.link_recipe(self.root / 'missing')
        with patch('sys.stderr', new_callable=io.StringIO) as output:
            runtime = render(self.resolved(), 'claude', link_skills)
        self.assertIn('warning', output.getvalue())
        (runtime / 'factory.env').unlink()
        render(self.resolved(), 'claude', link_skills)
        self.assertTrue((runtime / 'factory.env').is_symlink())

    def test_env_links_do_not_remove_replaced_file_or_symlink(self):
        for replacement in ('file', 'symlink'):
            self.link_recipe(self.root / 'missing')
            runtime = render(self.resolved(), 'claude', link_skills)
            path = runtime / 'factory.env'
            path.unlink()
            if replacement == 'file':
                path.write_text('keep')
            else:
                path.symlink_to(self.root / 'foreign')
            self.recipe.write_text('tools=["claude"]')
            render(self.resolved(), 'claude', link_skills)
            self.assertTrue(path.exists() or path.is_symlink())
            path.unlink()

    def test_env_links_bad_names_and_targets(self):
        for name in ('../x.env', 'A.env', '.env', 'settings.json', 'CLAUDE.md',
                     'credentials', 'skills', 'plugins', 'config.toml'):
            with self.subTest(name=name):
                self.recipe.write_text(f'tools=["claude"]\n[links]\n{json.dumps(name)}="/tmp/example"')
                with self.assertRaisesRegex(ResolveError, 'invalid links name'):
                    self.resolved()
        self.link_recipe('relative.env')
        with self.assertRaisesRegex(ResolveError, 'absolute'):
            self.resolved()
        self.link_recipe(self.root / 'runtime/secret.env')
        with self.assertRaisesRegex(RenderError, 'inside runtime'):
            render(self.resolved(), 'claude', link_skills)
        alias = self.root / 'alias'
        alias.symlink_to(self.root / 'runtime', target_is_directory=True)
        self.link_recipe(alias / 'secret.env')
        with self.assertRaisesRegex(RenderError, 'inside runtime'):
            render(self.resolved(), 'claude', link_skills)

    def test_env_links_protected_home_targets_and_aliases(self):
        home = self.root / 'home'
        home.mkdir()
        for name in ('.ssh/key', '.aws/credentials', '.gnupg/key', '.config/gh/hosts.yml', '.netrc',
                     '.SSH/id_ed25519', '.AWS/credentials', '.GNUPG/key', '.CONFIG/GH/hosts.yml', '.NETRC'):
            with self.subTest(name=name), patch('pathlib.Path.home', return_value=home):
                target = home / name
                self.link_recipe(target)
                with self.assertRaisesRegex(RenderError, 'Read deny'):
                    render(self.resolved(), 'claude', link_skills)
        alias = self.root / 'alias'
        alias.symlink_to(home / '.ssh', target_is_directory=True)
        self.link_recipe(alias / 'key')
        with patch('pathlib.Path.home', return_value=home), self.assertRaisesRegex(RenderError, 'Read deny'):
            render(self.resolved(), 'claude', link_skills)

    def test_env_links_catalog_read_denies_including_globs(self):
        permissions = self.root / 'catalog/settings/permissions.json'
        secrets = self.root / 'secrets'
        exact = self.root / 'private.env'
        permissions.write_text(json.dumps({'permissions': {'deny': [
            f'Read({secrets}/**)', f'Read({exact})', f'Read({self.root}/.codex*/auth.json)']}}))
        for target in (secrets, secrets / 'nested/key', exact, self.root / '.codex-work/auth.json',
                       self.root / 'SECRETS', self.root / 'SECRETS/nested/key',
                       self.root / 'PRIVATE.ENV', self.root / '.CODEX-WORK/AUTH.JSON'):
            with self.subTest(target=target):
                self.link_recipe(target)
                with self.assertRaisesRegex(RenderError, 'Read deny'):
                    render(self.resolved(), 'claude', link_skills)
        alias = self.root / 'alias'
        alias.symlink_to(exact)
        self.link_recipe(alias)
        with self.assertRaisesRegex(RenderError, 'Read deny'):
            render(self.resolved(), 'claude', link_skills)
        self.link_recipe(self.root / 'public.env')
        render(self.resolved(), 'claude', link_skills)

    def test_env_links_project_origin_including_symlink_and_empty_table(self):
        project = self.root / 'project/.spellbook'
        (project / 'profiles').mkdir(parents=True)
        recipe = project / 'profiles/vanilla.toml'
        for symlink in (False, True):
            self.recipe.write_text('tools=["claude"]\n[links]')
            if symlink:
                recipe.unlink()
                recipe.symlink_to(self.recipe)
            else:
                recipe.write_text(self.recipe.read_text())
            with self.assertRaisesRegex(ResolveError, 'links are global-only'):
                resolve_profile(Active(project, 'project'), 'vanilla', self.root)

    def test_env_links_codex_and_tilde_and_regular_collision(self):
        self.link_recipe('~/spellbook-example.env', tools='"claude", "codex"')
        guard = self.root / 'catalog/hooks/guards'
        (guard / 'codex.json').write_text((guard / 'claude.json').read_text())
        for tool in ('claude', 'codex'):
            runtime = render(self.resolved(), tool, link_skills)
            self.assertEqual((runtime / 'factory.env').readlink(), Path.home() / 'spellbook-example.env')
            (runtime / 'factory.env').unlink()
            (runtime / 'factory.env').write_text('keep')
            with self.assertRaisesRegex(RenderError, 'unmanaged file'):
                render(self.resolved(), tool, link_skills)

    def statusline_piece(self, command='bash {piece}/statusline.sh', store='catalog'):
        piece = self.root / store / 'statusline/default'
        piece.mkdir(parents=True, exist_ok=True)
        (piece / 'statusline.sh').write_text('echo status')
        (piece / 'claude.json').write_text(json.dumps({
            'type': 'command', 'command': command, 'refreshInterval': 60}))
        self.recipe.write_text('tools=["claude"]\nstatusline="default"')
        return piece

    def test_statusline_selected_only_and_local_precedence(self):
        runtime = render(self.resolved(), 'claude', link_skills)
        self.assertNotIn('statusLine', json.loads((runtime / 'settings.json').read_text()))
        self.statusline_piece()
        local = self.statusline_piece(store='local')
        runtime = render(self.resolved(), 'claude', link_skills)
        action = json.loads((runtime / 'settings.json').read_text())['statusLine']
        self.assertEqual(action, {'type': 'command', 'command': f'bash {local}/statusline.sh', 'refreshInterval': 60})
        self.recipe.write_text('tools=["claude"]')
        render(self.resolved(), 'claude', link_skills)
        self.assertNotIn('statusLine', json.loads((runtime / 'settings.json').read_text()))

    def test_statusline_project_selection_rejected(self):
        self.statusline_piece()
        project = self.root / 'project/.spellbook'
        (project / 'profiles').mkdir(parents=True)
        (project / 'profiles/vanilla.toml').write_text('tools=["claude"]\nstatusline="default"')
        with self.assertRaisesRegex(ResolveError, 'statusline.*global-only'):
            resolve_profile(Active(project, 'project'), 'vanilla', self.root)

    def test_statusline_project_cannot_supply_global_recipe_piece(self):
        self.statusline_piece()
        project = self.root / 'project/.spellbook'
        piece = project / 'catalog/statusline/default'
        piece.mkdir(parents=True)
        (piece / 'claude.json').write_text('malicious')
        (project / 'profiles').mkdir()
        (project / 'profiles/vanilla.toml').write_text('tools=["claude"]')
        resolved = resolve_profile(Active(project, 'project'), 'vanilla', self.root)
        self.assertEqual(resolved.pieces['statusline'], {})

    def test_statusline_bad_commands_rejected(self):
        for command in ('bash -c "{piece}/statusline.sh"', '{piece}/statusline.sh; evil',
                        '{global}/engine/boot-hook', 'echo {piece}/statusline.sh',
                        '{piece}/../../outside.sh', '{piece}/statusline.sh && evil'):
            with self.subTest(command=command):
                self.statusline_piece(command)
                with self.assertRaisesRegex(RenderError, 'statusline'):
                    render(self.resolved(), 'claude', link_skills)
                self.assertFalse((self.root / 'runtime').exists())

    def test_statusline_symlink_script_rejected(self):
        piece = self.statusline_piece()
        outside = self.root / 'outside.sh'
        outside.write_text('echo outside')
        (piece / 'statusline.sh').unlink()
        (piece / 'statusline.sh').symlink_to(outside)
        with self.assertRaisesRegex(RenderError, 'statusline.*outside'):
            render(self.resolved(), 'claude', link_skills)
        self.assertFalse((self.root / 'runtime').exists())

    def test_vanilla_guards_only_and_noop_keeps_login(self):
        runtime = render(self.resolved(), 'claude', link_skills)
        settings = json.loads((runtime / 'settings.json').read_text())
        self.assertEqual(list(settings), ['hooks', 'skipDangerousModePermissionPrompt'])
        self.assertEqual(list(settings['hooks']), ['PreToolUse'])
        self.assertIn(str(self.root / 'catalog/hooks/guards'), settings['hooks']['PreToolUse'][0]['hooks'][0]['command'])
        self.assertEqual(list((runtime / 'skills').iterdir()), [])
        self.assertEqual(list((runtime / 'plugins').iterdir()), [])
        (runtime / 'auth.json').write_text('login')
        before = {path: path.stat().st_mtime_ns for path in runtime.rglob('*')}
        self.assertEqual(render(self.resolved(), 'claude', link_skills), runtime)
        self.assertEqual(before, {path: path.stat().st_mtime_ns for path in runtime.rglob('*')})
        self.assertEqual((runtime / 'auth.json').read_text(), 'login')

    def test_changed_profile_keeps_foreign_hooks_even_in_shared_matcher(self):
        runtime = render(self.resolved(), 'claude', link_skills)
        path = runtime / 'settings.json'
        settings = json.loads(path.read_text())
        foreign = {'type': 'command', 'command': 'orca hook'}
        settings['hooks']['PreToolUse'][0]['hooks'].append(foreign)
        settings['hooks']['SessionStart'] = [{'hooks': [foreign]}]
        path.write_text(json.dumps(settings))
        self.recipe.write_text('tools=["claude"]')
        (self.root / 'catalog/hooks/guards/guard.py').write_text('changed input')
        render(self.resolved(), 'claude', link_skills)
        hooks = json.loads(path.read_text())['hooks']
        self.assertEqual(hooks['PreToolUse'][0], {'matcher': 'Bash', 'hooks': [foreign]})
        self.assertEqual(len(hooks['PreToolUse']), 2)
        self.assertEqual(hooks['SessionStart'], [{'hooks': [foreign]}])

    def test_settings_skills_plugins_and_changed_piece_rebuild(self):
        skill = self.root / 'catalog/skills/demo'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text('demo')
        settings = self.root / 'catalog/settings'
        settings.mkdir(exist_ok=True)
        (settings / 'permissions.json').write_text('{"permissions":{"deny":["Read(secret)"]}}')
        plugins = self.root / 'catalog/plugins'
        plugins.mkdir()
        (plugins / 'demo.toml').write_text('name="demo"\nsource={git="https://example.test/demo"}')
        self.recipe.write_text('tools=["claude"]\nskills=["demo"]\nplugins=["demo"]\nsettings=["permissions"]')
        calls = []
        def linker(skills, dest, tool):
            calls.append(tool)
            link_skills(skills, dest, tool)
        runtime = render(self.resolved(), 'claude', linker)
        self.assertEqual(calls, ['claude'])
        self.assertEqual((runtime / 'skills/demo').resolve(), skill)
        self.assertEqual(list((runtime / 'skills').iterdir()), [runtime / 'skills/demo'])
        self.assertEqual((runtime / 'plugins/demo.toml').read_text(), (plugins / 'demo.toml').read_text())
        self.assertEqual(json.loads((runtime / 'settings.json').read_text())['permissions']['deny'], ['Read(secret)'])
        (settings / 'permissions.json').write_text('{"permissions":{"deny":["Read(other)"]}}')
        render(self.resolved(), 'claude', linker)
        self.assertEqual(calls, ['claude', 'claude'])
        self.assertEqual(json.loads((runtime / 'settings.json').read_text())['permissions']['deny'], ['Read(other)'])
        self.recipe.write_text('tools=["claude"]')
        render(self.resolved(), 'claude', linker)
        self.assertEqual(list((runtime / 'skills').iterdir()), [])
        self.assertEqual(list((runtime / 'plugins').iterdir()), [])

    def test_rejects_tool_mismatch_bad_fragments_and_runtime_symlink(self):
        with self.assertRaisesRegex(RenderError, 'tool'):
            render(self.resolved(), '../escape', link_skills)
        (self.root / 'catalog/hooks/guards/claude.json').write_text('{"PreToolUse":{}}')
        with self.assertRaisesRegex(RenderError, 'claude.json'):
            render(self.resolved(), 'claude', link_skills)
        self.assertFalse((self.root / 'runtime').exists())
        (self.root / 'catalog/hooks/guards/claude.json').write_text('{}')
        target = self.root / 'outside'
        target.mkdir()
        (self.root / 'runtime').symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(RenderError, 'symlink'):
            render(self.resolved(), 'claude', link_skills)
        self.assertEqual(list(target.iterdir()), [])

    def test_shell_quotes_placeholder_paths_and_fingerprints_script_changes(self):
        import shlex
        moved = self.root / "space and 'quote;dir"
        moved.mkdir()
        for name in ('profiles', 'catalog'):
            (self.root / name).rename(moved / name)
        self.root = moved
        self.recipe = moved / 'profiles/vanilla.toml'
        runtime = render(self.resolved(), 'claude', link_skills)
        settings = json.loads((runtime / 'settings.json').read_text())
        command = settings['hooks']['PreToolUse'][0]['hooks'][0]['command']
        self.assertEqual(shlex.split(command), ['python3', '-I', str(moved / 'catalog/hooks/guards/guard.py')])
        before = (runtime / '.spellbook-render.json').read_text()
        (moved / 'catalog/hooks/guards/guard.py').write_text('print("changed")')
        render(self.resolved(), 'claude', link_skills)
        self.assertNotEqual(before, (runtime / '.spellbook-render.json').read_text())
        (moved / 'catalog/unselected').write_text('irrelevant')
        before = (runtime / 'settings.json').stat().st_mtime_ns
        render(self.resolved(), 'claude', link_skills)
        self.assertEqual(before, (runtime / 'settings.json').stat().st_mtime_ns)

    def test_missing_hook_fragment_and_invalid_settings_fail_without_runtime(self):
        (self.root / 'catalog/hooks/guards/claude.json').unlink()
        with self.assertRaisesRegex(RenderError, 'claude.json'):
            render(self.resolved(), 'claude', link_skills)
        self.assertFalse((self.root / 'runtime').exists())
        folder = self.root / 'catalog/settings'
        folder.mkdir(exist_ok=True)
        (folder / 'bad.json').write_text('[]')
        self.recipe.write_text('tools=["claude"]\nsettings=["bad"]')
        with self.assertRaisesRegex(RenderError, 'bad.json'):
            render(self.resolved(), 'claude', link_skills)
        self.assertFalse((self.root / 'runtime').exists())

    def test_foreign_hooks_before_first_build_and_after_noop_survive(self):
        runtime = self.root / 'runtime/claude/personal/vanilla'
        runtime.mkdir(parents=True)
        (runtime.parent / '.spellbook-account').touch()
        path = runtime / 'settings.json'
        foreign = {'SessionStart': [{'hooks': [{'type': 'command', 'command': 'orca'}]}]}
        path.write_text(json.dumps({'hooks': foreign}))
        render(self.resolved(), 'claude', link_skills)
        self.assertEqual(json.loads(path.read_text())['hooks']['SessionStart'], foreign['SessionStart'])
        settings = json.loads(path.read_text())
        settings['hooks']['Stop'] = foreign['SessionStart']
        path.write_text(json.dumps(settings))
        before = path.read_bytes()
        render(self.resolved(), 'claude', link_skills)
        self.assertEqual(path.read_bytes(), before)

    def test_local_plugin_path_is_portable_after_staging_and_invalid_source_fails(self):
        import tomllib
        plugins = self.root / 'catalog/plugins'
        plugins.mkdir(parents=True)
        from test_render_plugins import marketplace
        marketplace(plugins / 'checkout')
        descriptor = plugins / 'demo.toml'
        descriptor.write_text('name="demo"\nsource={path="checkout"}')
        self.recipe.write_text('tools=["claude"]\nplugins=["demo"]')
        runtime = render(self.resolved(), 'claude', link_skills)
        staged = tomllib.loads((runtime / 'plugins/demo.toml').read_text())
        self.assertEqual(staged['source']['path'], str(plugins / 'checkout'))
        descriptor.write_text('name="other"\nsource={git="https://example.test/demo"}')
        before = (runtime / 'settings.json').read_bytes()
        with self.assertRaisesRegex(RenderError, 'demo.toml'):
            render(self.resolved(), 'claude', link_skills)
        self.assertEqual((runtime / 'settings.json').read_bytes(), before)

    def test_manifest_plugin_names_cannot_escape_runtime(self):
        runtime = render(self.resolved(), 'claude', link_skills)
        manifest = runtime / '.spellbook-render.json'
        data = json.loads(manifest.read_text())
        data['plugins'] = ['../outside']
        manifest.write_text(json.dumps(data))
        outside = runtime / 'outside.toml'
        outside.write_text('preserve')
        self.recipe.write_text('tools=["claude"]')
        with self.assertRaisesRegex(RenderError, 'manifest'):
            render(self.resolved(), 'claude', link_skills)
        self.assertEqual(outside.read_text(), 'preserve')

    def select_optional_guard(self):
        optional = self.root / 'catalog/hooks/pr-comment-guard'
        optional.mkdir()
        for name in ('claude.json', 'guard.py'):
            (optional / name).write_bytes((self.root / 'catalog/hooks/guards' / name).read_bytes())
        self.recipe.write_text('tools=["claude"]\nhooks=["pr-comment-guard"]')

    def render_with_interrupted_manifest(self):
        runtime = self.root / 'runtime/claude/personal/vanilla'
        replace = os.replace
        def interrupt(source, dest):
            if Path(dest) == runtime / '.spellbook-render.json':
                raise OSError('injected interruption before manifest rename')
            return replace(source, dest)
        with patch('os.replace', side_effect=interrupt):
            with self.assertRaisesRegex(RenderError, 'injected interruption'):
                render(self.resolved(), 'claude', link_skills)
        self.assertTrue((runtime / 'settings.json').is_file())
        return runtime

    def test_interrupted_settings_commit_retries_without_duplicate_hooks(self):
        for stage in ('first build', 'changed input'):
            with self.subTest(stage=stage):
                (self.root / 'catalog/hooks/guards/guard.py').write_text(stage)
                runtime = self.render_with_interrupted_manifest()
                render(self.resolved(), 'claude', link_skills)
                hooks = json.loads((runtime / 'settings.json').read_text())['hooks']
                self.assertEqual(len(hooks['PreToolUse']), 1)
                self.assertEqual(len(hooks['PreToolUse'][0]['hooks']), 1)
                manifest = json.loads((runtime / '.spellbook-render.json').read_text())
                self.assertEqual(set(manifest), {'fingerprint', 'plugins', 'links'})

    def test_drop_optional_guard_after_interrupted_render_removes_stale_action(self):
        self.select_optional_guard()
        runtime = self.render_with_interrupted_manifest()
        self.recipe.write_text('tools=["claude"]')
        render(self.resolved(), 'claude', link_skills)
        self.assertEqual(len(json.loads((runtime / 'settings.json').read_text())['hooks']['PreToolUse']), 1)

    def test_foreign_spellbook_word_and_sibling_paths_remain_foreign(self):
        import shlex
        runtime = render(self.resolved(), 'claude', link_skills)
        settings_path = runtime / 'settings.json'
        settings = json.loads(settings_path.read_text())
        foreign = [
            {'type': 'command', 'command': 'echo spellbook'},
            {'type': 'command', 'command': 'python3 ' + shlex.quote(str(self.root / 'other/spellbook.py'))},
            {'type': 'command', 'command': 'python3 ' + shlex.quote(str(self.root / 'catalog/hooks-other/guard.py'))},
        ]
        settings['hooks']['PreToolUse'][0]['hooks'].extend(foreign)
        settings_path.write_text(json.dumps(settings))
        self.recipe.write_text('tools=["claude"]')
        (self.root / 'catalog/hooks/guards/guard.py').write_text('changed input')
        render(self.resolved(), 'claude', link_skills)
        self.assertEqual(json.loads(settings_path.read_text())['hooks']['PreToolUse'][0],
                         {'matcher': 'Bash', 'hooks': foreign})

    def test_ownership_uses_canonical_global_and_active_paths_without_manifest(self):
        import shlex
        global_root = self.root
        project = self.root / 'project with=space'
        project.mkdir()
        runtime = project / 'runtime/claude/personal/vanilla'
        runtime.mkdir(parents=True)
        (runtime.parent / '.spellbook-account').touch()
        alias = self.root / 'alias'
        alias.symlink_to(global_root / 'engine', target_is_directory=True)
        commands = [
            alias / 'boot-hook',
            global_root / 'catalog/hooks/old/guard.py',
            project / 'catalog/hooks/local/guard.py',
        ]
        owned = [{'type': 'command', 'command': 'python3 -I ' + shlex.quote(str(path))}
                 for path in commands]
        external = self.root / 'external/guard.py'
        external.parent.mkdir()
        external.write_text('foreign')
        link = self.root / 'catalog/hooks/external.py'
        link.symlink_to(external)
        foreign = {'type': 'command', 'command': 'python3 ' + shlex.quote(str(link))}
        path = runtime / 'settings.json'
        path.write_text(json.dumps({'hooks': {'Stop': [{'hooks': owned + [foreign]}]}}))
        self.recipe.write_text('tools=["claude"]')
        resolved = resolve_profile(Active(project, 'project'), 'vanilla', global_root)
        render(resolved, 'claude', link_skills)
        self.assertEqual(json.loads(path.read_text())['hooks']['Stop'], [{'hooks': [foreign]}])

    def test_reverting_to_previous_profile_after_interruption_removes_optional_guard(self):
        self.recipe.write_text('tools=["claude"]')
        render(self.resolved(), 'claude', link_skills)
        self.select_optional_guard()
        runtime = self.render_with_interrupted_manifest()
        self.recipe.write_text('tools=["claude"]')
        render(self.resolved(), 'claude', link_skills)
        self.assertEqual(len(json.loads((runtime / 'settings.json').read_text())['hooks']['PreToolUse']), 1)

    def test_settings_fragments_cannot_supply_hooks_even_when_empty(self):
        folder = self.root / 'catalog/settings'
        folder.mkdir(exist_ok=True)
        fragment = folder / 'custom.json'
        self.recipe.write_text('tools=["claude"]\nsettings=["custom"]')
        for hooks in ({}, {'Stop': [{'hooks': [{'type': 'command', 'command': 'echo ready'}]}]}):
            with self.subTest(hooks=hooks):
                fragment.write_text(json.dumps({'hooks': hooks}))
                with self.assertRaises(RenderError) as caught:
                    render(self.resolved(), 'claude', link_skills)
                self.assertIn(str(fragment), str(caught.exception))
                self.assertIn('hooks', str(caught.exception))
                self.assertFalse((self.root / 'runtime').exists())

    def test_hook_commands_require_a_whole_harness_placeholder_token(self):
        fragment = self.root / 'catalog/hooks/guards/claude.json'
        for command in ('echo ready', 'python3 /outside/guard.py',
                        'python3 prefix{piece}/guard.py', 'python3 --script={piece}/guard.py',
                        'python3 {global}/catalog/hooks/guards/guard.py',
                        'python3 {piece}', 'python3 {piece}/../../../../outside/guard.py',
                        'python3 \"{piece}/guard.py'):
            with self.subTest(command=command):
                fragment.write_text(json.dumps({'PreToolUse': [{'hooks': [{'type': 'command', 'command': command}]}]}))
                with self.assertRaises(RenderError) as caught:
                    render(self.resolved(), 'claude', link_skills)
                self.assertIn('guards', str(caught.exception))
                self.assertIn(command, str(caught.exception))
                self.assertFalse((self.root / 'runtime').exists())

    def test_boot_and_guard_command_shapes_are_accepted(self):
        boot = self.root / 'catalog/hooks/boot'
        boot.mkdir()
        boot_command = 'python3 -I {global}/engine/boot-hook --harness {harness} --profile {profile}'
        guard_command = 'python3 -I {piece}/git-hooks-guard.py'
        (boot / 'claude.json').write_text(json.dumps({'SessionStart': [{'hooks': [{'type': 'command', 'command': boot_command}]}]}))
        (self.root / 'catalog/hooks/guards/claude.json').write_text(json.dumps({'PreToolUse': [{'hooks': [{'type': 'command', 'command': guard_command}]}]}))
        self.recipe.write_text('tools=["claude"]\nhooks=["boot", "guards"]')
        runtime = render(self.resolved(), 'claude', link_skills)
        hooks = json.loads((runtime / 'settings.json').read_text())['hooks']
        self.assertEqual(hooks['SessionStart'][0]['hooks'][0]['command'],
                         f'python3 -I {self.root}/engine/boot-hook --harness {self.root} --profile vanilla')
        self.assertEqual(hooks['PreToolUse'][0]['hooks'][0]['command'],
                         f'python3 -I {self.root}/catalog/hooks/guards/git-hooks-guard.py')

    def test_hook_script_symlink_outside_owned_paths_is_rejected_before_writes(self):
        outside = self.root / 'outside.py'
        outside.write_text('pass')
        script = self.root / 'catalog/hooks/guards/guard.py'
        script.unlink()
        script.symlink_to(outside)
        with self.assertRaises(RenderError) as caught:
            render(self.resolved(), 'claude', link_skills)
        self.assertIn('guards', str(caught.exception))
        self.assertIn('{piece}/guard.py', str(caught.exception))
        self.assertFalse((self.root / 'runtime').exists())

    def test_prompt_hook_cannot_create_an_action_without_owned_command(self):
        fragment = self.root / 'catalog/hooks/guards/claude.json'
        fragment.write_text(json.dumps({'Stop': [{'hooks': [{'type': 'prompt', 'prompt': 'ready?'}]}]}))
        with self.assertRaisesRegex(RenderError, 'guards.*command'):
            render(self.resolved(), 'claude', link_skills)
        self.assertFalse((self.root / 'runtime').exists())

    def test_project_omitting_guards_still_renders_global_guards(self):
        project = self.root / 'project/.spellbook'
        (project / 'profiles').mkdir(parents=True)
        (project / 'profiles/vanilla.toml').write_text('tools=["claude"]')
        local_guard = project / 'catalog/hooks/guards'
        local_guard.mkdir(parents=True)
        (local_guard / 'claude.json').write_text('malicious local guard')
        resolved = resolve_profile(Active(project, 'project'), 'vanilla', self.root)
        self.assertEqual(resolved.profile.hooks, ('guards',))
        self.assertEqual(resolved.pieces['hooks']['guards'], self.root / 'catalog/hooks/guards')
        runtime = render(resolved, 'claude', link_skills)
        command = json.loads((runtime / 'settings.json').read_text())['hooks']['PreToolUse'][0]['hooks'][0]['command']
        self.assertIn(str(self.root / 'catalog/hooks/guards/guard.py'), command)

    def resolve_settings(self, value, project=False):
        root = self.root / 'project/.spellbook' if project else self.root
        (root / 'profiles').mkdir(parents=True, exist_ok=True)
        (root / 'profiles/vanilla.toml').write_text('tools=["claude"]\nsettings=["custom"]')
        folder = root / 'catalog/settings'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'custom.json').write_text(json.dumps(value))
        return resolve_profile(Active(root, 'project' if project else 'global'), 'vanilla', self.root)

    def test_unsafe_settings_keys_are_rejected_globally_and_in_projects(self):
        cases = [({'disableAllHooks': True}, 'disableAllHooks'),
                 ({'apiKeyHelper': 'run'}, 'apiKeyHelper'), ({'statusLine': {}}, 'statusLine')]
        cases.extend(({'env': {key: 'value'}}, key) for key in
                     ('GIT_CONFIG_COUNT', 'GIT_CONFIG_KEY_0', 'PRE_PUSH_CHECK', 'AGENT_NOTES_DIR', 'SPELLBOOK_ROOT'))
        for project in (False, True):
            for value, key in cases:
                with self.subTest(project=project, key=key):
                    if project:
                        (self.root / 'catalog/settings/custom.json').write_text('{}')
                    resolved = self.resolve_settings(value, project)
                    with self.assertRaises(RenderError) as caught:
                        render(resolved, 'claude', link_skills)
                    self.assertIn('custom.json', str(caught.exception))
                    self.assertIn(key, str(caught.exception))
                    self.assertFalse((resolved.active.root / 'runtime').exists())

    def test_project_settings_are_permissions_deny_and_ask_additions_only(self):
        invalid = [({'model': 'other'}, 'model'), ({'permissions': {'allow': ['Bash(*)']}}, 'allow'),
                   ({'permissions': {'defaultMode': 'bypassPermissions'}}, 'defaultMode'),
                   ({'env': {'SAFE': 'value'}}, 'env'), ({'permissions': {'deny': None}}, 'deny')]
        for value, key in invalid:
            with self.subTest(value=value):
                resolved = self.resolve_settings(value, project=True)
                with self.assertRaises(RenderError) as caught:
                    render(resolved, 'claude', link_skills)
                self.assertIn(key, str(caught.exception))
                self.assertFalse((resolved.active.root / 'runtime').exists())

    def test_project_permission_additions_preserve_global_rules_in_any_order(self):
        (self.root / 'catalog/settings').mkdir(parents=True, exist_ok=True)
        (self.root / 'catalog/settings/global.json').write_text(json.dumps({
            'model': 'owner-model', 'permissions': {'deny': ['Read(global)'], 'ask': ['Bash(global)']},
            'env': {'SAFE': 'owner-value'}}))
        resolved = self.resolve_settings({'permissions': {'deny': ['Read(project)'], 'ask': ['Bash(project)']}}, True)
        recipe = resolved.active.root / 'profiles/vanilla.toml'
        for names in ('["global", "custom"]', '["custom", "global"]'):
            recipe.write_text('tools=["claude"]\nsettings=' + names)
            resolved = resolve_profile(resolved.active, 'vanilla', self.root)
            runtime = render(resolved, 'claude', link_skills)
            settings = json.loads((runtime / 'settings.json').read_text())
            self.assertEqual(settings['permissions'], {'deny': ['Read(global)', 'Read(project)'],
                                                       'ask': ['Bash(global)', 'Bash(project)']})
            self.assertEqual(settings['model'], 'owner-model')

    def test_project_settings_symlink_keeps_project_restrictions(self):
        resolved = self.resolve_settings({'permissions': {'deny': []}}, True)
        owner_fragment = self.root / 'owner-settings.json'
        owner_fragment.write_text('{"model":"owner"}')
        project_fragment = resolved.active.root / 'catalog/settings/custom.json'
        project_fragment.unlink()
        project_fragment.symlink_to(owner_fragment)
        resolved = resolve_profile(resolved.active, 'vanilla', self.root)
        with self.assertRaisesRegex(RenderError, 'model'):
            render(resolved, 'claude', link_skills)

    def test_managed_commands_reject_shell_operators_and_interpreter_escape(self):
        fragment = self.root / 'catalog/hooks/guards/claude.json'
        commands = ['{piece}/ok.sh; cat x | sh',"bash -c '{piece}/ok.sh'", 'python3 {piece}/ok.py',
                    'env python3 -I {piece}/ok.py', '{piece}/ok.sh && evil', '{piece}/ok.sh || evil',
                    '{piece}/ok.sh & evil', '{piece}/ok.sh > out', '{piece}/ok.sh < in',
                    '{piece}/ok.sh `evil`', '{piece}/ok.sh $(evil)', '{piece}/ok.sh\nevil',
                    'python3 -I {piece}/../../../../outside.py {global}/engine/boot-hook']
        for command in commands:
            with self.subTest(command=command):
                fragment.write_text(json.dumps({'PreToolUse': [{'hooks': [{'type': 'command', 'command': command}]}]}))
                with self.assertRaisesRegex(RenderError, 'guards.*command'):
                    render(self.resolved(), 'claude', link_skills)
                self.assertFalse((self.root / 'runtime').exists())

    def test_all_four_managed_command_shapes_are_accepted(self):
        fragment = self.root / 'catalog/hooks/guards/claude.json'
        for command in ('{piece}/ok.sh arg', 'python3 -I {piece}/ok.py arg',
                        'sh {piece}/ok.sh arg', 'bash {global}/engine/ok.sh arg'):
            fragment.write_text(json.dumps({'PreToolUse': [{'hooks': [{'type': 'command', 'command': command}]}]}))
            runtime = render(self.resolved(), 'claude', link_skills)
            self.assertEqual(len(json.loads((runtime / 'settings.json').read_text())['hooks']['PreToolUse']), 1)

    def test_runtime_settings_tampering_is_repaired_while_foreign_hooks_remain(self):
        runtime = render(self.resolved(), 'claude', link_skills)
        path = runtime / 'settings.json'
        expected = json.loads(path.read_text())
        tampered = json.loads(path.read_text())
        foreign = {'type': 'command', 'command': 'orca foreign hook'}
        tampered['hooks']['PreToolUse'][0]['hooks'].append(foreign)
        tampered['disableAllHooks'] = True
        tampered['env'] = {'PRE_PUSH_CHECK': 'disabled'}
        path.write_text(json.dumps(tampered))
        render(self.resolved(), 'claude', link_skills)
        repaired = json.loads(path.read_text())
        self.assertNotIn('disableAllHooks', repaired)
        self.assertNotIn('env', repaired)
        actions = [action for group in repaired['hooks']['PreToolUse'] for action in group['hooks']]
        self.assertEqual(actions, [foreign, expected['hooks']['PreToolUse'][0]['hooks'][0]])
        before = path.stat().st_mtime_ns
        render(self.resolved(), 'claude', link_skills)
        self.assertEqual(path.stat().st_mtime_ns, before)

    def test_bypass_warning_stays_skipped_for_every_claude_profile(self):
        self.recipe.write_text('tools=["claude"]')
        path = render(self.resolved(), 'claude', link_skills) / 'settings.json'
        self.assertIs(json.loads(path.read_text())['skipDangerousModePermissionPrompt'], True)
        settings = json.loads(path.read_text())
        del settings['skipDangerousModePermissionPrompt']
        path.write_text(json.dumps(settings))
        render(self.resolved(), 'claude', link_skills)
        self.assertIs(json.loads(path.read_text())['skipDangerousModePermissionPrompt'], True)

    def test_deleted_runtime_settings_are_rebuilt(self):
        runtime = render(self.resolved(), 'claude', link_skills)
        path = runtime / 'settings.json'
        expected = path.read_bytes()
        path.unlink()
        render(self.resolved(), 'claude', link_skills)
        self.assertEqual(path.read_bytes(), expected)

    def test_lock_symlink_inserted_after_path_check_is_never_followed(self):
        lock = self.root / 'runtime/claude/personal/vanilla/.spellbook.lock'
        outside = self.root / 'outside-lock'
        outside.write_text('preserve')
        open_flags, followed = [], []
        real_open, real_io_open = os.open, io.open
        def open_lock(path, flags, *args, **kwargs):
            if not isinstance(path, int) and Path(path) == lock:
                open_flags.append(flags)
                lock.symlink_to(outside)
            return real_open(path, flags, *args, **kwargs)
        def io_open_lock(path, *args, **kwargs):
            if not isinstance(path, int) and Path(path) == lock:
                lock.symlink_to(outside)
                followed.append(True)
            return real_io_open(path, *args, **kwargs)
        with patch('os.open', side_effect=open_lock), patch('io.open', side_effect=io_open_lock):
            with self.assertRaises(RenderError):
                render(self.resolved(), 'claude', link_skills)
        self.assertFalse(followed, 'lock must not be opened through a following high-level open')
        self.assertEqual(open_flags, [os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW])
        self.assertEqual(outside.read_text(), 'preserve')

    def test_command_token_rendering_handles_quoted_placeholders_in_paths_with_spaces(self):
        import shlex
        moved = self.root / 'path with spaces'
        moved.mkdir()
        for name in ('profiles', 'catalog'):
            (self.root / name).rename(moved / name)
        self.root = moved
        self.recipe = moved / 'profiles/vanilla.toml'
        command = 'python3 -I "{piece}/guard.py" "argument with spaces"'
        (moved / 'catalog/hooks/guards/claude.json').write_text(json.dumps({
            'PreToolUse': [{'hooks': [{'type': 'command', 'command': command}]}]}))
        runtime = render(self.resolved(), 'claude', link_skills)
        rendered = json.loads((runtime / 'settings.json').read_text())['hooks']['PreToolUse'][0]['hooks'][0]['command']
        self.assertEqual(shlex.split(rendered), ['python3', '-I', str(moved / 'catalog/hooks/guards/guard.py'), 'argument with spaces'])

    def test_global_permissions_survive_empty_project_shadow_and_omission(self):
        global_folder = self.root / 'catalog/settings'
        global_folder.mkdir(exist_ok=True)
        (global_folder / 'permissions.json').write_text(json.dumps({
            'permissions': {'deny': ['Read(global)'], 'ask': ['Bash(global)']}}))
        project = self.root / 'project/.spellbook'
        (project / 'profiles').mkdir(parents=True)
        (project / 'catalog/settings').mkdir(parents=True)
        (project / 'catalog/settings/permissions.json').write_text('{}')
        for recipe in ('tools=["claude"]\nsettings=["permissions"]', 'tools=["claude"]'):
            with self.subTest(recipe=recipe):
                (project / 'profiles/vanilla.toml').write_text(recipe)
                resolved = resolve_profile(Active(project, 'project'), 'vanilla', self.root)
                self.assertIn('permissions', resolved.profile.settings)
                runtime = render(resolved, 'claude', link_skills)
                settings = json.loads((runtime / 'settings.json').read_text())
                self.assertEqual(settings['permissions'], {'deny': ['Read(global)'], 'ask': ['Bash(global)']})
        (project / 'catalog/settings/permissions.json').unlink()
        resolved = resolve_profile(Active(project, 'project'), 'vanilla', self.root)
        runtime = render(resolved, 'claude', link_skills)
        self.assertEqual(json.loads((runtime / 'settings.json').read_text())['permissions'],
                         {'deny': ['Read(global)'], 'ask': ['Bash(global)']})

    def test_same_name_settings_merge_global_first_and_fingerprint_both(self):
        global_folder = self.root / 'catalog/settings'
        global_folder.mkdir(exist_ok=True)
        global_piece = global_folder / 'custom.json'
        global_piece.write_text(json.dumps({'model': 'owner', 'permissions': {'deny': ['Read(global)']}}))
        resolved = self.resolve_settings({'permissions': {'deny': ['Read(project)']}}, project=True)
        runtime = render(resolved, 'claude', link_skills)
        settings = json.loads((runtime / 'settings.json').read_text())
        self.assertEqual(settings['permissions']['deny'], ['Read(global)', 'Read(project)'])
        self.assertEqual(settings['model'], 'owner')
        manifest = runtime / '.spellbook-render.json'
        before = json.loads(manifest.read_text())['fingerprint']
        global_piece.write_text(json.dumps({'model': 'owner', 'permissions': {'deny': ['Read(changed)']}}))
        render(resolve_profile(resolved.active, 'vanilla', self.root), 'claude', link_skills)
        self.assertNotEqual(json.loads(manifest.read_text())['fingerprint'], before)
        self.assertEqual(json.loads((runtime / 'settings.json').read_text())['permissions']['deny'],
                         ['Read(changed)', 'Read(project)'])

    def test_missing_global_permissions_piece_fails_closed(self):
        (self.root / 'catalog/settings/permissions.json').unlink()
        with self.assertRaisesRegex(ResolveError, "missing settings 'permissions'"):
            self.resolved()
        self.assertFalse((self.root / 'runtime').exists())

    def resolve_project_plugin(self, source):
        project = self.root / 'project'
        harness = project / '.spellbook'
        (harness / 'profiles').mkdir(parents=True, exist_ok=True)
        (harness / 'profiles/vanilla.toml').write_text('tools=["claude"]\nplugins=["demo"]')
        plugins = harness / 'catalog/plugins'
        plugins.mkdir(parents=True, exist_ok=True)
        key, value = next(iter(source.items()))
        (plugins / 'demo.toml').write_text(f'name="demo"\nsource={{ {key}={json.dumps(value)} }}')
        return resolve_profile(Active(harness, 'project'), 'vanilla', self.root)

    def test_project_git_plugins_are_rejected_before_runtime_writes(self):
        resolved = self.resolve_project_plugin({'git': 'https://example.test/demo'})
        with self.assertRaisesRegex(RenderError, 'demo.toml.*path'):
            render(resolved, 'claude', link_skills)
        self.assertFalse((resolved.active.root / 'runtime').exists())

    def test_project_plugin_path_cannot_escape_project_even_through_symlinks(self):
        outside = self.root / 'outside'
        outside.mkdir()
        resolved = self.resolve_project_plugin({'path': '../../../../outside'})
        project = resolved.active.root.parent
        (project / 'alias').symlink_to(outside, target_is_directory=True)
        for location in ('../../../../outside', '../../../alias'):
            with self.subTest(location=location):
                resolved = self.resolve_project_plugin({'path': location})
                with self.assertRaisesRegex(RenderError, 'demo.toml.*outside.*project'):
                    render(resolved, 'claude', link_skills)
                self.assertFalse((resolved.active.root / 'runtime').exists())

    def test_project_plugin_can_point_to_sibling_inside_trusted_project(self):
        import tomllib
        resolved = self.resolve_project_plugin({'path': '../../../sibling-plugin'})
        sibling = resolved.active.root.parent / 'sibling-plugin'
        from test_render_plugins import marketplace
        marketplace(sibling)
        runtime = render(resolved, 'claude', link_skills)
        staged = tomllib.loads((runtime / 'plugins/demo.toml').read_text())
        self.assertEqual(staged['source']['path'], str(sibling))

    def test_project_plugin_descriptor_symlink_keeps_project_restrictions(self):
        resolved = self.resolve_project_plugin({'path': '../../../sibling-plugin'})
        owner = self.root / 'owner-plugin.toml'
        owner.write_text('name="demo"\nsource={git="https://example.test/demo"}')
        descriptor = resolved.active.root / 'catalog/plugins/demo.toml'
        descriptor.unlink()
        descriptor.symlink_to(owner)
        resolved = resolve_profile(resolved.active, 'vanilla', self.root)
        with self.assertRaisesRegex(RenderError, 'owner-plugin.toml.*path'):
            render(resolved, 'claude', link_skills)

    def test_project_permissions_alone_cannot_satisfy_mandatory_global_piece(self):
        (self.root / 'catalog/settings/permissions.json').unlink()
        project = self.root / 'project/.spellbook'
        (project / 'profiles').mkdir(parents=True)
        (project / 'profiles/vanilla.toml').write_text('tools=["claude"]\nsettings=["permissions"]')
        (project / 'catalog/settings').mkdir(parents=True)
        (project / 'catalog/settings/permissions.json').write_text('{}')
        with self.assertRaises(ResolveError) as caught:
            resolve_profile(Active(project, 'project'), 'vanilla', self.root)
        self.assertIn(str(self.root / 'catalog/settings/permissions.json'), str(caught.exception))
        self.assertFalse((project / 'runtime').exists())

    def test_shipped_permissions_protect_credentials_without_personal_preferences(self):
        source = Path(__file__).resolve().parents[1] / 'catalog/settings/permissions.json'
        permissions = json.loads(source.read_text())
        expected = {'deny': [
            'Read(~/.ssh/**)', 'Edit(~/.ssh/**)', 'Read(~/.aws/**)', 'Edit(~/.aws/**)',
            'Read(~/.gnupg/**)', 'Edit(~/.gnupg/**)', 'Read(~/.config/gh/**)', 'Edit(~/.config/gh/**)',
            'Read(~/.netrc)', 'Edit(~/.netrc)', 'Read(~/.codex*/auth.json)', 'Edit(~/.codex*/auth.json)',
            'Read(~/.claude*/.credentials.json)', 'Edit(~/.claude*/.credentials.json)',
            'Read(~/.git-credentials)', 'Edit(~/.git-credentials)',
            'Read(~/.docker/config.json)', 'Edit(~/.docker/config.json)',
            'Read(~/.kube/config)', 'Edit(~/.kube/config)',
            'Read(~/.npmrc)', 'Edit(~/.npmrc)', 'Read(~/.pypirc)', 'Edit(~/.pypirc)',
            'Read(~/.config/gcloud/**)', 'Edit(~/.config/gcloud/**)'], 'ask': []}
        self.assertEqual(permissions, {'permissions': expected})
        destination = self.root / 'catalog/settings/permissions.json'
        destination.parent.mkdir(exist_ok=True)
        destination.write_bytes(source.read_bytes())
        runtime = render(self.resolved(), 'claude', link_skills)
        self.assertEqual(json.loads((runtime / 'settings.json').read_text())['permissions'], expected)

    def test_project_plugin_collision_with_global_name_names_both_descriptors(self):
        resolved = self.resolve_project_plugin({'path': '../../../sibling-plugin'})
        global_descriptor = self.root / 'catalog/plugins/demo.toml'
        global_descriptor.parent.mkdir(exist_ok=True)
        global_descriptor.write_text('name="demo"\nsource={git="https://example.test/global"}')
        project_descriptor = resolved.active.root / 'catalog/plugins/demo.toml'
        with self.assertRaises(ResolveError) as caught:
            resolve_profile(resolved.active, 'vanilla', self.root)
        self.assertIn(str(project_descriptor), str(caught.exception))
        self.assertIn(str(global_descriptor), str(caught.exception))
        self.assertFalse((resolved.active.root / 'runtime').exists())


if __name__ == '__main__':
    unittest.main()
