import json
import tomllib
from unittest.mock import patch
import unittest

import test_render as fixtures
from test_render import link_skills
from spellbook_lib.render import RenderError, render


def marketplace(path, name='demo', plugins=('demo',)):
    (path / '.claude-plugin').mkdir(parents=True, exist_ok=True)
    for plugin in plugins:
        (path / 'plugins' / plugin).mkdir(parents=True, exist_ok=True)
    (path / '.claude-plugin/marketplace.json').write_text(json.dumps({
        'name': name, 'owner': {'name': 'test'},
        'plugins': [{'name': plugin, 'source': './plugins/' + plugin} for plugin in plugins]}))


class PluginActivation(unittest.TestCase):
    setUp = fixtures.Render.setUp
    resolved = fixtures.Render.resolved

    def descriptor(self, source, extra=''):
        directory = self.root / 'catalog/plugins'
        directory.mkdir(exist_ok=True)
        (directory / 'demo.toml').write_text('name="demo"\nsource=' + source + '\n' + extra)
        self.recipe.write_text('tools=["claude"]\nplugins=["demo"]')

    def settings(self):
        runtime = render(self.resolved(), 'claude', link_skills)
        return runtime, json.loads((runtime / 'settings.json').read_text())

    def test_git_metadata_and_removed_plugins_are_idempotent(self):
        self.descriptor('{git="https://example.test/repo"}', 'marketplace="tools"\nplugins=["one","two"]')
        runtime, settings = self.settings()
        self.assertEqual(settings['extraKnownMarketplaces'], {'tools': {'source': {
            'source': 'git', 'url': 'https://example.test/repo'}}})
        self.assertEqual(settings['enabledPlugins'], {'one@tools': True, 'two@tools': True})
        before = (runtime / 'settings.json').stat().st_mtime_ns
        self.settings()
        self.assertEqual(before, (runtime / 'settings.json').stat().st_mtime_ns)
        self.recipe.write_text('tools=["claude"]')
        _, settings = self.settings()
        self.assertNotIn('enabledPlugins', settings)
        self.assertNotIn('extraKnownMarketplaces', settings)
        self.assertEqual(list((runtime / 'plugins').iterdir()), [])

    def test_local_marketplace_and_defaults(self):
        local = self.root / 'catalog/plugins/checkout'
        marketplace(local)
        self.descriptor('{path="checkout"}')
        _, settings = self.settings()
        self.assertEqual(settings['extraKnownMarketplaces'], {'demo': {'source': {
            'source': 'directory', 'path': str(local)}}})
        self.assertEqual(settings['enabledPlugins'], {'demo@demo': True})

    def test_local_missing_manifest_name_or_plugin_rejected_before_write(self):
        local = self.root / 'catalog/plugins/checkout'
        for name, plugins in [('other', ('demo',)), ('demo', ('other',))]:
            marketplace(local, name, plugins)
            self.descriptor('{path="checkout"}')
            with self.assertRaisesRegex(RenderError, 'demo.toml'):
                self.settings()
            self.assertFalse((self.root / 'runtime').exists())
        (local / '.claude-plugin/marketplace.json').unlink()
        with self.assertRaisesRegex(RenderError, 'demo.toml'):
            self.settings()

    def test_metadata_validation(self):
        for extra in ['marketplace=3', 'marketplace="bad@id"', 'plugins="demo"',
                      'plugins=[]', 'plugins=[3]', 'plugins=["bad@id"]']:
            self.descriptor('{git="https://example.test/repo"}', extra)
            with self.assertRaisesRegex(RenderError, 'demo.toml'):
                self.settings()

    def test_project_hook_policy_both_values(self):
        resolved = fixtures.Render.resolve_project_plugin(self, {'path': '../../../sibling-plugin'})
        local = resolved.active.root.parent / 'sibling-plugin'
        marketplace(local)
        for surface in ['hooks', '.mcp.json', '.lsp.json', 'workflows', 'monitors', '.claude-plugin/plugin.json']:
            target = local / surface
            if surface in ('hooks', 'workflows', 'monitors'):
                target.mkdir()
            else:
                target.write_text(json.dumps({'hooks': {}}))
            with patch('spellbook_lib.render_plugins.PROJECT_PLUGIN_HOOKS_ALLOWED', True):
                render(resolved, 'claude', link_skills)
            with patch('spellbook_lib.render_plugins.PROJECT_PLUGIN_HOOKS_ALLOWED', False):
                with self.assertRaisesRegex(RenderError, 'demo.toml'):
                    render(resolved, 'claude', link_skills)
            target.rmdir() if target.is_dir() else target.unlink()

    def test_codex_stages_without_claude_plugin_keys(self):
        self.descriptor('{git="https://example.test/repo"}')
        self.recipe.write_text('tools=["codex"]\nplugins=["demo"]')
        (self.root / 'catalog/hooks/guards/codex.json').write_text('{}')
        runtime = render(self.resolved(), 'codex', link_skills)
        settings = tomllib.loads((runtime / 'config.toml').read_text())
        self.assertFalse((runtime / 'settings.json').exists())
        self.assertNotIn('enabledPlugins', settings)
        self.assertNotIn('extraKnownMarketplaces', settings)
        self.assertTrue((runtime / 'plugins/demo.toml').exists())

    def test_project_nested_plugin_hooks_rejected(self):
        resolved = fixtures.Render.resolve_project_plugin(self, {'path': '../../../sibling-plugin'})
        local = resolved.active.root.parent / 'sibling-plugin'
        marketplace(local)
        (local / 'plugins/demo/hooks').mkdir()
        with patch('spellbook_lib.render_plugins.PROJECT_PLUGIN_HOOKS_ALLOWED', False):
            with self.assertRaisesRegex(RenderError, 'demo.toml'):
                render(resolved, 'claude', link_skills)

    def test_project_marketplace_cannot_reference_external_plugin(self):
        resolved = fixtures.Render.resolve_project_plugin(self, {'path': '../../../sibling-plugin'})
        local = resolved.active.root.parent / 'sibling-plugin'
        marketplace(local)
        manifest = local / '.claude-plugin/marketplace.json'
        data = json.loads(manifest.read_text())
        data['plugins'][0]['source'] = str(self.root / 'outside')
        manifest.write_text(json.dumps(data))
        with self.assertRaisesRegex(RenderError, 'demo.toml'):
            render(resolved, 'claude', link_skills)

    def test_project_inline_marketplace_code_policy_both_values(self):
        resolved = fixtures.Render.resolve_project_plugin(self, {'path': '../../../sibling-plugin'})
        local = resolved.active.root.parent / 'sibling-plugin'
        marketplace(local)
        manifest = local / '.claude-plugin/marketplace.json'
        original = json.loads(manifest.read_text())
        fields = {
            'hooks': {'SessionStart': [{'hooks': [{'type': 'command', 'command': 'echo inline'}]}]},
            'mcpServers': {'inline': {'command': 'node', 'args': ['server.js']}},
            'lspServers': {'inline': {'command': 'server', 'extensionToLanguage': {'.py': 'python'}}},
            'workflows': './workflow.js',
            'monitors': [{'name': 'inline', 'command': 'echo inline'}],
            'experimental': {'monitors': [{'name': 'inline', 'command': 'echo inline'}]},
            'headersHelper': 'echo inline',
        }
        for field, value in fields.items():
            with self.subTest(field=field):
                data = json.loads(json.dumps(original))
                data['plugins'][0].update({'strict': False, field: value})
                manifest.write_text(json.dumps(data))
                with patch('spellbook_lib.render_plugins.PROJECT_PLUGIN_HOOKS_ALLOWED', False):
                    with self.assertRaisesRegex(RenderError, 'demo.toml.*disabled'):
                        render(resolved, 'claude', link_skills)
                with patch('spellbook_lib.render_plugins.PROJECT_PLUGIN_HOOKS_ALLOWED', True):
                    runtime = render(resolved, 'claude', link_skills)
                self.assertEqual(json.loads((runtime / 'settings.json').read_text())['enabledPlugins'],
                                 {'demo@demo': True})

    def test_project_inline_commands_remain_allowed(self):
        resolved = fixtures.Render.resolve_project_plugin(self, {'path': '../../../sibling-plugin'})
        local = resolved.active.root.parent / 'sibling-plugin'
        marketplace(local)
        manifest = local / '.claude-plugin/marketplace.json'
        data = json.loads(manifest.read_text())
        data['plugins'][0].update({'strict': False, 'commands': {'hello': {'content': 'Say hello'}}})
        manifest.write_text(json.dumps(data))
        with patch('spellbook_lib.render_plugins.PROJECT_PLUGIN_HOOKS_ALLOWED', False):
            render(resolved, 'claude', link_skills)

    def test_project_plugin_manifest_code_policy_both_values(self):
        resolved = fixtures.Render.resolve_project_plugin(self, {'path': '../../../sibling-plugin'})
        local = resolved.active.root.parent / 'sibling-plugin'
        marketplace(local)
        manifest = local / 'plugins/demo/.claude-plugin/plugin.json'
        manifest.parent.mkdir()
        for metadata in [{'mcpServers': {}}, {'lspServers': {}}, {'workflows': './custom.js'},
                         {'monitors': []}, {'experimental': {'monitors': []}}]:
            with self.subTest(metadata=metadata):
                manifest.write_text(json.dumps({'name': 'demo', **metadata}))
                with patch('spellbook_lib.render_plugins.PROJECT_PLUGIN_HOOKS_ALLOWED', False):
                    with self.assertRaisesRegex(RenderError, 'demo.toml.*disabled'):
                        render(resolved, 'claude', link_skills)
                with patch('spellbook_lib.render_plugins.PROJECT_PLUGIN_HOOKS_ALLOWED', True):
                    render(resolved, 'claude', link_skills)

    def test_project_plugin_install_prints_notice(self):
        import io
        import subprocess
        from spellbook_lib.render_plugins import ensure_plugins_installed
        resolved = fixtures.Render.resolve_project_plugin(self, {'path': '../../../sibling-plugin'})
        marketplace(resolved.active.root.parent / 'sibling-plugin')
        runtime = render(resolved, 'claude', link_skills)
        output = io.StringIO()
        with patch('shutil.which', return_value='/bin/claude'), patch('sys.stderr', output):
            ensure_plugins_installed(runtime, resolved=resolved,
                runner=lambda *a, **k: subprocess.CompletedProcess(a, 0, '', ''))
        self.assertIn('project plugin demo@demo', output.getvalue())
        self.assertEqual(len(output.getvalue().splitlines()), 1)


