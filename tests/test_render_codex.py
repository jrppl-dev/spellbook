import json
import hashlib
import io
import subprocess
from contextlib import redirect_stderr
import tomllib
import unittest
from unittest.mock import patch
from spellbook_lib.launcher import launch
from pathlib import Path

import test_render
from test_render import link_skills
from spellbook_lib.render import RenderError, render


class CodexRender(unittest.TestCase):
    setUp = test_render.Render.setUp
    resolved = test_render.Render.resolved

    def prepare(self):
        self.recipe.write_text('tools=["codex"]\nhooks=["guards"]')
        piece = self.root / 'catalog/hooks/guards'
        (piece / 'codex.json').write_text((piece / 'claude.json').read_text())

    def test_codex_home_preserves_login_and_foreign_hooks_and_is_idempotent(self):
        self.prepare()
        runtime = render(self.resolved(), 'codex', link_skills)
        config = tomllib.loads((runtime / 'config.toml').read_text())
        self.assertEqual(config['cli_auth_credentials_store'], 'file')
        self.assertNotIn('project_doc_max_bytes', config)
        self.assertFalse((runtime / 'settings.json').exists())
        hooks_path = runtime / 'hooks.json'
        hooks = json.loads(hooks_path.read_text())
        foreign = {'hooks': [{'type': 'command', 'command': 'orca hook'}]}
        hooks['hooks']['SessionStart'] = [foreign]
        hooks_path.write_text(json.dumps(hooks))
        manifest_path = runtime / '.spellbook-render.json'
        manifest = json.loads(manifest_path.read_text())
        manifest['hooks_sha256'] = hashlib.sha256(hooks_path.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest))
        (runtime / 'auth.json').write_text('login')
        render(self.resolved(), 'codex', link_skills)
        self.assertEqual(json.loads(hooks_path.read_text())['hooks']['SessionStart'], [foreign])
        before = hooks_path.stat().st_mtime_ns
        render(self.resolved(), 'codex', link_skills)
        self.assertEqual(before, hooks_path.stat().st_mtime_ns)
        self.assertEqual((runtime / 'auth.json').read_text(), 'login')

    def test_settings_rebuild_keeps_codex_trust_records(self):
        self.prepare()
        setting = self.root / 'catalog/settings/permissions.json'
        setting.write_text('{"model":"gpt-6-luna"}')
        runtime = render(self.resolved(), 'codex', link_skills)
        path = runtime / 'config.toml'
        def approve(*args, **kwargs):
            path.write_text(path.read_text() + f'\n[projects.{json.dumps(str(Path.cwd()))}]\ntrust_level = "trusted"\n[hooks.state]\n{json.dumps(str(runtime / "hooks.json") + ":pre_tool_use:0:0")} = "trusted"\n')
            return subprocess.CompletedProcess(args, 0)
        resolved = self.resolved()
        with patch('spellbook_lib.launcher.resolve', return_value=resolved.active), \
             patch('spellbook_lib.launcher.resolve_profile', return_value=resolved), \
             patch('spellbook_lib.launcher.render', return_value=runtime), \
             patch('spellbook_lib.launcher.shutil.which', return_value='/fake/codex'), \
             patch('spellbook_lib.launcher.real_binary', return_value='/fake/codex'), \
             patch('spellbook_lib.launcher.subprocess.run', side_effect=approve):
            self.assertEqual(launch(self.root, 'codex', []), 0)
        setting.write_text('{"model":"gpt-6.2-sol"}')
        render(self.resolved(), 'codex', link_skills)
        config = tomllib.loads(path.read_text())
        self.assertEqual(config['model'], 'gpt-6.2-sol')
        self.assertEqual(config['projects'][str(Path.cwd())]['trust_level'], 'trusted')
        self.assertEqual(config['hooks']['state'][str(runtime / 'hooks.json') + ':pre_tool_use:0:0'], 'trusted')

    def scoped(self):
        self.prepare()
        self.recipe.write_text('tools=["codex", "claude"]\nhooks=["guards"]\nsettings=["codex-preferences", "codex-mcp"]')
        source = Path(__file__).resolve().parents[1] / 'catalog/settings'
        for name in ('codex-preferences', 'codex-mcp'):
            (self.root / f'catalog/settings/{name}.json').write_bytes((source / f'{name}.json').read_bytes())

    def test_scoped_catalog_exact_config_and_claude_isolation(self):
        self.prepare()
        self.recipe.write_text('tools=["codex", "claude"]\nhooks=["guards"]')
        before = render(self.resolved(), 'claude', link_skills)
        original = (before / 'settings.json').read_bytes()
        self.scoped()
        runtime = render(self.resolved(), 'codex', link_skills)
        expected = {'cli_auth_credentials_store': 'file'}
        for name in ('codex-preferences', 'codex-mcp'):
            expected.update(json.loads((self.root / f'catalog/settings/{name}.json').read_text())['codex'])
        self.assertEqual(tomllib.loads((runtime / 'config.toml').read_text()), expected)
        render(self.resolved(), 'claude', link_skills)
        self.assertEqual((before / 'settings.json').read_bytes(), original)

    def test_scoped_rejects_unknown_and_shell_fields_before_writes(self):
        invalid = [
            {'approval_policy': 'never'}, {'approvals_reviewer': 'auto_review'},
            {'project_doc_max_bytes': 0}, {'hooks': {}},
            {'agents': {'model': 'unexpected'}}, {'agents': []},
            {'model': 42}, {'mcp_servers': []},
            {'tui': {'status_line': []}}, {'tui': {'status_line': 'context-used'}},
            {'tui': {'status_line': ['context used']}}, {'tui': {'status_line': ['$(id)']}},
            {'tui': {'status_line_provider': {'server': 'x', 'tool': 'y'}}},
            {'tui': {'status_line': ['context-used'], 'theme': 'x'}},
        ]
        for server in ({'command': 'npx -y tool'}, {'command': 'npx;echo'},
                       {'command': 'sh', 'args': ['-c', 'echo unsafe']},
                       {'command': 'npx', 'shell': True}, {'command': 'npx', 'args': 'tool'},
                       {'url': 'https://example.com', 'command': 'npx'},
                       {'url': 'file:///tmp/socket'}, {'command': 'npx', 'env': {'X': 1}},
                       {'command': 'npx', 'env': {'SPELLBOOK_ROOT': 'override'}}):
            invalid.append({'mcp_servers': {'demo': server}})
        self.scoped()
        for value in invalid:
            with self.subTest(value=value):
                (self.root / 'catalog/settings/codex-mcp.json').write_text(json.dumps({'codex': value}))
                for tool in ('codex', 'claude'):
                    with self.assertRaises(RenderError):
                        render(self.resolved(), tool, link_skills)
                self.assertFalse((self.root / 'runtime').exists())

    def test_mcp_rejects_direct_process_wrappers(self):
        self.scoped()
        piece = self.root / 'catalog/settings/codex-mcp.json'
        for wrapper in ('env', 'xargs', 'nohup', 'nice', 'timeout', 'stdbuf', 'sudo', 'doas'):
            for command in (wrapper, f'/usr/bin/{wrapper}'):
                with self.subTest(command=command):
                    piece.write_text(json.dumps({'codex': {'mcp_servers': {'demo': {
                        'command': command, 'args': ['sh', '-c', 'echo unsafe']}}}}))
                    for tool in ('codex', 'claude'):
                        with self.assertRaisesRegex(RenderError, 'direct command'):
                            render(self.resolved(), tool, link_skills)
                    self.assertFalse((self.root / 'runtime').exists())

    def test_mcp_urls_require_https_except_explicit_loopback(self):
        from spellbook_lib.codex_settings import validate_codex
        path = self.root / 'catalog/settings/codex-mcp.json'
        for url in ('https://mcp.context7.com/mcp', 'https://example.com:8443/mcp',
                    'http://localhost:3000/mcp', 'http://127.0.0.1/mcp', 'http://[::1]:3000/mcp'):
            with self.subTest(url=url):
                validate_codex({'mcp_servers': {'demo': {'url': url}}}, path)
        for url in ('http://example.com/mcp', 'http://192.168.1.1/mcp',
                    'http://localhost.example.com/mcp', 'http://127.0.0.2/mcp',
                    'http://[::2]/mcp', 'https://user@example.com/mcp',
                    'http://localhost@example.com/mcp', 'file:///tmp/socket'):
            with self.subTest(url=url), self.assertRaises(RenderError):
                validate_codex({'mcp_servers': {'demo': {'url': url}}}, path)

    def test_scoped_pieces_reject_local_override_and_project_source(self):
        from spellbook_lib.render import _validate_settings
        self.scoped()
        source = self.root / 'catalog/settings/codex-mcp.json'
        local = self.root / 'local/settings/codex-mcp.json'
        local.parent.mkdir(parents=True)
        local.write_bytes(source.read_bytes())
        for tool in ('codex', 'claude'):
            with self.subTest(tool=tool), self.assertRaisesRegex(RenderError, 'global catalog'):
                render(self.resolved(), tool, link_skills)
        with self.assertRaisesRegex(RenderError, 'project settings key codex'):
            _validate_settings(json.loads(source.read_text()), source, project=True)
        self.assertFalse((self.root / 'runtime').exists())

    def test_chrome_devtools_privacy_defaults(self):
        self.scoped()
        runtime = render(self.resolved(), 'codex', link_skills)
        server = tomllib.loads((runtime / 'config.toml').read_text())['mcp_servers']['chrome-devtools']
        self.assertEqual(server, {'command': 'npx', 'args': [
            '-y', 'chrome-devtools-mcp@1.12.0', '--no-usage-statistics', '--no-performance-crux']})

    def test_scoped_preferences_change_preserves_approved_trust(self):
        from spellbook_lib.render_codex import approval_baseline, record_approvals
        self.scoped()
        runtime = render(self.resolved(), 'codex', link_skills)
        baseline = approval_baseline(runtime)
        path = runtime / 'config.toml'
        key = str(runtime / 'hooks.json') + ':pre_tool_use:0:0'
        path.write_text(path.read_text() + f'\n[projects.{json.dumps(str(self.root))}]\ntrust_level="trusted"\n[hooks.state]\n{json.dumps(key)}="trusted"\n')
        record_approvals(runtime, baseline, self.root)
        piece = self.root / 'catalog/settings/codex-preferences.json'
        value = json.loads(piece.read_text())
        value['codex']['model'] = 'other-model'
        piece.write_text(json.dumps(value))
        render(self.resolved(), 'codex', link_skills)
        config = tomllib.loads(path.read_text())
        self.assertEqual(config['model'], 'other-model')
        self.assertEqual(config['projects'][str(self.root)]['trust_level'], 'trusted')
        self.assertEqual(config['hooks']['state'][key], 'trusted')

    def test_only_full_selects_codex_pieces(self):
        from spellbook_lib.profile import load_profile
        root = Path(__file__).resolve().parents[1]
        for name in ('full', 'partial', 'vanilla'):
            profile = load_profile(root / f'profiles/{name}.toml')
            selected = set(profile.settings) & {'codex-preferences', 'codex-mcp'}
            self.assertEqual(selected, {'codex-preferences', 'codex-mcp'} if name == 'full' else set())

    def test_git_root_approval_from_nested_launch_folder(self):
        from spellbook_lib.render_codex import approval_baseline, record_approvals
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        cwd = self.root / 'nested'
        cwd.mkdir()
        self.prepare()
        runtime = render(self.resolved(), 'codex', link_skills)
        baseline = approval_baseline(runtime)
        path = runtime / 'config.toml'
        path.write_text(path.read_text() +
                        f'\n[projects.{json.dumps(str(self.root))}]\ntrust_level="trusted"\n')
        record_approvals(runtime, baseline, cwd)
        render(self.resolved(), 'codex', link_skills)
        self.assertEqual(tomllib.loads(path.read_text())['projects'][str(self.root)]['trust_level'], 'trusted')

    def test_worktree_launch_keeps_main_repository_approval(self):
        from spellbook_lib.render_codex import approval_baseline, record_approvals
        main = self.root / 'main-repo'
        main.mkdir()
        git = ['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid']
        subprocess.run(['git', 'init', '-q', str(main)], check=True)
        subprocess.run([*git, '-C', str(main), 'commit', '-q', '--allow-empty', '-m', 'fixture'], check=True)
        worktree = self.root / 'workspace'
        subprocess.run(['git', '-C', str(main), 'worktree', 'add', '-q', str(worktree)], check=True)
        self.prepare()
        runtime = render(self.resolved(), 'codex', link_skills)
        path = runtime / 'config.toml'
        entry = f'\n[projects.{json.dumps(str(main.resolve()))}]\ntrust_level="trusted"\n'
        baseline = approval_baseline(runtime)
        path.write_text(path.read_text() + entry)
        render(self.resolved(), 'codex', link_skills, launch_cwd=worktree)
        self.assertEqual(tomllib.loads(path.read_text())['projects'][str(main.resolve())]['trust_level'], 'trusted')
        record_approvals(runtime, baseline, worktree)
        render(self.resolved(), 'codex', link_skills)
        self.assertEqual(tomllib.loads(path.read_text())['projects'][str(main.resolve())]['trust_level'], 'trusted')

    def test_concurrent_launch_keeps_running_session_approvals(self):
        from spellbook_lib.render_codex import approval_baseline, record_approvals
        self.prepare()
        runtime = render(self.resolved(), 'codex', link_skills)
        hook_key = json.loads((runtime / '.spellbook-render.json').read_text())['managed_hook_keys'][0]
        baseline = approval_baseline(runtime)
        path = runtime / 'config.toml'
        path.write_text(path.read_text() + f'\n[projects.{json.dumps(str(Path.cwd()))}]\ntrust_level="trusted"\n'
                        f'[hooks.state.{json.dumps(hook_key)}]\ntrusted_hash="sha256:x"\n')
        render(self.resolved(), 'codex', link_skills, launch_cwd=Path.cwd())
        record_approvals(runtime, baseline, Path.cwd())
        render(self.resolved(), 'codex', link_skills)
        config = tomllib.loads(path.read_text())
        self.assertEqual(config['projects'][str(Path.cwd())]['trust_level'], 'trusted')
        self.assertEqual(config['hooks']['state'][hook_key]['trusted_hash'], 'sha256:x')

    def assert_codex_ui_state_keeps_hook_approvals(self, session_ended):
        from spellbook_lib.render_codex import approval_baseline, record_approvals
        self.prepare()
        runtime = render(self.resolved(), 'codex', link_skills)
        hook_key = json.loads((runtime / '.spellbook-render.json').read_text())['managed_hook_keys'][0]
        baseline = approval_baseline(runtime)
        path = runtime / 'config.toml'
        path.write_text(path.read_text() + '\n[tui]\nscreen_reader_detection_done = true\n'
                        '[tui.model_availability_nux]\n"new-model" = 1\n'
                        f'[hooks.state.{json.dumps(hook_key)}]\ntrusted_hash="sha256:x"\n')
        if session_ended:
            record_approvals(runtime, baseline, Path.cwd())
        render(self.resolved(), 'codex', link_skills)
        render(self.resolved(), 'codex', link_skills)
        config = tomllib.loads(path.read_text())
        self.assertEqual(config['hooks']['state'][hook_key]['trusted_hash'], 'sha256:x')
        self.assertIs(config['tui']['screen_reader_detection_done'], True)
        self.assertEqual(config['tui']['model_availability_nux'], {'new-model': 1})

    def test_codex_ui_state_keeps_approvals_of_an_ended_session(self):
        self.assert_codex_ui_state_keeps_hook_approvals(session_ended=True)

    def test_codex_ui_state_keeps_approvals_of_a_running_session(self):
        self.assert_codex_ui_state_keeps_hook_approvals(session_ended=False)

    def test_codex_ui_state_is_not_carried_from_a_tampered_config(self):
        self.prepare()
        runtime = render(self.resolved(), 'codex', link_skills)
        path = runtime / 'config.toml'
        path.write_text('model="unexpected"\n' + path.read_text()
                        + '\n[tui]\nscreen_reader_detection_done = true\n')
        render(self.resolved(), 'codex', link_skills)
        config = tomllib.loads(path.read_text())
        self.assertNotIn('model', config)
        self.assertNotIn('tui', config)

    def test_concurrent_launch_drops_unrelated_or_tampered_approvals(self):
        self.prepare()
        runtime = render(self.resolved(), 'codex', link_skills)
        path = runtime / 'config.toml'
        for addition in ('\n[projects."/elsewhere"]\ntrust_level="trusted"\n',
                         '\n[hooks.state]\nunmanaged="trusted"\n',
                         f'\nmodel="unexpected"\n[projects.{json.dumps(str(Path.cwd()))}]\ntrust_level="trusted"\n'):
            with self.subTest(addition=addition):
                path.write_text(path.read_text() + addition)
                render(self.resolved(), 'codex', link_skills, launch_cwd=Path.cwd())
                config = tomllib.loads(path.read_text())
                self.assertNotIn('projects', config)
                self.assertNotIn('hooks', config)
                self.assertNotIn('model', config)

    def test_stored_baseline_survives_repeated_approval_capture(self):
        from spellbook_lib.render_codex import record_approvals
        self.prepare()
        runtime = render(self.resolved(), 'codex', link_skills)
        path = runtime / 'config.toml'
        path.write_text(path.read_text() +
                        f'\n[projects.{json.dumps(str(Path.cwd()))}]\ntrust_level="trusted"\n')
        record_approvals(runtime, cwd=Path.cwd())
        render(self.resolved(), 'codex', link_skills)
        path.write_text(path.read_text().replace('trust_level="trusted"', 'trust_level="untrusted"'))
        record_approvals(runtime, cwd=Path.cwd())
        render(self.resolved(), 'codex', link_skills)
        self.assertEqual(tomllib.loads(path.read_text())['projects'][str(Path.cwd())]['trust_level'], 'untrusted')

    def test_unrelated_approvals_are_not_blessed(self):
        from spellbook_lib.render_codex import approval_baseline, record_approvals
        self.prepare()
        runtime = render(self.resolved(), 'codex', link_skills)
        path = runtime / 'config.toml'
        for addition in ('\n[projects."/elsewhere"]\ntrust_level="trusted"\n',
                         '\n[hooks.state]\nunmanaged="trusted"\n'):
            with self.subTest(addition=addition):
                baseline = approval_baseline(runtime)
                path.write_text(path.read_text() + addition)
                record_approvals(runtime, baseline)
                self.assertEqual((runtime / '.spellbook-render.json').read_bytes(), baseline[1])
                render(self.resolved(), 'codex', link_skills)
                self.assertNotIn('projects', tomllib.loads(path.read_text()))
                self.assertNotIn('hooks', tomllib.loads(path.read_text()))

    def test_launcher_does_not_bless_other_config_changes(self):
        self.prepare()
        runtime = render(self.resolved(), 'codex', link_skills)
        manifest = (runtime / '.spellbook-render.json').read_bytes()
        path = runtime / 'config.toml'
        def tamper(*args, **kwargs):
            path.write_text(path.read_text() + '\nmodel="unexpected"\n[hooks.state]\nexample="trusted"\n')
            return subprocess.CompletedProcess(args, 0)
        resolved = self.resolved()
        with patch('spellbook_lib.launcher.resolve', return_value=resolved.active), \
             patch('spellbook_lib.launcher.resolve_profile', return_value=resolved), \
             patch('spellbook_lib.launcher.render', return_value=runtime), \
             patch('spellbook_lib.launcher.shutil.which', return_value='/fake/codex'), \
             patch('spellbook_lib.launcher.real_binary', return_value='/fake/codex'), \
             patch('spellbook_lib.launcher.subprocess.run', side_effect=tamper):
            self.assertEqual(launch(self.root, 'codex', []), 0)
        self.assertEqual((runtime / '.spellbook-render.json').read_bytes(), manifest)
        render(self.resolved(), 'codex', link_skills)
        self.assertNotIn('hooks', tomllib.loads(path.read_text()))

    def test_symlink_and_invalid_hook_rejected_before_writes(self):
        self.prepare()
        hook = self.root / 'catalog/hooks/guards/codex.json'
        hook.write_text('{"SessionStart":[{"hooks":[{"type":"command","command":"echo unsafe"}]}]}')
        with self.assertRaises(RenderError):
            render(self.resolved(), 'codex', link_skills)
        self.assertFalse((self.root / 'runtime').exists())
        self.prepare()
        runtime = render(self.resolved(), 'codex', link_skills)
        path = runtime / 'config.toml'
        path.unlink()
        outside = self.root / 'external.toml'
        outside.write_text('model="untouched"')
        path.symlink_to(outside)
        with self.assertRaises(RenderError):
            render(self.resolved(), 'codex', link_skills)
        self.assertEqual(outside.read_text(), 'model="untouched"')

    def test_selected_skills_and_plugin_descriptors_are_staged(self):
        self.prepare()
        skill = self.root / 'catalog/skills/demo'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text('demo')
        plugins = self.root / 'catalog/plugins'
        plugins.mkdir()
        (plugins / 'demo.toml').write_text('name="demo"\nsource={git="https://example.test/demo"}')
        self.recipe.write_text('tools=["codex"]\nskills=["demo"]\nplugins=["demo"]')
        runtime = render(self.resolved(), 'codex', link_skills)
        self.assertEqual((runtime / 'skills/demo').resolve(), skill)
        self.assertEqual((runtime / 'plugins/demo.toml').read_text(), (plugins / 'demo.toml').read_text())
        self.recipe.write_text('tools=["codex"]')
        render(self.resolved(), 'codex', link_skills)
        self.assertFalse((runtime / 'skills/demo').exists())
        self.assertFalse((runtime / 'plugins/demo.toml').exists())

    def test_changed_runtime_files_lose_trust_and_foreign_hooks(self):
        self.prepare()
        runtime = render(self.resolved(), 'codex', link_skills)
        path = runtime / 'config.toml'
        path.write_text(path.read_text() + '\n[projects."/project"]\ntrust_level="trusted"\n[hooks.state]\nexample="trusted"\n')
        hooks_path = runtime / 'hooks.json'
        hooks = json.loads(hooks_path.read_text())
        hooks['hooks']['SessionStart'] = [{'hooks': [{'type': 'command', 'command': 'untrusted foreign hook'}]}]
        hooks_path.write_text(json.dumps(hooks))
        warning = io.StringIO()
        with redirect_stderr(warning):
            render(self.resolved(), 'codex', link_skills)
        config = tomllib.loads(path.read_text())
        self.assertNotIn('projects', config)
        self.assertNotIn('hooks', config)
        self.assertNotIn('SessionStart', json.loads(hooks_path.read_text())['hooks'])
        self.assertIn('warning', warning.getvalue().lower())
        manifest = json.loads((runtime / '.spellbook-render.json').read_text())
        self.assertEqual(manifest['config_sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(manifest['hooks_sha256'], hashlib.sha256(hooks_path.read_bytes()).hexdigest())

    def test_config_copied_from_committed_project_data_loses_trust(self):
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        committed = self.root / 'committed-config.toml'
        committed.write_text('cli_auth_credentials_store="file"\n[hooks.state]\nexample="trusted"\n[projects."/repo"]\ntrust_level="trusted"\n')
        subprocess.run(['git', '-C', str(self.root), 'add', str(committed)], check=True)
        subprocess.run(['git', '-C', str(self.root), '-c', 'user.name=Test', '-c',
                        'user.email=test@example.invalid', 'commit', '-qm', 'fixture'], check=True)
        self.prepare()
        runtime = self.root / 'runtime/codex/personal/vanilla'
        runtime.mkdir(parents=True)
        (runtime.parent / '.spellbook-account').touch()
        (runtime / 'config.toml').write_bytes(committed.read_bytes())
        render(self.resolved(), 'codex', link_skills)
        config = tomllib.loads((runtime / 'config.toml').read_text())
        self.assertNotIn('hooks', config)
        self.assertNotIn('projects', config)

    def test_every_runtime_is_ignored_and_tracked_runtimes_are_refused(self):
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        self.prepare()
        runtime = render(self.resolved(), 'codex', link_skills)
        self.assertEqual((self.root / 'runtime/.gitignore').read_text(), '*\n')
        subprocess.run(['git', '-C', str(self.root), 'check-ignore', str(runtime / 'auth.json')], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(self.root), 'add', '-f', str(runtime / 'config.toml')], check=True)
        with self.assertRaisesRegex(RenderError, str(self.root / 'runtime')):
            render(self.resolved(), 'codex', link_skills)
        self.recipe.write_text('tools=["claude"]')
        with self.assertRaisesRegex(RenderError, str(self.root / 'runtime')):
            render(self.resolved(), 'claude', link_skills)


if __name__ == '__main__':
    unittest.main()
