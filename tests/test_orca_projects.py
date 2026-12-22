import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_launcher

ROOT = test_launcher.ROOT
sys.path.insert(0, str(ROOT / 'engine'))
from spellbook_lib.orca_projects import (  # noqa: E402
    NotARepository,
    ProjectMatch,
    _git,
    list_projects,
    normalize_group_key,
    normalize_remote_url,
    project_key,
    read_projects,
    resolve_project,
    select_project_mapping,
    set_group,
    set_project,
    unset_group,
    unset_project,
)


class OrcaProjects(unittest.TestCase):
    def setUp(self):
        test_launcher.Launcher.setUp(self)
        self.env['GIT_CONFIG_GLOBAL'] = os.devnull
        self.env['GIT_CONFIG_NOSYSTEM'] = '1'
        patcher = patch.dict(os.environ, {
            'HOME': str(self.home),
            'GIT_CONFIG_GLOBAL': os.devnull,
            'GIT_CONFIG_NOSYSTEM': '1',
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, directory, *arguments):
        return subprocess.run(['git', '-C', str(directory), *arguments], check=True,
                              capture_output=True, text=True, env=self.env)

    def repository(self, name, remote=None):
        path = self.home / name
        path.mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', str(path)], check=True, env=self.env)
        if remote:
            self.git(path, 'remote', 'add', 'origin', remote)
        return path

    def test_remote_urls_normalize_host_credentials_and_git_suffix(self):
        self.assertEqual(normalize_remote_url('https://person@EXAMPLE.test/Owner/Repo.git/'),
                         'https://example.test/Owner/Repo')
        self.assertEqual(normalize_remote_url('git@EXAMPLE.test:Owner/Repo.git'),
                         'ssh://example.test/Owner/Repo')
        self.assertEqual(normalize_remote_url('ssh://git@EXAMPLE.test:22/Owner/Repo.git'),
                         'ssh://example.test:22/Owner/Repo')

    def test_worktree_and_main_checkout_share_origin_key(self):
        repository = self.repository('origin repo', 'https://EXAMPLE.test/Owner/Repo.git')
        (repository / 'file').write_text('initial\n')
        self.git(repository, 'add', 'file')
        subprocess.run(['git', '-C', str(repository), '-c', 'user.name=Test',
                        '-c', 'user.email=test@example.test', 'commit', '-qm', 'initial'],
                       check=True, env=self.env)
        worktree = self.home / 'worktree with space'
        self.git(repository, 'worktree', 'add', '-q', '-b', 'feature', str(worktree))
        nested = worktree / 'src'
        nested.mkdir()

        expected = 'https://example.test/Owner/Repo'
        self.assertEqual(project_key(repository), expected)
        self.assertEqual(project_key(nested), expected)

    def test_repository_without_origin_uses_main_absolute_path_key(self):
        repository = self.repository('local repo')
        nested = repository / 'src'
        nested.mkdir()
        self.assertEqual(project_key(nested), f'path:{repository.resolve()}')

    def test_exact_mapping_precedes_longest_matching_group(self):
        mappings = {
            'example.com/example-group/*': ('personal', 'vanilla'),
            'example.com/example-group/platform/*': ('work', 'partial'),
            'https://example.com/example-group/platform/agent': ('personal', 'full'),
        }

        self.assertEqual(select_project_mapping(
            'https://example.com/example-group/platform/agent', mappings),
            ProjectMatch('exact', 'https://example.com/example-group/platform/agent', 'personal', 'full'))
        self.assertEqual(select_project_mapping(
            'ssh://git@example.com:2222/example-group/platform/agent', mappings),
            ProjectMatch('group', 'example.com/example-group/platform/*', 'work', 'partial'))

    def test_group_matching_uses_segment_boundaries_and_excludes_prefix_itself(self):
        mappings = {'example.com/example-group/*': ('personal', 'vanilla')}
        self.assertEqual(select_project_mapping(
            'https://example.com:443/example-group/project', mappings),
            ProjectMatch('group', 'example.com/example-group/*', 'personal', 'vanilla'))
        self.assertIsNone(select_project_mapping(
            'ssh://git@example.com:2222/example-group-evil/project', mappings))
        self.assertIsNone(select_project_mapping('https://example.com/example-group', mappings))

    def test_path_group_matching_uses_segment_boundaries(self):
        mappings = {'path:/abs/dir/*': ('personal', 'vanilla')}
        self.assertEqual(select_project_mapping('path:/abs/dir/repository', mappings).kind, 'group')
        self.assertIsNone(select_project_mapping('path:/abs/directory/repository', mappings))
        self.assertIsNone(select_project_mapping('path:/abs/dir', mappings))

    def test_group_prefix_normalization_rejects_broad_or_malformed_prefixes(self):
        self.assertEqual(normalize_group_key('https://user@example.com:2222/team'),
                         'example.com/team/*')
        for prefix in ('*', '/team', 'path:relative/team', 'path:/*', 'example.com/*/team'):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                normalize_group_key(prefix)

    def test_set_unset_group_validate_and_call_owner_guard(self):
        with patch('spellbook_lib.owner.confirm_owner_change') as confirm:
            key = set_group(self.global_root, 'example.com/example-group', 'vanilla')
            self.assertEqual(key, 'example.com/example-group/*')
            self.assertEqual(list_projects(self.global_root)[key], ('personal', 'vanilla'))
            self.assertEqual(unset_group(self.global_root, 'https://example.com/example-group'), key)
        self.assertEqual(confirm.call_args_list, [unittest.mock.call(self.global_root),
                                                  unittest.mock.call(self.global_root)])
        with patch('spellbook_lib.owner.confirm_owner_change'):
            with self.assertRaisesRegex(ValueError, 'invalid account name'):
                set_group(self.global_root, 'example.com/team', 'vanilla', 'BAD')
            with self.assertRaisesRegex(ValueError, 'no such profile'):
                set_group(self.global_root, 'example.com/team', 'unknown-profile')

    def test_cli_set_group_list_and_unset_group(self):
        prefix = 'example.com/example-group'
        result = self.ok(test_launcher.Launcher.cli(
            self, 'orca-project', 'set-group', prefix, 'vanilla', interactive=True,
            confirmation=self.global_root.name))
        self.assertIn('mapped group example.com/example-group/*', result.stdout)
        listing = self.ok(test_launcher.Launcher.cli(self, 'orca-project', 'list'))
        self.assertIn("group 'example.com/example-group/*' personal vanilla", listing.stdout)

        removed = self.ok(test_launcher.Launcher.cli(
            self, 'orca-project', 'unset-group', prefix, interactive=True,
            confirmation=self.global_root.name))
        self.assertIn('removed group mapping example.com/example-group/*', removed.stdout)
        self.assertEqual(list_projects(self.global_root), {})

    def test_set_unset_and_list_round_trip_with_owner_guard(self):
        repository = self.repository('mapped repo', 'ssh://git@example.test/owner/repo.git')
        with patch('spellbook_lib.owner.confirm_owner_change') as confirm:
            key = set_project(self.global_root, repository, 'vanilla')
            self.assertEqual(list_projects(self.global_root), {key: ('personal', 'vanilla')})
            self.assertEqual(unset_project(self.global_root, repository), key)
        self.assertEqual(confirm.call_args_list, [unittest.mock.call(self.global_root),
                                                  unittest.mock.call(self.global_root)])
        self.assertEqual(read_projects(self.global_root), {})
        self.assertEqual((self.global_root / 'local/orca-projects').read_text(), '')

    def test_malformed_mapping_reports_file_and_line(self):
        path = self.global_root / 'local/orca-projects'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('https://example.test/repo personal\n')
        with self.assertRaisesRegex(ValueError, r'local/orca-projects:1: expected <project-key> <account> <harness>'):
            read_projects(self.global_root)

    def test_unmapped_resolution_returns_no_override(self):
        repository = self.repository('unmapped repo')
        result = resolve_project(self.global_root, repository)
        self.assertEqual(result, {
            'key': f'path:{repository.resolve()}',
            'mapped': False,
            'account': None,
            'harness': None,
            'matched': None,
            'matched_key': None,
            'env': {},
        })
        self.assertFalse((self.global_root / 'runtime').exists())

    def test_two_projects_render_different_tool_environments(self):
        claude_profile = self.global_root / 'profiles/claude-only.toml'
        codex_profile = self.global_root / 'profiles/codex-only.toml'
        claude_profile.write_text('tools = ["claude"]\n')
        codex_profile.write_text('tools = ["codex"]\n')
        first = self.repository('claude project', 'https://example.test/team/claude.git')
        second = self.repository('codex project', 'https://example.test/team/codex.git')
        with patch('spellbook_lib.owner.confirm_owner_change'):
            set_project(self.global_root, first, 'claude-only')
            set_project(self.global_root, second, 'codex-only', 'work')

        first_result = resolve_project(self.global_root, first)
        second_result = resolve_project(self.global_root, second)
        self.assertEqual(first_result['env'], {
            'CLAUDE_CONFIG_DIR': str(self.global_root / 'runtime/claude/personal/claude-only')
        })
        self.assertEqual(second_result['env'], {
            'CODEX_HOME': str(self.global_root / 'runtime/codex/work/codex-only')
        })
        self.assertEqual((first_result['account'], first_result['harness']), ('personal', 'claude-only'))
        self.assertEqual((second_result['account'], second_result['harness']), ('work', 'codex-only'))
        self.assertEqual((first_result['matched'], second_result['matched']), ('exact', 'exact'))

    def test_group_resolution_reports_matched_key(self):
        repository = self.repository('group project', 'https://example.com/example-group/project.git')
        with patch('spellbook_lib.owner.confirm_owner_change'):
            group_key = set_group(self.global_root, 'example.com/example-group', 'vanilla')

        result = resolve_project(self.global_root, repository)

        self.assertTrue(result['mapped'])
        self.assertEqual(result['matched'], 'group')
        self.assertEqual(result['matched_key'], group_key)

    def test_cli_resolve_emits_json_contract(self):
        repository = self.repository('cli repo')
        result = self.ok(test_launcher.Launcher.cli(self, 'orca-project', 'resolve', str(repository)))
        self.assertEqual(json.loads(result.stdout), {
            'key': f'path:{repository.resolve()}',
            'mapped': False,
            'account': None,
            'harness': None,
            'matched': None,
            'matched_key': None,
            'env': {},
        })

    def folder_outside_git(self):
        # self.home sits inside this checkout, so a folder outside every repository must live elsewhere.
        directory = tempfile.TemporaryDirectory(prefix='spellbook-no-git-')
        self.addCleanup(directory.cleanup)
        return Path(directory.name).resolve()

    def test_only_a_missing_repository_is_not_a_repository(self):
        outside = self.folder_outside_git()
        with self.assertRaises(NotARepository):
            project_key(outside)
        for stderr in ('fatal: detected dubious ownership in repository at /x\n',
                       'fatal: kein Git-Repository (oder irgendeines der Elternverzeichnisse): .git\n'):
            failure = subprocess.CompletedProcess([], 128, '', stderr)
            with self.subTest(stderr=stderr), patch('spellbook_lib.orca_projects._git', return_value=failure):
                with self.assertRaises(ValueError) as raised:
                    project_key(outside)
                self.assertNotIsInstance(raised.exception, NotARepository)

    def test_git_runs_untranslated(self):
        with patch.dict(os.environ, {'LANGUAGE': 'de', 'LC_ALL': 'de_DE.UTF-8'}), \
                patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            _git(self.home, 'status')
        environment = run.call_args.kwargs['env']
        self.assertEqual(environment['LC_ALL'], 'C')
        self.assertNotIn('LANGUAGE', environment)

    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return result


if __name__ == '__main__':
    unittest.main()