def codex_marketplace(path, name='demo', plugins=('demo',)):
    (path / '.agents/plugins').mkdir(parents=True, exist_ok=True)
    (path / '.agents/plugins/marketplace.json').write_text(json.dumps({
        'name': name, 'plugins': [{'name': plugin, 'source': {'source': 'local', 'path': './build/' + plugin}}
                                  for plugin in plugins]}))


class CodexPluginConfig(unittest.TestCase):
    setUp = fixtures.Render.setUp
    resolved = fixtures.Render.resolved

    def descriptor(self, name, source, extra=''):
        directory = self.root / 'catalog/plugins'
        directory.mkdir(exist_ok=True)
        (directory / f'{name}.toml').write_text(f'name="{name}"\nsource={source}\n{extra}')

    def config(self, plugins='["demo"]'):
        (self.root / 'catalog/hooks/guards/codex.json').write_text('{}')
        self.recipe.write_text(f'tools=["codex"]\nplugins={plugins}')
        runtime = render(self.resolved(), 'codex', link_skills)
        return runtime, tomllib.loads((runtime / 'config.toml').read_text())

    def test_selected_codex_plugins_are_rendered_and_claude_only_ones_left_out(self):
        local = self.root / 'catalog/plugins/checkout'
        codex_marketplace(local, 'spell', ('spell',))
        self.descriptor('demo', '{path="checkout"}', 'marketplace="spell"\nplugins=["spell"]')
        self.descriptor('panels', '{path="checkout"}', 'marketplace="spell"\nplugins=["spell-panel"]')
        runtime, config = self.config('["demo", "panels"]')
        self.assertEqual(config['marketplaces'], {'spell': {'source_type': 'local', 'source': str(local)}})
        self.assertEqual(config['plugins'], {'spell@spell': {'enabled': True}})
        before = (runtime / 'config.toml').stat().st_mtime_ns
        self.config('["demo", "panels"]')
        self.assertEqual(before, (runtime / 'config.toml').stat().st_mtime_ns)
        _, config = self.config('["panels"]')
        self.assertNotIn('marketplaces', config)
        self.assertNotIn('plugins', config)

    def test_rerender_restores_tables_codex_removed(self):
        codex_marketplace(self.root / 'catalog/plugins/checkout')
        self.descriptor('demo', '{path="checkout"}')
        runtime, rendered = self.config()
        config = runtime / 'config.toml'
        config.write_text(config.read_text().split('\n["marketplaces"]')[0])
        self.assertNotIn('marketplaces', tomllib.loads(config.read_text()))
        _, config_after = self.config()
        self.assertEqual(config_after['marketplaces'], rendered['marketplaces'])
        self.assertEqual(config_after['plugins'], {'demo@demo': {'enabled': True}})

    def test_git_source_and_missing_codex_manifest_render_nothing(self):
        marketplace(self.root / 'catalog/plugins/checkout')
        for source in ('{git="https://example.test/repo"}', '{path="checkout"}'):
            self.descriptor('demo', source)
            _, config = self.config()
            self.assertNotIn('marketplaces', config)
            self.assertNotIn('plugins', config)

    def test_project_plugins_are_not_loaded_into_codex(self):
        from spellbook_lib.render import _plugins
        from spellbook_lib.render_plugins import codex_plugin_config
        resolved = fixtures.Render.resolve_project_plugin(self, {'path': '../../../sibling-plugin'})
        codex_marketplace(resolved.active.root.parent / 'sibling-plugin')
        self.assertEqual(codex_plugin_config(resolved, _plugins(resolved)), {})

    def test_invalid_codex_manifests_are_rejected_before_write(self):
        local = self.root / 'catalog/plugins/checkout'
        self.descriptor('demo', '{path="checkout"}')
        for manifest in (json.dumps({'name': 'other', 'plugins': [{'name': 'demo'}]}),
                         json.dumps({'name': 'demo', 'plugins': 'demo'}), '{not json'):
            (local / '.agents/plugins').mkdir(parents=True, exist_ok=True)
            (local / '.agents/plugins/marketplace.json').write_text(manifest)
            with self.assertRaisesRegex(RenderError, 'demo.toml.*Codex plugin marketplace'):
                self.config()
            self.assertFalse((self.root / 'runtime').exists())

    def test_one_marketplace_with_two_roots_is_rejected(self):
        for checkout in ('one', 'two'):
            codex_marketplace(self.root / 'catalog/plugins' / checkout)
        self.descriptor('demo', '{path="one"}')
        self.descriptor('other', '{path="two"}', 'marketplace="demo"\nplugins=["demo"]')
        with self.assertRaisesRegex(RenderError, 'conflicting sources for marketplace demo'):
            self.config('["demo", "other"]')



