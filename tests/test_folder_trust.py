import io
import json
import os
import tomllib
import unittest
from contextlib import redirect_stderr
from pathlib import Path

import test_render
from test_render import link_skills
from spellbook_lib.folder_trust import STORE, prepare
from spellbook_lib.render import render


def trust_entry(folder) -> str:
    return f'\n[projects.{json.dumps(str(folder))}]\ntrust_level = "trusted"\n'


class FolderTrust(unittest.TestCase):
    setUp = test_render.Render.setUp
    resolved = test_render.Render.resolved

    def prepare_recipe(self):
        self.recipe.write_text('tools=["codex", "claude"]\nhooks=["guards"]')
        piece = self.root / 'catalog/hooks/guards'
        (piece / 'codex.json').write_text((piece / 'claude.json').read_text())
        self.folder = self.root / 'work'
        self.folder.mkdir()

    def codex(self, account='personal'):
        return render(self.resolved(), 'codex', link_skills, account=account)

    def claude(self, account='personal', accepted=None):
        runtime = render(self.resolved(), 'claude', link_skills, account=account)
        if accepted is not None:
            path = runtime / '.claude.json'
            path.write_text(json.dumps({'userID': 'keep', 'projects': {
                str(folder): {'hasTrustDialogAccepted': True, 'allowedTools': []} for folder in accepted}}))
            os.chmod(path, 0o600)
        return runtime

    def codex_projects(self, runtime):
        return tomllib.loads((runtime / 'config.toml').read_text()).get('projects', {})

    def claude_projects(self, runtime):
        return json.loads((runtime / '.claude.json').read_text())['projects']

    def test_codex_click_in_launched_folder_survives_render_without_launcher(self):
        self.prepare_recipe()
        runtime = self.codex()
        prepare(self.root, 'codex', runtime, self.folder)  # Orca shim launch in the folder.
        config = runtime / 'config.toml'
        key = str(runtime / 'hooks.json') + ':pre_tool_use:0:0'
        config.write_text(config.read_text() + trust_entry(self.folder)
                          + f'\n[hooks.state]\n{json.dumps(key)} = "trusted"\n')
        self.codex()  # e.g. `spellbook orca` restart: no launch folder.
        self.assertEqual(self.codex_projects(runtime)[str(self.folder)]['trust_level'], 'trusted')
        self.assertEqual(tomllib.loads(config.read_text())['hooks']['state'][key], 'trusted')

    def test_click_for_folder_never_launched_is_dropped_and_not_shared(self):
        self.prepare_recipe()
        runtime = self.codex()
        elsewhere = self.root / 'elsewhere'
        config = runtime / 'config.toml'
        config.write_text(config.read_text() + trust_entry(elsewhere))
        other = self.codex(account='work')
        prepare(self.root, 'codex', other, self.folder)
        self.codex()
        self.assertNotIn(str(elsewhere), self.codex_projects(runtime))
        self.assertNotIn(str(elsewhere), self.codex_projects(other))
        self.assertEqual(json.loads((self.root / STORE).read_text())['trusted'], [])

    def test_one_claude_acceptance_reaches_every_provider_and_account(self):
        self.prepare_recipe()
        codex = self.codex(account='work')
        accepted_in = self.claude(accepted=[self.folder])
        target = self.claude(account='work', accepted=[])
        prepare(self.root, 'claude', accepted_in, self.folder)
        prepare(self.root, 'codex', codex, self.folder)
        prepare(self.root, 'claude', target, self.folder)
        self.assertEqual(self.codex_projects(codex)[str(self.folder)]['trust_level'], 'trusted')
        self.assertIs(self.claude_projects(target)[str(self.folder)]['hasTrustDialogAccepted'], True)
        self.assertEqual(json.loads((target / '.claude.json').read_text())['userID'], 'keep')
        self.assertEqual((target / '.claude.json').stat().st_mode & 0o777, 0o600)
        # The next render keeps it as a blessed entry.
        self.codex(account='work')
        self.assertEqual(self.codex_projects(codex)[str(self.folder)]['trust_level'], 'trusted')

    def test_codex_acceptance_of_plain_folder_stays_out_of_claude(self):
        # Claude trust would cover every subfolder; Codex trusted only this one.
        self.prepare_recipe()
        codex = self.codex()
        prepare(self.root, 'codex', codex, self.folder)
        config = codex / 'config.toml'
        config.write_text(config.read_text() + trust_entry(self.folder))
        target = self.claude(accepted=[])
        prepare(self.root, 'claude', target)
        self.assertNotIn(str(self.folder), self.claude_projects(target))
        self.codex(account='work')  # Other Codex runtimes still get it.
        self.assertIn(str(self.folder), self.codex_projects(self.root / 'runtime/codex/work/vanilla'))

    def test_worktree_main_root_needs_backlink(self):
        import subprocess
        from spellbook_lib.folder_trust import launch_folders
        git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false']
        main = self.root / 'main'
        subprocess.run([*git, 'init', '-q', str(main)], check=True)
        subprocess.run([*git, '-C', str(main), 'commit', '-q', '--allow-empty', '-m', 'x'], check=True)
        worktree = self.root / 'tree'
        subprocess.run([*git, '-C', str(main), 'worktree', 'add', '-q', str(worktree)], check=True)
        self.assertIn(str(main.resolve()), launch_folders(worktree))
        # A clone pointing its gitdir at another repository's metadata gains nothing.
        forged = self.root / 'forged'
        forged.mkdir()
        gitdir = self.root / 'forged-gitdir'
        gitdir.mkdir()
        (gitdir / 'commondir').write_text(str(main / '.git'))
        (gitdir / 'HEAD').write_text('ref: refs/heads/main\n')
        (forged / '.git').write_text(f'gitdir: {gitdir}\n')
        self.assertNotIn(str(main.resolve()), launch_folders(forged))

    def test_codex_acceptance_reaches_claude(self):
        self.prepare_recipe()
        (self.folder / '.git').mkdir()  # A repository root, where Codex records trust.
        codex = self.codex()
        prepare(self.root, 'codex', codex, self.folder)
        config = codex / 'config.toml'
        config.write_text(config.read_text() + trust_entry(self.folder))
        target = self.claude(accepted=[])
        prepare(self.root, 'claude', target)
        self.assertIs(self.claude_projects(target)[str(self.folder)]['hasTrustDialogAccepted'], True)

    def test_acceptance_of_unlaunched_folder_is_not_shared(self):
        self.prepare_recipe()
        source = self.claude(accepted=[self.folder])
        target = self.codex()
        prepare(self.root, 'claude', source)
        prepare(self.root, 'codex', target)
        self.assertNotIn(str(self.folder), self.codex_projects(target))

    def test_explicit_codex_untrusted_entry_wins(self):
        self.prepare_recipe()
        source = self.claude(accepted=[self.folder])
        prepare(self.root, 'claude', source, self.folder)
        target = self.codex(account='work')  # The render writes the shared trust.
        self.assertEqual(self.codex_projects(target)[str(self.folder)]['trust_level'], 'trusted')
        config = target / 'config.toml'
        config.write_text(config.read_text().replace('"trusted"', '"untrusted"'))
        self.codex(account='work')
        prepare(self.root, 'codex', target)
        self.assertEqual(self.codex_projects(target)[str(self.folder)]['trust_level'], 'untrusted')

    def test_missing_claude_config_is_not_created(self):
        self.prepare_recipe()
        source = self.claude(accepted=[self.folder])
        prepare(self.root, 'claude', source, self.folder)
        fresh = self.claude(account='work')
        prepare(self.root, 'claude', fresh)
        self.assertFalse((fresh / '.claude.json').exists())

    def test_runtime_outside_global_harness_is_untouched(self):
        self.prepare_recipe()
        outside = self.root / 'elsewhere/runtime/claude/personal/vanilla'
        outside.mkdir(parents=True)
        (outside / '.claude.json').write_text('{"projects": {}}')
        prepare(self.root, 'claude', outside, self.folder)
        self.assertEqual((outside / '.claude.json').read_text(), '{"projects": {}}')
        self.assertFalse((self.root / STORE).exists())

    def test_orca_shim_shares_trust_before_exec(self):
        import shutil
        import sys
        from unittest.mock import patch
        from spellbook_lib import path_shim
        self.prepare_recipe()
        engine = self.root / 'engine'
        shutil.copytree(Path(path_shim.__file__).parent, engine / 'spellbook_lib',
                        ignore=shutil.ignore_patterns('__pycache__'))
        target = self.codex(account='work')  # Rendered before the folder was accepted anywhere.
        source = self.claude(accepted=[self.folder])
        prepare(self.root, 'claude', source, self.folder)
        self.assertNotIn(str(self.folder), self.codex_projects(target))
        with (patch.dict(os.environ, {'CODEX_HOME': str(target)}),
              patch.object(path_shim, 'python_binary', return_value=sys.executable)):
            path_shim.share_folder_trust('codex', engine)
        self.assertEqual(self.codex_projects(target)[str(self.folder)]['trust_level'], 'trusted')

    def test_damaged_store_warns_and_never_raises(self):
        self.prepare_recipe()
        runtime = self.codex()
        (self.root / STORE).parent.mkdir()
        for damaged in ('not json', '{"launched": 5, "trusted": null}', '[]'):
            with self.subTest(damaged=damaged):
                (self.root / STORE).write_text(damaged)
                prepare(self.root, 'codex', runtime, self.folder)  # Starts fresh.
                self.assertIn(str(self.folder), json.loads((self.root / STORE).read_text())['launched'])
        (runtime / '.spellbook-render.json').write_text('[]')
        error = io.StringIO()
        with redirect_stderr(error):
            prepare(self.root, 'codex', runtime, self.folder)
        self.assertIn('folder trust not shared', error.getvalue())


if __name__ == '__main__':
    unittest.main()
