"""New pushed refs scan full history without trusting remote advertisements."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PushRevisions(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.remote = self.root / 'remote.git'
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        self.env.update(GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1')
        self.git('init', '-q')
        self.git('config', 'user.name', 'test')
        self.git('config', 'user.email', 'test@example.com')
        self.git('commit', '--allow-empty', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD').strip()
        subprocess.run(['git', 'init', '-q', '--bare', str(self.remote)], env=self.env, check=True)
        self.git('remote', 'add', 'origin', str(self.remote))
        self.git('push', '-q', 'origin', 'HEAD:main')
        self.git('commit', '--allow-empty', '-qm', 'unadvertised')
        self.tip = self.git('rev-parse', 'HEAD').strip()
        self.git('update-ref', 'refs/remotes/origin/stale', self.tip)

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], env=self.env, text=True)

    def revisions(self, remote='origin', old=None, destination=None):
        result = subprocess.run(['sh', str(ROOT / 'engine/git-hooks/push-revisions.sh'), remote, *([str(destination)] if destination is not None else [])],
                                cwd=self.repo, env=self.env, capture_output=True, text=True,
                                input=f'refs/heads/new {self.tip} refs/heads/new {old or "0" * 40}\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        _, *args = result.stdout.split()
        return self.git('rev-list', *args).splitlines(), result

    def test_new_ref_scans_full_history_despite_remote_and_tracking_refs(self):
        for remote in ('origin', str(self.remote), str(self.root / 'missing.git')):
            with self.subTest(remote=remote):
                commits, result = self.revisions(remote)
                self.assertEqual(set(commits), {self.tip, self.base})
                self.assertEqual(result.stderr, '')

    def test_new_ref_skips_owner_reviewed_ancestors(self):
        self.git('config', '--add', 'pre-push.origin.reviewedCommit', self.base[:12])
        commits, result = self.revisions()
        self.assertEqual(commits, [self.tip])
        self.assertEqual(result.stderr, '')

    def test_reviewed_commits_count_only_for_their_remote_and_ancestry(self):
        self.git('checkout', '-q', '-b', 'side', self.base)
        self.git('commit', '--allow-empty', '-qm', 'side')
        side = self.git('rev-parse', 'HEAD').strip()
        self.git('checkout', '-q', '-')
        for key, value, remote in (('pre-push.other.reviewedCommit', self.base, 'origin'),
                                   ('pre-push.origin.reviewedCommit', side, 'origin'),
                                   ('pre-push.origin.reviewedCommit', 'not-a-commit', 'origin'),
                                   ('pre-push.origin.reviewedCommit', self.base, str(self.remote))):
            with self.subTest(key=key, value=value, remote=remote):
                self.git('config', '--add', key, value)
                commits, _ = self.revisions(remote)
                self.assertEqual(set(commits), {self.tip, self.base})
                self.git('config', '--unset-all', key)

    def test_updated_ref_range_is_unchanged(self):
        commits, result = self.revisions('does-not-exist', old=self.base)
        self.assertEqual(commits, [self.tip])
        self.assertEqual(result.stderr, '')

    def test_new_ref_scans_full_history_with_distinct_fetch_and_push_urls(self):
        destination = self.root / 'push.git'
        subprocess.run(['git', 'init', '-q', '--bare', str(destination)], env=self.env, check=True)
        self.git('push', '-q', 'origin', 'HEAD:main')
        self.git('push', '-q', str(destination), self.base + ':refs/heads/main')
        self.git('config', 'remote.origin.pushurl', str(destination))
        commits, _ = self.revisions(destination=destination)
        self.assertEqual(set(commits), {self.tip, self.base})

    def test_new_ref_does_not_query_destination(self):
        import shlex
        import shutil
        tools = self.root / 'tools'
        tools.mkdir()
        git = tools / 'git'
        marker = self.root / 'queried'
        git.write_text('#!/bin/sh\nif [ "$1" = ls-remote ]; then touch '
                       + shlex.quote(str(marker)) + '; exit 0; fi\nexec '
                       + shlex.quote(shutil.which('git')) + ' "$@"\n')
        git.chmod(0o755)
        self.env['PATH'] = str(tools) + os.pathsep + self.env['PATH']
        commits, _ = self.revisions()
        self.assertEqual(set(commits), {self.tip, self.base})
        self.assertFalse(marker.exists())

    def test_content_stage_scans_full_history_for_new_ref(self):
        self.git('config', 'user.email', 'test@users.noreply.github.com')
        (self.repo / 'planted.txt').write_text('AWS_ACCESS_KEY_ID=' + 'AKIA' + 'Q7M2N5P4R6S3T2V5' + '\n')
        self.git('add', 'planted.txt')
        self.git('commit', '-qm', 'planted fixture')
        tip = self.git('rev-parse', 'HEAD').strip()
        self.git('push', '-q', 'origin', 'HEAD:main')
        destination = self.root / 'content-push.git'
        subprocess.run(['git', 'init', '-q', '--bare', str(destination)], env=self.env, check=True)
        self.git('config', 'remote.origin.pushurl', str(destination))
        result = subprocess.run(['sh', str(ROOT / 'engine/git-hooks/pre-push'), 'origin', str(destination)],
                                cwd=self.repo, env=self.env, capture_output=True, text=True,
                                input=f'refs/heads/new {tip} refs/heads/new {"0" * 40}\n')
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn('possible secret', result.stderr)