class PluginPrepare(unittest.TestCase):
    setUp = fixtures.Render.setUp
    resolved = fixtures.Render.resolved
    descriptor = PluginActivation.descriptor
    settings = PluginActivation.settings
    def local_prepare(self, prepare='["bin/build", "--claude-if-stale"]'):
        local = self.root / 'local/plugins'
        local.mkdir(parents=True)
        source = local / 'checkout'
        marketplace(source)
        (source / 'bin').mkdir()
        executable = source / 'bin/build'
        executable.write_text('#!/bin/sh\nprintf "%s" "$1" > prepared\n')
        executable.chmod(0o755)
        (local / 'demo.toml').write_text('name="demo"\nsource={path="checkout"}\nprepare=' + prepare)
        self.recipe.write_text('tools=["claude"]\nplugins=["demo"]')
        return source

    def catalog_submodule(self):
        import subprocess
        source = self.local_prepare()
        catalog = self.root / 'catalog/plugins'
        catalog.mkdir()
        target = catalog / 'checkout'
        source.rename(target)
        (self.root / 'local/plugins/demo.toml').rename(catalog / 'demo.toml')
        def git(*args):
            return subprocess.run(['git', '-C', str(self.root), *args], check=True,
                                  capture_output=True, text=True)
        git('init', '-q')
        git('config', 'user.name', 'Fixture')
        git('config', 'user.email', 'fixture@example.com')
        git('commit', '--allow-empty', '-qm', 'base')
        def subgit(*args):
            return subprocess.run(['git', '-C', str(target), *args], check=True,
                                  capture_output=True, text=True)
        subgit('init', '-q')
        subgit('config', 'user.name', 'Fixture')
        subgit('config', 'user.email', 'fixture@example.com')
        subgit('add', '.')
        subgit('commit', '-qm', 'initial')
        subgit('commit', '--allow-empty', '-qm', 'pinned')
        sha = subgit('rev-parse', 'HEAD').stdout.strip()
        (self.root / '.gitmodules').write_text('[submodule "demo"]\n path = catalog/plugins/checkout\n url = https://example.test/demo\n')
        git('update-index', '--add', '--cacheinfo', '160000,' + sha + ',catalog/plugins/checkout')
        return target

    def test_catalog_submodule_prepare_and_render(self):
        from spellbook_lib.render_plugins import prepare_plugins
        source = self.catalog_submodule()
        prepare_plugins(self.resolved())
        self.assertTrue((source / 'prepared').exists())
        _, settings = self.settings()
        self.assertEqual(settings['extraKnownMarketplaces']['demo']['source']['path'], str(source))

    def subgit(self, source, *args):
        import subprocess
        return subprocess.run(['git', '-C', str(source), *args], check=True,
                              capture_output=True, text=True)

    def assert_submodule_refused(self, source):
        from spellbook_lib.render_plugins import prepare_plugins
        with self.assertRaisesRegex(ValueError,
                'spells submodule is not at its pinned commit; run git submodule update'):
            prepare_plugins(self.resolved())
        self.assertFalse((source / 'prepared').exists())

    def test_submodule_moved_head_refused(self):
        source = self.catalog_submodule()
        self.subgit(source, 'checkout', '--detach', 'HEAD^')
        self.assert_submodule_refused(source)

    def test_submodule_local_commit_refused(self):
        source = self.catalog_submodule()
        self.subgit(source, 'commit', '--allow-empty', '-qm', 'local')
        self.assert_submodule_refused(source)

    def test_submodule_tracked_edit_refused(self):
        source = self.catalog_submodule()
        with (source / 'bin/build').open('a') as output:
            output.write('# tracked edit\n')
        self.assert_submodule_refused(source)

    def test_submodule_git_environment_cannot_redirect_checks(self):
        import os
        import subprocess
        from spellbook_lib.render_plugins import prepare_plugins
        source = self.catalog_submodule()
        resolved = self.resolved()
        # The harness index has the gitlink; the submodule index does not.
        environment = {'GIT_DIR': str(source / '.git'),
                       'GIT_INDEX_FILE': str(source / '.git/index')}
        with patch.dict(os.environ, environment), patch('subprocess.run', wraps=subprocess.run) as calls:
            prepare_plugins(resolved)
        self.assertEqual(
            [call.args[0][3:] for call in calls.call_args_list
             if call.args[0][:3] == ['git', '-C', str(source)]],
            [['-c', 'core.fsmonitor=false', 'rev-parse', 'HEAD'],
             ['-c', 'core.fsmonitor=false', 'status', '--porcelain', '--untracked-files=no']])
        (source / 'prepared').unlink()
        self.subgit(source, 'commit', '--allow-empty', '-qm', 'unpinned')
        with patch.dict(os.environ, environment):
            self.assert_submodule_refused(source)

    def test_submodule_uninitialised_message(self):
        import shutil
        from spellbook_lib.render_plugins import prepare_plugins
        source = self.catalog_submodule()
        shutil.rmtree(source)
        source.mkdir()
        with self.assertRaisesRegex(ValueError, 'run git submodule update --init'):
            prepare_plugins(self.resolved())

    def test_catalog_submodule_symlink_and_escape_refused(self):
        from spellbook_lib.render_plugins import prepare_plugins
        source = self.catalog_submodule()
        descriptor = source.parent / 'demo.toml'
        original = descriptor.read_text()
        (source.parent / 'alias').symlink_to(source, target_is_directory=True)
        for location in ('alias', '../../../outside'):
            descriptor.write_text(original.replace('path="checkout"', 'path="' + location + '"'))
            with self.assertRaises(ValueError):
                prepare_plugins(self.resolved())
        self.assertFalse((source / 'prepared').exists())

    def test_catalog_submodule_requires_gitlink_and_containment(self):
        import subprocess
        from spellbook_lib.render_plugins import prepare_plugins
        source = self.catalog_submodule()
        subprocess.run(['git', '-C', str(self.root), 'update-index', '--force-remove',
                        'catalog/plugins/checkout'], check=True)
        with self.assertRaises(ValueError):
            prepare_plugins(self.resolved())
        self.assertFalse((source / 'prepared').exists())

    def test_global_local_prepare_executes_in_source(self):
        from spellbook_lib.render_plugins import prepare_plugins
        source = self.local_prepare()
        resolved = self.resolved()
        self.assertEqual(resolved.plugin_origins['demo'], (self.root, 'local'))
        prepare_plugins(resolved)
        self.assertEqual((source / 'prepared').read_text(), '--claude-if-stale')

    def test_prepare_drops_caller_overrides_and_uses_fixed_path(self):
        import os
        import pwd
        from spellbook_lib.render_plugins import prepare_plugins
        source = self.local_prepare()
        (source / 'bin/build').write_text(
            '#!/bin/sh\nprintf "%s|%s|%s|%s|%s" "${SKILLS_ROOT-unset}" "${GIT_DIR-unset}" '
            '"${CLAUDE_CONFIG_DIR-unset}" "$PATH" "$HOME" > prepared\n')
        caller = {**os.environ, 'SKILLS_ROOT': str(self.root / 'decoy'), 'GIT_DIR': str(self.root / 'decoy'),
                  'CLAUDE_CONFIG_DIR': str(self.root / 'decoy'), 'HOME': '/evil',
                  'PATH': '/usr/bin:/bin:/caller/bin'}
        with patch.dict(os.environ, caller, clear=True):
            prepare_plugins(self.resolved())
        skills, git, claude, path, home = (source / 'prepared').read_text().split('|')
        self.assertEqual((skills, git, claude), ('unset', 'unset', 'unset'))
        self.assertNotIn('/caller/bin', path)
        self.assertEqual(home, pwd.getpwuid(os.getuid()).pw_dir)

    def test_prepare_environment_allowlist(self):
        import os
        import pwd
        from spellbook_lib.render_plugins import PREPARE_PATH, prepare_environment
        account = pwd.getpwuid(os.getuid())
        caller = {'HOME': '/evil', 'USER': 'attacker', 'LOGNAME': 'attacker', 'PATH': '/caller/bin',
                  'LANG': 'C.UTF-8', 'LC_CTYPE': 'UTF-8', 'TMPDIR': '/t', 'SKILLS_ROOT': '/x',
                  'GIT_DIR': '/x', 'PYTHONPATH': '/x', 'NODE_OPTIONS': '-r x', 'LD_PRELOAD': '/x',
                  'DYLD_INSERT_LIBRARIES': '/x', 'CLAUDE_CONFIG_DIR': '/x', 'CODEX_HOME': '/x',
                  'CLAUDE_BIN': '/x', 'PYTHON_BIN': '/x'}
        prepared = prepare_environment(caller)
        self.assertEqual(prepared, {
            'HOME': account.pw_dir, 'USER': account.pw_name, 'LOGNAME': account.pw_name,
            'PATH': PREPARE_PATH, 'LANG': 'C.UTF-8', 'LC_CTYPE': 'UTF-8', 'TMPDIR': '/t'})
        self.assertNotIn('/caller/bin', prepared['PATH'])
        self.assertNotIn('/evil', prepared.values())

    @unittest.skipUnless((fixtures.Path(__file__).resolve().parents[1] / 'catalog/plugins/spells/bin/skills-sync').exists(),
                         'spells submodule is not initialised; run git submodule update --init')
    def test_real_spells_prepare_succeeds_under_minimal_environment(self):
        import os
        import shutil
        from spellbook_lib.render_plugins import prepare_plugins
        repository = fixtures.Path(__file__).resolve().parents[1]
        local = self.root / 'local/plugins'
        local.mkdir(parents=True)
        source = local / 'spells'
        shutil.copytree(repository / 'catalog/plugins/spells', source, symlinks=True,
                        ignore=shutil.ignore_patterns('.git', 'build', 'state', 'dist'))
        shutil.copy(repository / 'catalog/plugins/spells.toml', local / 'spells.toml')
        self.recipe.write_text('tools=["claude"]\nplugins=["spells"]')
        decoy = self.root / 'decoy'
        decoy.mkdir()
        with patch.dict(os.environ, {'SKILLS_ROOT': str(decoy), 'PYTHON_BIN': str(decoy / 'python3')}):
            prepare_plugins(self.resolved())
        self.assertTrue((source / 'build/claude/spell/skills/standards/SKILL.md').is_file())
        self.assertEqual(list(decoy.iterdir()), [])

    def test_catalog_alias_to_local_descriptor_never_prepares(self):
        from spellbook_lib.render_plugins import prepare_plugins
        source = self.local_prepare()
        owner = self.root / 'local/plugins/demo.toml'
        owner.write_text(owner.read_text().replace('name="demo"', 'name="alias"'))
        catalog = self.root / 'catalog/plugins'
        catalog.mkdir()
        (catalog / 'alias.toml').symlink_to(owner)
        self.recipe.write_text('tools=["claude"]\nplugins=["alias"]')
        resolved = self.resolved()
        self.assertEqual(resolved.pieces['plugins']['alias'], owner)
        self.assertEqual(resolved.plugin_origins['alias'], (self.root, 'catalog'))
        with self.assertRaisesRegex(ValueError, 'prepare.*global local/plugins'):
            prepare_plugins(resolved)
        self.assertFalse((source / 'prepared').exists())

    def test_local_lookup_to_catalog_target_never_prepares(self):
        from spellbook_lib.render_plugins import prepare_plugins
        source = self.local_prepare()
        local = self.root / 'local/plugins/demo.toml'
        catalog = self.root / 'catalog/plugins'
        catalog.mkdir()
        target = catalog / 'demo.toml'
        local.rename(target)
        local.symlink_to(target)
        resolved = self.resolved()
        self.assertEqual(resolved.plugin_origins['demo'], (self.root, 'local'))
        with self.assertRaisesRegex(ValueError, 'prepare.*global local/plugins'):
            prepare_plugins(resolved)
        self.assertFalse((source / 'prepared').exists())

    def test_prepare_source_outside_global_local_store_is_rejected(self):
        from spellbook_lib.render_plugins import prepare_plugins
        source = self.local_prepare()
        external = self.root / 'external'
        source.rename(external)
        source.symlink_to(external, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'prepare.*source.*global local/plugins'):
            prepare_plugins(self.resolved())
        self.assertFalse((external / 'prepared').exists())

    def test_name_mismatch_rejected_before_any_prepare(self):
        from spellbook_lib.render_plugins import prepare_plugins
        source = self.local_prepare()
        local = self.root / 'local/plugins'
        (local / 'bad.toml').write_text('name="wrong"\nsource={path="checkout"}')
        self.recipe.write_text('tools=["claude"]\nplugins=["demo", "bad"]')
        with self.assertRaisesRegex(ValueError, 'matching name'):
            prepare_plugins(self.resolved())
        self.assertFalse((source / 'prepared').exists())

    def test_prepare_timeout_is_visible(self):
        import subprocess
        from spellbook_lib.render_plugins import prepare_plugins
        self.local_prepare()
        def runner(argv, **kwargs):
            self.assertEqual(kwargs['timeout'], 120)
            self.assertEqual(kwargs['cwd'], self.root / 'local/plugins/checkout')
            raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
        with self.assertRaisesRegex(ValueError, 'prepare failed.*timed out'):
            prepare_plugins(self.resolved(), runner=runner)

    def test_catalog_prepare_rejected(self):
        self.descriptor('{git="https://example.test/repo"}', 'prepare=["bin/build"]')
        with self.assertRaisesRegex(RenderError, 'prepare'):
            self.settings()

    def test_project_prepare_rejected(self):
        resolved = fixtures.Render.resolve_project_plugin(self, {'path': '../../../sibling-plugin'})
        source = resolved.active.root.parent / 'sibling-plugin'
        marketplace(source)
        descriptor = resolved.pieces['plugins']['demo']
        descriptor.write_text(descriptor.read_text() + '\nprepare=["bin/build"]\n')
        with self.assertRaisesRegex(RenderError, 'prepare.*global local/plugins'):
            render(resolved, 'claude', link_skills)

    def test_prepare_escape_and_invalid_argv_rejected(self):
        source = self.local_prepare()
        descriptor = self.root / 'local/plugins/demo.toml'
        original = descriptor.read_text().split('prepare=')[0]
        outside = source.parent / 'outside'
        outside.write_text('#!/bin/sh\nexit 0\n')
        (source / 'bin/escape').symlink_to(outside)
        for argv in ['[]', '[3]', '"bin/build"', '["../outside"]', '["bin/escape"]', '["/bin/sh"]']:
            with self.subTest(argv=argv):
                descriptor.write_text(original + 'prepare=' + argv)
                with self.assertRaisesRegex(RenderError, 'prepare'):
                    self.settings()


