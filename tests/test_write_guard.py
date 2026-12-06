import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class WriteGuard(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.global_root = self.home / '.spellbook'
        self.hook = self.global_root / 'catalog/hooks/guards/write-guard.py'
        self.hook.parent.mkdir(parents=True)
        shutil.copy(ROOT / 'catalog/hooks/guards/write-guard.py', self.hook)
        shutil.copytree(ROOT / 'engine/spellbook_lib', self.global_root / 'engine/spellbook_lib', ignore=shutil.ignore_patterns('__pycache__'))
        self.project = self.home / 'project/.spellbook'
        (self.global_root / 'local').mkdir()
        (self.global_root / 'local/trusted-folders').write_text(str(self.project.parent) + '\n')
        self.env = {**os.environ, 'HOME': str(self.home),
                    'CLAUDE_CONFIG_DIR': str(self.home / 'custom-claude'),
                    'GIT_CONFIG_GLOBAL': str(self.home / 'custom-git')}

    def check(self, path, expected=2, cwd=None):
        result = subprocess.run([sys.executable, '-I', str(self.hook)],
                                input=json.dumps({'cwd': str(cwd or self.home), 'tool_name': 'Edit',
                                                  'tool_input': {'file_path': str(path)}}),
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, str(path) + ': ' + result.stderr)
        return result

    def test_catalog_submodule_worktree_and_git_pointer_block(self):
        source = self.global_root / 'catalog/plugins/spells'
        source.mkdir(parents=True)
        (source / '.git').write_text('gitdir: ../../../.git/modules/catalog/plugins/spells')
        for path in (source / 'skills/demo.md', source / 'build/output.json', source / '.git'):
            self.check(path)

    def test_secret_scan_workflow_is_protected(self):
        workflow = self.home / 'project/.github/workflows/secret-scan.yml'
        self.check(workflow)
        self.check(self.home / 'project/.GITHUB/WORKFLOWS/secret-scan.yml')
        self.check(self.home / 'project/.github/workflows/ordinary.yml', 0)
        workflow.parent.mkdir(parents=True)
        workflow.write_text('fixture')
        symlink = self.home / 'workflow-link'
        symlink.symlink_to(workflow)
        self.check(symlink)
        hardlink = self.home / 'workflow-alias'
        os.link(workflow, hardlink)
        self.check(hardlink, cwd=self.home / 'project')

    def test_case_aliases_block(self):
        for path in (self.home / '.GIT/config', self.home / '.Spellbook/local/trusted-folders'):
            with self.subTest(path=path):
                self.check(path)

    def test_codex_instructions_and_rules_are_protected(self):
        self.env['CODEX_HOME'] = str(self.home / 'custom-codex')
        for root in (self.home / 'custom-codex', self.home / '.codex',
                     self.project / 'runtime/codex/full', self.global_root / 'runtime/codex/full'):
            for name in ('AGENTS.md', 'rules/policy.md', 'rules/nested/policy.md'):
                self.check(root / name)
        self.check(self.home / 'custom-codex/notes.md', 0)

    def test_claude_settings_block(self):
        for path in (self.home / '.claude/settings.json', self.home / 'repo/.claude/settings.local.json',
                     self.home / 'custom-claude/settings.json'):
            with self.subTest(path=path):
                self.check(path)

    def test_other_git_configuration_blocks(self):
        for path in (self.home / '.git/config.worktree', self.home / '.git/worktrees/topic/config',
                     self.home / '.git/worktrees/topic/config.worktree', self.home / '.gitconfig',
                     self.home / '.config/git/config', self.home / 'custom-git', self.home / 'repo.git/config'):
            with self.subTest(path=path):
                self.check(path)

    def test_installed_and_trusted_sources_block_but_worktrees_are_editable(self):
        for root in (self.global_root, self.project):
            for directory in ('engine', 'catalog', 'profiles', 'local'):
                with self.subTest(root=root, directory=directory):
                    self.check(root / directory / 'source.py')
            self.check(root / 'state/notes.md', 0)
            self.check(root / 'runtime/claude/full/auth.json', 0)
            self.check(root / 'runtime/claude/full/settings.json')
        development = self.home / 'worktree'
        (development / 'catalog').mkdir(parents=True)
        (development / 'profiles').mkdir()
        for directory in ('engine', 'catalog', 'profiles', 'local'):
            self.check(development / directory / 'source.py', 0)

    def test_existing_hardlinks_to_protected_files_block(self):
        for i, path in enumerate((self.home / '.gitconfig', self.home / '.git/config',
                                 self.home / '.claude/settings.json', self.global_root / 'engine/launcher.py',
                                 self.project / 'profiles/full.toml')):
            with self.subTest(path=path):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('fixture')
                alias = self.home / f'innocent-{i}.txt'
                os.link(path, alias)
                self.check(alias)

    def test_trust_applies_to_harness_not_project_sources(self):
        self.check(self.project / 'catalog/hooks/x/claude.json')
        self.check(self.project / 'profiles/default.toml')
        self.check(self.project.parent / 'engine/x.py', 0)
        self.check(self.project.parent / 'catalog/rules/x.md', 0)

    def test_linked_worktree_pointers_are_explicitly_protected(self):
        repo = self.home / 'repo'
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.com',
                        'commit', '--allow-empty', '-qm', 'base'], check=True)
        worktree = self.home / 'linked'
        subprocess.run(['git', '-C', str(repo), 'worktree', 'add', '-q', str(worktree)], check=True)
        gitdir = Path((worktree / '.git').read_text().strip().removeprefix('gitdir: '))
        for path in (worktree / '.git', gitdir / 'commondir'):
            with self.subTest(path=path):
                result = self.check(path)
                self.assertIn('protected Git', result.stderr)

    def test_linked_worktree_source_file_remains_editable(self):
        worktree = self.home / 'development'
        worktree.mkdir()
        gitdir = self.home / 'separate-gitdir'
        gitdir.mkdir()
        (worktree / '.git').write_text('gitdir: ' + str(gitdir))
        source = worktree / 'code.py'
        source.write_text('fixture')
        self.check(source, 0, cwd=worktree)

    def test_commondir_in_separate_gitdir_blocks(self):
        worktree = self.home / 'development'
        worktree.mkdir()
        gitdir = self.home / 'separate-gitdir'
        gitdir.mkdir()
        (worktree / '.git').write_text('gitdir: ../separate-gitdir')
        commondir = gitdir / 'commondir'
        commondir.write_text('../common')
        result = self.check(commondir, cwd=worktree)
        self.assertIn('protected Git', result.stderr)

    def test_shared_account_login_and_harness_controls(self):
        for root in (self.global_root, self.project):
            account = root / 'runtime/codex/work'
            account.mkdir(parents=True)
            (account / 'auth.json').write_text('synthetic login')
            runtime = account / 'vanilla'
            runtime.mkdir()
            (runtime / 'auth.json').symlink_to('../auth.json')
            for path in (account / '.spellbook-account', root / 'runtime/claude/work/.spellbook-account',
                         account / 'auth.json', runtime / 'auth.json', runtime / 'config.toml',
                         runtime / 'hooks.json', runtime / 'AGENTS.md', runtime / 'rules/policy.md',
                         root / 'runtime/claude/work/vanilla/settings.json'):
                self.check(path)
            self.check(root / 'runtime/claude/work/vanilla/auth.json', 0)

    def test_all_claude_runtime_plugin_registries_are_protected(self):
        from itertools import product
        for root, account, harness in product((self.global_root, self.project),
                                              ('personal', 'work'), ('full', 'work-dev')):
            runtime = root / 'runtime/claude' / account / harness
            for registry in ('known_marketplaces.json', 'installed_plugins.json'):
                self.check(runtime / 'plugins' / registry)
            self.check(runtime / 'plugins/cache/data.json', 0)