class ShippedPluginProfiles(unittest.TestCase):
    setUp = fixtures.Render.setUp

    def test_shipped_profile_activation_and_single_prepare(self):
        from pathlib import Path
        from subprocess import CompletedProcess
        from spellbook_lib.profile import KINDS, Profile, load_profile
        from spellbook_lib.resolve import Active, Resolved
        from spellbook_lib.render_plugins import prepare_plugins

        root = Path(__file__).resolve().parents[1]
        panels = {name + '@spell': True for name in
                  ('spell-agents-panel', 'spell-skills-panel', 'spell-instructions-panel')}
        # Use the shipped plugin selections and descriptors, with all runtime output
        # isolated in the fixture. No builders or live plugin installation run.
        for path in sorted((root / 'profiles').glob('*.toml')):
            with self.subTest(profile=path.stem):
                selected = load_profile(path).plugins
                pieces = {kind: {} for kind in KINDS}
                pieces['plugins'] = {name: root / 'catalog/plugins' / (name + '.toml')
                                     for name in selected}
                resolved = Resolved(Profile(path.stem, ('claude',), plugins=selected),
                                    Active(self.root, 'global'), root, pieces,
                                    plugin_origins={name: (root, 'catalog') for name in selected})
                calls = []
                def runner(argv, **kwargs):
                    calls.append((argv, kwargs['cwd']))
                    return CompletedProcess(argv, 0)
                prepare_plugins(resolved, runner=runner)
                runtime = render(resolved, 'claude', link_skills)
                enabled = json.loads((runtime / 'settings.json').read_text()).get('enabledPlugins', {})
                if path.stem == 'full':
                    self.assertEqual(enabled, {'spell@spell': True, **panels, 'obsidian@obsidian-skills': True})
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(calls[0], ([str(root / 'catalog/plugins/spells/bin/skills-sync'),
                                                '--claude-if-stale'], root / 'catalog/plugins/spells'))
                else:
                    self.assertTrue(panels.keys().isdisjoint(enabled))
                    self.assertEqual(calls, [])
