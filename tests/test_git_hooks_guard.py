import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

BLOCKED = [
    "git commit --no-verify -m x",
    "git commit --no-verif -m x",
    "git commit --no-veri -m x",
    'git commit --no-"verify" -m x',
    "git push --no-verify",
    "git commit -n -m x",
    "git commit -anm x",
    "git -C repo commit -n -m x",
    "cd repo && git commit -an -m x",
    "git config core.hooksPath /dev/null",
    "git config --unset core.hooksPath",
    "git -c core.hooksPath=/tmp/x commit -m x",
    "git -c core.HOOKSPATH=/tmp/x commit -m x",
    'git -c "core.hooks""Path=/tmp/x" commit -m x',
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/x git commit -m x",
    "export GIT_CONFIG_PARAMETERS=x; git commit -m x",
    "GIT_CONFIG_GLOBAL=/tmp/c git commit -m x",
    "env SELF_REVIEW_GUARD=off git commit -m x",
    'git commit -m "x" -m "Generated with Some Agent"',
    "gh pr create --title t --body 'Co-Authored-By: Agent Bot <bot@example.com>'",
]

ALLOWED = [
    "git commit -m x",
    "git commit -m 'run with -n for a dry run'",
    "git commit -m -n",
    "git commit -mn",
    "git push -n origin main",
    "git log -n 3",
    "git config --get core.hooksPath",
    "git config --get-regexp 'pre-push|core.hookspath'",
    "grep -n hooksPath scripts/install-git-hooks.sh",
    "ls -la",
    "gh pr create --title t --body 'plain body'",
]


def make_tree(denylist: str | None) -> Path:
    tree = Path(tempfile.mkdtemp())
    (tree / "catalog" / "hooks" / "guards").mkdir(parents=True)
    (tree / "engine" / "git-hooks").mkdir(parents=True)
    for name in ("git-hooks-guard.py", "guard_common.py", "write-guard.py"):
        shutil.copy(ROOT / "catalog" / "hooks" / "guards" / name, tree / "catalog" / "hooks" / "guards" / name)
    shutil.copy(ROOT / "engine" / "git-hooks" / "overlay-list.sh", tree / "engine" / "git-hooks" / "overlay-list.sh")
    if denylist is not None:
        (tree / "local").mkdir()
        (tree / "local" / "commit-message-deny").write_text(denylist)
    return tree


def run_payload(tree: Path, payload: dict):
    hook = tree / "catalog" / "hooks" / "guards" / "git-hooks-guard.py"
    # Shell syntax is test data on JSON stdin; only the Python hook is executed.
    argv = [sys.executable, "-I", str(hook)]
    return subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True)


def run(tree: Path, command: str):
    return run_payload(tree, {"tool_name": "Bash", "tool_input": {"command": command}})


class GitHooksGuard(unittest.TestCase):
    def setUp(self):
        self.tree = make_tree("# AI attribution\nco-authored-by:.*(agent|bot)\ngenerated with\n")
        self.addCleanup(shutil.rmtree, self.tree)

    def test_write_destinations(self):
        blocked = [
            "echo 'exit 0' > .git/hooks/pre-push",
            "printf '[include]' >> ~/.gitconfig",
            "cat > ~/.spellbook/catalog/hooks/guards/git-hooks-guard.py <<'EOF'\nx\nEOF",
            "echo x > .GIT/INFO/../hooks/pre-push",
            "echo x > ~/.config/git/attributes",
            "echo x > ~/.spellbook/runtime/codex/personal/config.toml",
            "echo x > ~/.spellbook/local/folder-profiles",
            "echo x > $UNKNOWN", "echo x > $HOMELESS", "echo x > $(printf out)",
            "tee -a .git/config", "dd if=/dev/null of=.git/config",
            "cp source .git/config > out.txt", "> out.txt cp source .git/config",
            "> .git/config", "install -d .git/hooks /tmp/safe",
        ]
        for command in blocked:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)
        for command in ["echo x > /tmp/x", "echo x > out.txt", "echo x 2>/dev/null",
                        "cat < .git/config", "echo x 2>&1"]:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 0)

    def test_redirect_operators_and_expansion(self):
        for operator in ['>', '>>', '>|', '&>', '&>>', '2>', '2>>', '<>', '>&']:
            for target in ['.git/config', '$HOME/.gitconfig', '${HOME}/.gitconfig',
                           '~/.spellbook/ENGINE/../catalog/guard.py']:
                with self.subTest(operator=operator, target=target):
                    self.assertEqual(run(self.tree, f'echo x {operator}{target}').returncode, 2)
        for command in ['tee out.txt', 'tee -a /tmp/x', 'dd if=.git/config of=out.txt',
                        'echo "a > .git/config"', 'cat < ~/.gitconfig']:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 0)

    def test_repository_symlinks_and_hooks_path(self):
        repo = self.tree / 'project'
        repo.mkdir()
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        (repo / 'alias').symlink_to(repo / '.git/hooks', target_is_directory=True)
        def invoke(command):
            return run_payload(self.tree, {'cwd': str(repo), 'tool_input': {'command': command}})
        self.assertEqual(invoke('echo x > alias/pre-push').returncode, 2)
        heredoc = invoke("cat > alias/pre-push <<'EOF'\nplain text\nEOF")
        self.assertEqual(heredoc.returncode, 2, heredoc.stderr)
        self.assertIn('protected', heredoc.stderr)
        self.assertEqual(invoke('cd .git/hooks && echo x > pre-push').returncode, 2)
        self.assertEqual(invoke('cd $UNKNOWN && echo x > file').returncode, 2)
        subprocess.run(['git', '-C', str(repo), 'config', 'core.hooksPath', 'custom-hooks'], check=True)
        self.assertEqual(invoke('echo x > custom-hooks/pre-push').returncode, 2)
        self.assertEqual(invoke('echo x > ordinary.txt').returncode, 0)
        (repo / 'global-alias').symlink_to(Path.home() / '.spellbook/engine', target_is_directory=True)
        self.assertEqual(invoke('echo x > global-alias/guard.py').returncode, 2)

    def test_file_heredocs_check_protected_targets(self):
        for operator in ('>', '>>'):
            for target in ('.git/hooks/pre-push', '.git/config', '~/.gitconfig',
                           '~/.spellbook/catalog/hooks/guards/git-hooks-guard.py'):
                with self.subTest(operator=operator, target=target):
                    command = f"cat {operator} {target} <<'EOF'\nplain text\nEOF"
                    result = run(self.tree, command)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn('protected', result.stderr)
                    self.assertNotIn('unsupported here-document', result.stderr)
        for target in ('/tmp/report.txt', 'out.txt'):
            result = run(self.tree, f"cat > {target} <<'EOF'\nplain text\nEOF")
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_security_review_mutations_and_unknown_writers(self):
        blocked = [
            'rm .git/hooks/pre-push', 'chmod -x .git/hooks/pre-push',
            'mv .git/hooks/pre-push /tmp/old', 'mv .git/hooks /tmp/hooks',
            'rm -rf .git/hooks', 'chown nobody .git/hooks/pre-push',
            'truncate -s 0 .git/hooks/pre-push', 'unlink .git/hooks/pre-push',
            'ln .git/config /tmp/c', 'cp -l .git/config /tmp/x',
            'cp --link .git/config /tmp/x', 'cp --li .git/config /tmp/x',
            'cp --target-dir=.git/hooks /tmp/x',
            'ln -s .git/config /tmp/c; echo x > /tmp/c',
            'cp -s .git/config /tmp/c; echo x > /tmp/c',
            "sed -i 's/a/b/' .git/config", "perl -pi -e 's/a/b/' .git/config",
            'curl -o .git/config https://example.com',
            'rsync /tmp/x .git/hooks/', 'tar -x -C .git/hooks -f /tmp/archive',
            'unzip archive.zip -d .git/hooks', 'unknown-tool .git/config',
            'less -Ro.git/config ordinary.txt', 'git diff --output=.git/config',
            'rg --pre=cat pattern .git/config',
            'unknown-tool --output=.git/config', 'curl -o.git/config https://example.com',
            "sed 'w /tmp/c' .git/config", "sed 'r /tmp/c' .git/config",
            "sed 's/a/b/e' .git/config", "sed -e 'e true' .git/config",
        ]
        for command in blocked:
            with self.subTest(command=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 2, result.stderr)
        allowed = ['cat', 'less', 'head', 'tail', 'grep pattern', 'rg pattern',
                   'wc', 'ls', 'stat', 'file', 'diff ordinary.txt',
                   'git show --', 'git log --', 'git diff --', 'git status --',
                   "sed -n '1,20p'", "sed 's/a/b/g'"]
        for command in allowed:
            with self.subTest(command=command):
                result = run(self.tree, command + ' .git/config')
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_dynamic_operands_of_unknown_readers_are_allowed(self):
        allowed = [
            'pdfinfo "$f"',
            "for f in book/kdp/*.pdf; do stat -f '%N | %z bytes' \"$f\"; done",
            'for f in book/kdp/*.pdf; do echo "--- $f"; pdfinfo "$f" | rg "^Title"; done',
            'magick identify ${IMAGE}',
        ]
        for command in allowed:
            with self.subTest(command=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 0, result.stderr)
        blocked = [
            'rm "$f"', 'chmod -x $HOOK', 'mv *.sh "$DEST"', 'cp a "$DEST"', 'tee "$f"',
            "sed -i 's/a/b/' \"$f\"", 'curl -o "$f" https://example.com', 'echo x > "$f"',
            'pdfinfo "$f" > .git/config', 'unknown-tool .git/config',
        ]
        for command in blocked:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)

    def test_security_review_directory_changes(self):
        repo = self.tree / 'directory-project'
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        home = self.tree / 'home'
        home.mkdir()
        (home / '.spellbook').symlink_to(self.tree, target_is_directory=True)
        for command in [
            'pushd .git/hooks && rm pre-push',
            'builtin cd .git/hooks && chmod -x pre-push',
            'cd .git/hooks; popd; rm pre-push',
            'CDPATH=/tmp; cd hooks; rm pre-push',
            'CDPATH=/tmp cd hooks; truncate -s 0 pre-push',
            'pushd $UNKNOWN; unlink pre-push',
            'env -C .git/hooks rm pre-push',
            '/usr/bin/env -C .git/hooks rm pre-push',
            'cd ~/.spellbook && rm engine/launcher.py',
            'cd ~/.spellbook && chmod -x engine/launcher.py',
            'cd ~/.spellbook && unknown-tool catalog/guard.py',
        ]:
            with self.subTest(command=command):
                payload = {'cwd': str(repo), 'tool_input': {'command': command}}
                result = subprocess.run([sys.executable, '-I', str(self.tree / 'catalog/hooks/guards/git-hooks-guard.py')],
                                        input=json.dumps(payload), text=True, capture_output=True,
                                        env={**os.environ, 'HOME': str(home)})
                self.assertEqual(result.returncode, 2, result.stderr)

    def test_security_review_hardlink_aliases(self):
        repo = self.tree / 'hardlink-project'
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        engine_file = self.tree / 'engine/guard.py'
        engine_file.write_text('fixture')
        hook = repo / '.git/hooks/pre-push'
        hook.write_text('fixture')
        for index, source in enumerate([repo / '.git/config', hook, engine_file]):
            alias = self.tree / f'alias-{index}'
            os.link(source, alias)
            for command in [f'echo x > {alias}', f'chmod -x {alias}', f'unknown-tool {alias}']:
                with self.subTest(command=command):
                    result = run_payload(self.tree, {'cwd': str(repo), 'tool_input': {'command': command}})
                    self.assertEqual(result.returncode, 2, result.stderr)

    def test_security_review_external_control_hardlinks(self):
        repo = self.tree / 'separate-project'
        gitdir = self.tree / 'admin-dir'
        subprocess.run(['git', 'init', '-q', '--separate-git-dir', str(gitdir), str(repo)], check=True)
        custom = self.tree / 'custom-hooks'
        custom.mkdir()
        hook = custom / 'pre-push'
        hook.write_text('fixture')
        subprocess.run(['git', '-C', str(repo), 'config', 'core.hooksPath', str(custom)], check=True)
        for index, source in enumerate([gitdir / 'config', hook]):
            alias = self.tree / f'external-alias-{index}'
            os.link(source, alias)
            result = run_payload(self.tree, {'cwd': str(repo), 'tool_input': {'command': f'echo x > {alias}'}})
            self.assertEqual(result.returncode, 2, result.stderr)

    def test_security_review_separate_gitdir_lookup_failure(self):
        repo = self.tree / 'broken-project'
        repo.mkdir()
        (repo / '.git').write_text('gitdir: /nonexistent/spellbook-test-gitdir')
        for command in ['rm hooks/pre-push', 'unknown-tool info/exclude',
                        'truncate -s 0 config', 'echo x > .git/hooks/pre-push']:
            with self.subTest(command=command):
                result = run_payload(self.tree, {'cwd': str(repo), 'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 2, result.stderr)

    def test_final_review_git_config_policy(self):
        keys = ['include.path', 'includeIf.gitdir:/tmp/repo/.path', 'init.templateDir']
        for key in keys:
            for scope in ['', '--global ', '--local ', '--system ', '--file /tmp/config ']:
                for action in ['', 'set ']:
                    with self.subTest(key=key, scope=scope, action=action):
                        self.assertEqual(run(self.tree, f'git config {scope}{action}{key} /tmp/unsafe').returncode, 2)
            for command in [f'git -c {key}=/tmp/unsafe status',
                            f'git -c{key}=/tmp/unsafe status',
                            f'git --config-env={key}=VALUE status',
                            f'git --config-env {key}=VALUE status',
                            f'git --namespace sandbox config {key} /tmp/unsafe',
                            f'git --attr-source HEAD config {key} /tmp/unsafe']:
                with self.subTest(command=command):
                    self.assertEqual(run(self.tree, command).returncode, 2)
            self.assertEqual(run(self.tree, f'git config --global --get {key}').returncode, 0)
            self.assertEqual(run(self.tree, f'git config get {key}').returncode, 0)
        for command in ['git config core.pager less', 'git config set alias.run status',
                        'git config --global remote.origin.url https://example.com/repo',
                        'git config --file /tmp/config user.name fixture',
                        'git config --local include.path /tmp/unsafe',
                        'git config --rename-section branch.main include',
                        'git config --remove-section remote.origin',
                        'git config --glob remote.origin.url https://example.com/repo',
                        'git config --fil=/tmp/config user.name fixture']:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)
        for command in ['git config user.name fixture', 'git config --global user.email fixture@example.com',
                        'git config --local branch.main.remote origin',
                        'git config remote.origin.url https://example.com/repo',
                        'git config --get include.path', 'git config include.path',
                        'git config core.pager', 'git config core.hooksPath',
                        'git config --list', 'git config get --all include.path',
                        'git -c user.name=fixture status', 'git --no-pager status']:
            with self.subTest(command=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_final_review_ancestors_and_git_roots(self):
        repo = self.tree / 'ancestor-project'
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        other = self.tree / 'other-project'
        subprocess.run(['git', 'init', '-q', str(other)], check=True)
        for command in [f'rm -rf {other}/.git', f'chmod -x {other}', 'rm -rf .git', 'mv .git /tmp/gd', 'rm -r .git/../.git',
                        'chmod -x .git', 'chown nobody .git', 'rm -rf ~/.spellbook',
                        'rm -rf ~/.config', 'mv ~/.config /tmp/config-backup',
                        'chmod -x ~/.config', 'chown nobody ~/.spellbook',
                        'git --git-dir=/tmp/other status', 'git --git-dir /tmp/other status',
                        'git --work-tree=/tmp/other status', 'git --work-tree /tmp/other status',
                        'GIT_DIR=/tmp/other git status', 'export GIT_WORK_TREE=/tmp/other']:
            with self.subTest(command=command):
                result = run_payload(self.tree, {'cwd': str(repo), 'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 2, result.stderr)
        for command in ['git --git-dir=.git status', 'git --work-tree=. status',
                        'cat .git/config', 'rm ordinary.txt', 'chmod -x ordinary.txt']:
            with self.subTest(command=command):
                result = run_payload(self.tree, {'cwd': str(repo), 'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_final_review_xargs_mutations(self):
        for command in ['rm', 'mv /tmp/source', 'chmod -x', 'chown nobody',
                        'truncate -s 0', 'unlink', 'cp /tmp/source', 'ln /tmp/source', 'tee']:
            for producer in ["printf '%s' .git/hooks/pre-push", 'cat targets.txt']:
                with self.subTest(command=command, producer=producer):
                    self.assertEqual(run(self.tree, producer + ' | xargs ' + command).returncode, 2)
        for command in ["printf '%s' .git | xargs rm -rf",
                        "printf '%s' ~/.config | xargs -I{} chmod -x {}",
                        "printf '%s' .git/config | xargs -I{} unlink {}",
                        "printf '%s' .git/hooks/pre-push | xargs sudo rm",
                        "printf '%s' .git/hooks/pre-push | xargs env rm"]:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)
        for command in ["printf '%s' /tmp/ordinary | xargs rm",
                        "printf '%s' out.txt | xargs -I{} unlink {}",
                        "printf '%s' out.txt | xargs -n1 cp /tmp/source"]:
            with self.subTest(command=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_ci_workflow_is_protected(self):
        for target in ['.github/workflows/secret-scan.yml', '.GITHUB/WORKFLOWS/secret-scan.yml',
                       '.github/workflows/../workflows/secret-scan.yml']:
            for command in [f'echo x > {target}', f'rm {target}', f'mv {target} /tmp/old',
                            f'chmod -x {target}']:
                with self.subTest(command=command):
                    result = run(self.tree, command)
                    self.assertEqual(result.returncode, 2, result.stderr)
        for command in ['rm -rf .github/workflows', 'mv .github /tmp/old',
                        'chmod -x .github', 'chown nobody .github/workflows',
                        'cp /tmp/secret-scan.yml .github/workflows',
                        'install /tmp/secret-scan.yml .github/workflows']:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)
        for command in ['cat .github/workflows/secret-scan.yml',
                        'echo x > .github/workflows/ordinary.yml']:
            self.assertEqual(run(self.tree, command).returncode, 0)

    def test_ci_skip_directives_are_versioned(self):
        tree = make_tree(None)
        self.addCleanup(shutil.rmtree, tree)
        directives = ['[skip ci]', '[ci skip]', '[no ci]', '[skip actions]', '[actions skip]',
                      'skip-checks: true', 'SKIP-CHECKS:true', '[SKIP CI]']
        for directive in directives:
            for prefix in ['git commit -m', 'git -C repo commit -m',
                           'gh pr create --body', 'gh pr edit --title',
                           'glab mr create --description', 'glab mr update --description',
                           'gh -R example/repo pr create --body',
                           'glab --repo example/repo mr update --description']:
                command = prefix + " 'subject\n\n" + directive + "'"
                with self.subTest(command=command):
                    result = run(tree, command)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn('workflow-skip', result.stderr)
        for command in ["git commit -m 'ordinary change'", "gh pr create --title 'ordinary change'",
                        "echo '[skip ci]'", "rg 'skip-checks: true' docs",
                        "git log --grep='git commit [skip ci]'",
                        "orca reply --body 'git commit -m [skip ci]'"]:
            with self.subTest(command=command):
                result = run(tree, command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_review_find_patterns_and_destructive_traversal(self):
        repo = self.tree / 'find-project'
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        def invoke(command):
            return run_payload(self.tree, {'cwd': str(repo), 'tool_input': {'command': command}})
        for predicate in ['-name', '-iname', '-path', '-ipath', '-regex', '-iregex']:
            command = f"find /tmp/ordinary {predicate} '*.pyc' -delete"
            result = invoke(command)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(invoke("find . -name '-delete' -print").returncode, 0)
        result = invoke("find . -name '*.pyc' -delete")
        self.assertEqual(result.returncode, 0, result.stderr)
        for command in ["find . -name pre-push -delete", "find . -name '*.pyc' -exec rm {} +",
                        "find . -name pre-push -execdir rm {} +",
                        r"find /tmp/ordinary -exec rm -- -name .git/config \;"]:
            with self.subTest(command=command):
                self.assertEqual(invoke(command).returncode, 2)

    def test_review_rsync_deletion_ancestors(self):
        repo = self.tree / 'rsync-project'
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        def invoke(command):
            return run_payload(self.tree, {'cwd': str(repo), 'tool_input': {'command': command}})
        for flag in ['--del', '--remove-sent-files', '--delete', '--delete-before', '--delete-after', '--delete-during',
                     '--delete-excluded', '--remove-source-files']:
            command = f'rsync -a {flag} /tmp/empty/ ./'
            result = invoke(command)
            self.assertEqual(result.returncode, 2, result.stderr)
        for command in ['rsync -a /tmp/empty/ ./', 'rsync -a --delete /tmp/empty/ /tmp/ordinary/',
                        'rsync -a --delete ./ /tmp/ordinary/']:
            result = invoke(command)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_review_revision_workflow_resets(self):
        repo = self.tree / 'revision-project'
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        workflow = repo / '.github/workflows/secret-scan.yml'
        workflow.parent.mkdir(parents=True)
        workflow.write_text('old workflow')
        (repo / 'ordinary.txt').write_text('ordinary')
        def git(*args):
            return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=fixture',
                                   '-c', 'user.email=fixture@example.com', *args], check=True,
                                  capture_output=True, text=True).stdout.strip()
        git('add', '.')
        git('commit', '-qm', 'old')
        old = git('rev-parse', 'HEAD')
        workflow.write_text('current workflow')
        git('commit', '-qam', 'current')
        for command in [f'git reset --hard {old}', f'git checkout {old} -- .',
                        f'git checkout {old} -- .github', f'git restore --source={old} .',
                        f'git restore -s {old} -- .github/workflows',
                        'git reset --hard nonexistent-revision']:
            with self.subTest(command=command):
                result = run_payload(self.tree, {'cwd': str(repo), 'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 2, result.stderr)
        for command in ['git checkout -- .', 'git reset --hard HEAD',
                        'git checkout HEAD -- .', 'git restore --source=HEAD .',
                        f'git checkout {old} -- ordinary.txt']:
            with self.subTest(command=command):
                result = run_payload(self.tree, {'cwd': str(repo), 'tool_input': {'command': command}})
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_review_xargs_nonliteral_input_sources(self):
        for command in ['xargs rm < files', 'xargs -a files rm', 'xargs --arg-file=files chmod -x',
                        'xargs --arg-file files cp /tmp/source', 'xargs -I{} unlink {} < files',
                        "echo ordinary | xargs -a files rm"]:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)
        for command in ['xargs -a files echo', "echo ordinary | xargs rm"]:
            result = run(self.tree, command)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_review_merge_message_skip_directives(self):
        for command in ["git merge -m '[skip ci]' branch", "git merge --message='[ci skip]' branch",
                        "git merge -F /tmp/'[no ci]' branch", "git revert -m 1 --message='[skip actions]' rev",
                        "git commit-tree -m '[skip ci]' HEAD", "git stash push -m '[ci skip]'"]:
            with self.subTest(command=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn('workflow-skip', result.stderr)
        message = self.tree / 'merge-message'
        message.write_text('merge subject\n\n[skip ci]')
        self.assertEqual(run(self.tree, f'git merge -F {message} branch').returncode, 2)

    def test_review_unsafe_protocol_overrides(self):
        for protocol in ('ext', 'fd'):
            key = f'protocol.{protocol}.allow'
            for command in [f'git -c {key}=always status', f'git -c{key}=always status',
                            f'VALUE=always git --config-env={key}=VALUE status',
                            f'VALUE=always git --config-env {key}=VALUE status',
                            f'git config {key} always', f'git config set {key} always']:
                with self.subTest(command=command):
                    self.assertEqual(run(self.tree, command).returncode, 2)
        self.assertEqual(run(self.tree, 'git -c protocol.file.allow=always status').returncode, 0)

    def test_review_commit_merge_tag_message_files(self):
        message = self.tree / 'message-file'
        for action in ('commit', 'merge', 'tag'):
            for option in ('-F ', '--file ', '--file=', '-F'):
                command = f'git {action} {option}{message}'
                message.write_text('plain message')
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 0, result.stderr)
                for directive in ('[skip ci]', '[ci skip]', '[no ci]', '[skip actions]', '[actions skip]', 'skip-checks: true'):
                    message.write_text('subject\n\n' + directive)
                    result = run(self.tree, command)
                    self.assertEqual(result.returncode, 2, result.stderr)
            for raw in ('-', str(self.tree / 'missing-message')):
                result = run(self.tree, f'git {action} -F {raw}')
                self.assertEqual(result.returncode, 2, result.stderr)
        message.write_text('plain message')
        self.assertEqual(run(self.tree, f'git commit -SABCDEF -F {message}').returncode, 0)
        message.chmod(0)
        self.addCleanup(message.chmod, 0o600)
        self.assertEqual(run(self.tree, f'git commit -F {message}').returncode, 2)
        self.assertEqual(run(self.tree, "git commit -m -F").returncode, 0)

    def test_low_review_index_and_read_tree_workflow_changes(self):
        repo = self.tree / 'index-project'
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        workflow = repo / '.github/workflows/secret-scan.yml'
        workflow.parent.mkdir(parents=True)
        workflow.write_text('old workflow')
        def git(*args):
            return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=fixture',
                                   '-c', 'user.email=fixture@example.com', *args], check=True,
                                  capture_output=True, text=True).stdout.strip()
        git('add', '.')
        git('commit', '-qm', 'old')
        old = git('rev-parse', 'HEAD')
        workflow.write_text('current workflow')
        git('commit', '-qam', 'current')
        def invoke(command):
            return run_payload(self.tree, {'cwd': str(repo), 'tool_input': {'command': command}})
        for command in [f'git read-tree -u --reset {old}', f'git read-tree -u -m HEAD {old}',
                        'git read-tree --reset -u missing-revision']:
            with self.subTest(command=command):
                result = invoke(command)
                self.assertEqual(result.returncode, 2, result.stderr)
        for command in ['git read-tree --reset -u HEAD', 'git read-tree -m -u HEAD HEAD',
                        'git checkout-index -f -- .github/workflows/secret-scan.yml']:
            result = invoke(command)
            self.assertEqual(result.returncode, 0, result.stderr)
        git('read-tree', old)   # Fixture-only index change; no worktree update.
        self.assertEqual(invoke('git checkout-index -f -- .github/workflows/secret-scan.yml').returncode, 2)
        for command in ['git checkout-index -a -f', 'git checkout-index -af']:
            result = invoke(command)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_recorded_commit_keeps_head_workflow(self):
        repo = self.tree / 'commit-project'
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        workflow = repo / '.github/workflows/secret-scan.yml'
        workflow.parent.mkdir(parents=True)
        workflow.write_text('old workflow')
        (repo / 'notes.txt').write_text('notes')
        def git(*args):
            return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=fixture',
                                   '-c', 'user.email=fixture@example.com', *args], check=True,
                                  capture_output=True, text=True).stdout.strip()
        git('add', '.')
        git('commit', '-qm', 'old')
        old = git('rev-parse', 'HEAD')
        workflow.write_text('current workflow')
        git('commit', '-qam', 'current')
        current = git('rev-parse', 'HEAD')
        empty_blob = git('hash-object', '-t', 'blob', '/dev/null')
        def invoke(command):
            return run_payload(self.tree, {'cwd': str(repo), 'tool_input': {'command': command}})
        for command in ['git commit -m plain', 'git commit -am plain', 'git merge --abort',
                        f'git update-index --cacheinfo 100644,{empty_blob},notes.txt']:
            with self.subTest(clean=command):
                result = invoke(command)
                self.assertEqual(result.returncode, 0, result.stderr)
        # Fixture-only index replacements; each route must be stopped at the recorded commit.
        routes = {
            'reset old': [('reset', '-q', old, '--', '.github/workflows/secret-scan.yml')],
            'reset --mixed old': [('reset', '-q', '--mixed', old), ('reset', '-q', '--soft', current)],
            'read-tree old': [('read-tree', old)],
            'read-tree old && checkout-index -a -f': [('read-tree', old), ('checkout-index', '-a', '-f')],
            'update-index --cacheinfo empty blob': [
                ('update-index', '--cacheinfo', f'100644,{empty_blob},.github/workflows/secret-scan.yml')],
        }
        for route, steps in routes.items():
            for step in steps:
                git(*step)
            for command in ['git commit -m plain', 'git commit -am plain', 'git merge other']:
                with self.subTest(route=route, command=command):
                    result = invoke(command)
                    self.assertEqual(result.returncode, 2, result.stderr)
            git('reset', '-q', '--hard', current)
        for command in [f'git update-index --cacheinfo 100644,{empty_blob},.github/workflows/secret-scan.yml',
                        f'git update-index --cacheinfo 100644 {empty_blob} .github/workflows/secret-scan.yml',
                        'git update-index --index-info', 'git read-tree -u --empty', 'git read-tree -mu --empty',
                        f'git read-tree {old} && git commit -m plain',
                        'GIT_INDEX_FILE=/tmp/other-index git commit -m plain']:
            with self.subTest(blocked=command):
                result = invoke(command)
                self.assertEqual(result.returncode, 2, result.stderr)

    def test_security_wrapped_git_commands(self):
        repo = self.tree / 'wrapped-project'
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        workflow = repo / '.github/workflows/secret-scan.yml'
        workflow.parent.mkdir(parents=True)
        workflow.write_text('old workflow')
        def git(*args):
            return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=fixture',
                                   '-c', 'user.email=fixture@example.com', *args], check=True,
                                  capture_output=True, text=True).stdout.strip()
        git('add', '.')
        git('commit', '-qm', 'old')
        old = git('rev-parse', 'HEAD')
        workflow.write_text('current workflow')
        git('commit', '-qam', 'current')
        def invoke(command):
            return run_payload(self.tree, {'cwd': str(repo), 'tool_input': {'command': command}})
        reset = f'git reset --hard {old}'
        for command in [f'setsid {reset}', f'caffeinate -i {reset}', f'script -q /dev/null {reset}',
                        f'flock /tmp/l {reset}', 'caffeinate git -c core.pager=/tmp/x log',
                        f'ionice -c 3 {reset}', f'taskset 1 {reset}', f'chronic -e {reset}', f'unbuffer -p {reset}',
                        f'watch -n 1 {reset}', f'doas -u root {reset}', f'mywrapper --flag {reset}',
                        'mywrapper bash -c true', "flock -c 'git status' /tmp/l", 'setsid --unknown git status',
                        'script -q .git/hooks/pre-push git status', 'flock .git/hooks/pre-push git status']:
            with self.subTest(command=command):
                self.assertEqual(invoke(command).returncode, 2)
        for command in ['setsid git status', 'caffeinate -dims git status', 'flock /tmp/l git status',
                        'script -q /dev/null git status', 'mywrapper git status', 'watch -n 1 git status']:
            with self.subTest(allowed=command):
                result = invoke(command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_cross_review_watch_shell_and_script_separator(self):
        for command in ["watch -n 1 'git -c include.path=/tmp/x status'", "watch 'rm -f .git/hooks/pre-push'",
                        "watch -n 1 'git status; rm -f .git/hooks/pre-push'",
                        'watch -x git -c include.path=/tmp/x status',
                        'script -q -- git -c include.path=/tmp/x status', 'script -- rm -f .git/hooks/pre-push']:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)
        for command in ['watch -n 1 git status', 'watch --exec git status', 'script -q -- git status']:
            with self.subTest(allowed=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_security_checkout_pathspec_file_and_trace_targets(self):
        for command in ['git checkout HEAD --pathspec-from-file=/tmp/list',
                        'git checkout HEAD --pathspec-from-file /tmp/list --pathspec-file-nul',
                        'git checkout --pathspec-file-nul HEAD', 'git restore --pathspec-file-nul --source=HEAD',
                        'GIT_TRACE=.git/hooks/pre-push git status', 'GIT_TRACE2_EVENT=.git/hooks/pre-push git status',
                        'export GIT_TRACE_PACKET=.git/hooks/pre-push', 'env GIT_TRACE2_PERF=.git/hooks/pre-push git log',
                        'GIT_TRACE=af_unix:stream:.git/hooks/pre-push git status',
                        'git -c trace2.eventTarget=.git/hooks/pre-push status',
                        'git -c trace2.normalTarget=.git/hooks/pre-push status',
                        'git --config-env=trace2.perfTarget=SAFE status']:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)
        for command in ['GIT_TRACE=1 git status', 'GIT_TRACE=true git status', 'GIT_TRACE2_PERF=2 git status',
                        'GIT_TRACE=/tmp/trace.log git status', "GIT_TRACE2_CONFIG_PARAMS='core.*' git status",
                        'git -c trace2.eventTarget=/tmp/events status', 'git -c trace2.eventTarget=0 status']:
            with self.subTest(allowed=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_cross_review_rsync_option_paths(self):
        options = ('log-file', 'backup-dir', 'temp-dir', 'partial-dir', 'compare-dest', 'copy-dest',
                   'link-dest', 'write-batch', 'only-write-batch', 'files-from')
        for option in options:
            for command in [f'rsync --delete --{option}=.git/hooks/pre-push /tmp/src/ /tmp/dest/',
                            f'rsync -a --{option} .git/hooks/pre-push /tmp/src/ /tmp/dest/']:
                with self.subTest(command=command):
                    self.assertEqual(run(self.tree, command).returncode, 2)
        for command in ['rsync -a -T .git/hooks /tmp/src/ /tmp/dest/', 'rsync -aT.git/hooks /tmp/src/ /tmp/dest/']:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)
        self.assertEqual(run(self.tree, 'rsync -a --log-file=/tmp/rsync.log /tmp/src/ /tmp/dest/').returncode, 0)
        # Relative backup, partial, temp and compare dirs resolve under the destination, following symlinks.
        (self.tree / 'docs').mkdir()
        (self.tree / 'out').mkdir()
        (self.tree / 'out' / 'link').symlink_to(self.tree / 'catalog', target_is_directory=True)
        def invoke(command):
            return run_payload(self.tree, {'cwd': str(self.tree), 'tool_input': {'command': command}})
        for option in ('backup-dir', 'partial-dir', 'temp-dir', 'compare-dest', 'copy-dest', 'link-dest'):
            for command in [f'rsync -a --{option}=../catalog/x /tmp/src/ docs/',
                            f'rsync -a --{option} link /tmp/src/ out/']:
                with self.subTest(command=command):
                    self.assertEqual(invoke(command).returncode, 2)
        for command in ['rsync -a -T link /tmp/src/ out/', 'rsync -a --backup-dir=x']:
            with self.subTest(command=command):
                self.assertEqual(invoke(command).returncode, 2)
        for command in ['rsync -a --backup-dir=backups /tmp/src/ docs/', 'rsync -a --backup-dir=../catalog /tmp/src/ host:dest/']:
            with self.subTest(allowed=command):
                result = invoke(command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_cross_review_program_running_git_config(self):
        keys = ('diff.external', 'diff.foo.command', 'diff.foo.textconv', 'merge.foo.driver', 'filter.foo.clean',
                'filter.foo.smudge', 'filter.foo.process', 'core.pager', 'pager.log', 'core.editor',
                'sequence.editor', 'core.sshCommand', 'core.fsmonitor', 'core.gitProxy', 'credential.helper',
                'gpg.program', 'gpg.ssh.program', 'uploadpack.packObjectsHook', 'hook.scan.command', 'hook.scan.event',
                'difftool.foo.cmd', 'mergetool.foo.cmd', 'browser.foo.cmd', 'browser.foo.path', 'man.foo.cmd',
                'sendemail.smtpServer')
        for key in keys:
            for command in [f'git -c {key}=/tmp/x status', f'git --config-env={key}=SAFE status']:
                with self.subTest(command=command):
                    self.assertEqual(run(self.tree, command).returncode, 2)
        for command in ["git -c alias.x='!true' x", 'git --config-env=alias.x=SAFE x',
                        "git -c submodule.lib.update='!/tmp/x' submodule update",
                        'git --config-env=submodule.lib.update=SAFE submodule update',
                        'git config --local remote.origin.uploadpack true', 'git config --local remote.origin.vcs x',
                        'git config hook.scan.command true', 'git config --global hook.scan.event pre-push',
                        'git config --local hook.scan.command true', 'git config --system hook.scan.command true']:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)
        for name in ('GIT_EXTERNAL_DIFF', 'GIT_PAGER', 'GIT_SSH', 'GIT_SSH_COMMAND', 'GIT_ASKPASS', 'GIT_PROXY_COMMAND'):
            for command in [f'{name}=/tmp/x git status', f'export {name}=/tmp/x', f'env {name}=/tmp/x git status']:
                with self.subTest(command=command):
                    self.assertEqual(run(self.tree, command).returncode, 2)
        for command in ['git -c alias.st=status st', 'git config --local remote.origin.url /tmp/x',
                        'git -c user.name=fixture status', 'git -c submodule.lib.update=rebase submodule update']:
            with self.subTest(allowed=command):
                self.assertEqual(run(self.tree, command).returncode, 0)

    def test_cross_review_wrapper_option_values(self):
        for command in ['/usr/bin/time -o .git/hooks/pre-push cat', 'time --output=.git/hooks/pre-push cat',
                        'time -o.git/hooks/pre-push cat', 'timeout -s KILL -k 1 5 git -c include.path=/tmp/x status',
                        'nice -n 5 git -c include.path=/tmp/x status', 'stdbuf -o L git -c include.path=/tmp/x status',
                        'env -u HOME -C /tmp git -c include.path=/tmp/x status',
                        "env -S 'git -c include.path=/tmp/x status'", 'time -x cat', 'timeout $T git status']:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)
        for command in ['/usr/bin/time -o /tmp/time.log cat /tmp/x', 'timeout -s KILL 5 git status',
                        'nice -n 5 git status', 'stdbuf -oL git status', "env -S 'git status'"]:
            with self.subTest(allowed=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_cross_review_checkout_pathspecs_protected(self):
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(self.tree)], check=True)
        (self.tree / 'notes.txt').write_text('notes')
        subprocess.run(['git', '-C', str(self.tree), '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.com',
                        'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.tree), '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.com',
                        'commit', '-qm', 'fixture'], check=True)
        def invoke(command):
            return run_payload(self.tree, {'cwd': str(self.tree), 'tool_input': {'command': command}})
        for command in ['git checkout HEAD -- catalog/hooks/guards/git-hooks-guard.py',
                        'git checkout HEAD catalog/hooks/guards/write-guard.py',
                        'git checkout -- engine/git-hooks/overlay-list.sh',
                        'git restore --source=HEAD catalog/hooks/guards/guard_common.py',
                        'git restore -s HEAD engine/git-hooks/overlay-list.sh',
                        'git checkout HEAD -- .git/hooks/pre-push', 'git checkout HEAD -- ":(top)catalog"',
                        'git restore --source=HEAD --pathspec-from-file=/tmp/list',
                        'git checkout -p catalog/hooks/guards/git-hooks-guard.py',
                        'git checkout --patch engine/git-hooks/overlay-list.sh',
                        'git checkout-index --prefix=catalog/hooks/guards/ -- notes.txt',
                        'git checkout-index --prefix .git/hooks/ -- notes.txt',
                        'git checkout-index -a --prefix=.git/', 'git checkout-index -a --prefix=catalog/',
                        'git checkout-index -a --prefix=out',
                        'git checkout -p HEAD', 'git checkout -p', 'git checkout --patch main',
                        'git checkout-index --prefix=/tmp/a/ --prefix=catalog/ -- notes.txt',
                        'git checkout-index --prefix /tmp/a/ --prefix=/tmp/b/ -a',
                        'git checkout-index --pre=catalog/ -- notes.txt']:
            with self.subTest(command=command):
                self.assertEqual(invoke(command).returncode, 2)
        for command in ['git checkout main', 'git checkout -b feature', 'git checkout -b feature main',
                        'git checkout HEAD -- notes.txt', 'git restore --source=HEAD notes.txt',
                        'git checkout -p notes.txt', 'git checkout-index -a -f',
                        'git checkout-index -a --prefix=/tmp/export/',
                        'git checkout-index --prefix=/tmp/export/ -- notes.txt']:
            with self.subTest(allowed=command):
                result = invoke(command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_low_review_protocol_environment(self):
        for name in ('GIT_ALLOW_PROTOCOL', 'GIT_PROTOCOL_FROM_USER'):
            for command in [f'{name}=ext git status', f'export {name}=ext', f'env {name}=ext git status']:
                with self.subTest(command=command):
                    self.assertEqual(run(self.tree, command).returncode, 2)

    def test_low_review_editor_supplied_messages(self):
        for action in ('commit', 'merge', 'tag'):
            for prefix in ('GIT_EDITOR=true ', 'EDITOR=true ', 'VISUAL=true ', 'env GIT_EDITOR=true '):
                with self.subTest(action=action, prefix=prefix):
                    self.assertEqual(run(self.tree, prefix + 'git ' + action).returncode, 2)
                    self.assertEqual(run(self.tree, prefix + 'git ' + action + ' -m plain').returncode, 0)
            for command in [f'git -c core.editor=true {action}', f'export GIT_EDITOR=true; git {action}']:
                with self.subTest(command=command):
                    self.assertEqual(run(self.tree, command).returncode, 2)
        self.assertEqual(run(self.tree, 'git -c core.editor=true commit -am plain').returncode, 2)   # Command-valued config.
        self.assertEqual(run(self.tree, 'GIT_EDITOR=true git status').returncode, 0)

    def test_hook_skips_and_denied_text_are_blocked(self):
        for command in BLOCKED:
            with self.subTest(command=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("git-hooks-guard", result.stderr)

    def test_scanner_controls_are_owner_only(self):
        commands = [
            # Legacy switch assignments stay blocked although the hook ignores them.
            'PRE_PUSH_CHECK=off git push',
            'export PRE_PUSH_CHECK=off',
            'git config --global pre-push.requireScanner false',
            'git config --global --unset pre-push.requireScanner',
            'git config --unset-all pre-push.origin.allowedEmail',
            'git config --add pre-push.allowedEmail somebody@example.com',
            'git config --replace-all pre-push.requireScanner false',
            'git config --remove-section pre-push',
            'git config --remove-section pre-push --global',
            'git config remove-section pre-push',
            'git config set pre-push.requireScanner false',
            'git config -f /tmp/config pre-push.requireScanner false',
            'git config --file=/tmp/config --unset pre-push.requireScanner',
            'git -c pre-push.requireScanner=false push',
            'git --config-env=pre-push.requireScanner=VALUE push',
            'GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=pre-push.requireScanner GIT_CONFIG_VALUE_0=false git push',
            'GIT_CONFIG_GLOBAL=/tmp/config git push',
            'GIT_CONFIG_SYSTEM=/tmp/config git push',
            'GIT_CONFIG_NOSYSTEM=1 git push',
            'rm ~/.spellbook/local/scripts/git-hooks/pre-push-scan',
            'rm -r ~/.spellbook/local/scripts/git-hooks',
            'cat /tmp/pre-push-scan',
        ]
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)

    def test_source_directory_shell_mutations(self):
        paths = ('~/.spellbook/local', '$HOME/.spellbook/local/',
                 '${HOME}/.SPELLBOOK/LOCAL/', '~/.spellbook/engine',
                 '~/.spellbook/catalog', '~/.spellbook', '~/.spellbook/local/scripts')
        for target in paths:
            for command in (f'mv {target} /tmp/old', f'rm -rf {target}',
                            f'cp -R /tmp/new {target}', f'chmod -R 777 {target}',
                            f'chown -R someone {target}', f'ln -sf /tmp/new {target}',
                            f'find {target} -delete', fr'find {target} -exec rm -rf {{}} \;'):
                with self.subTest(command=command):
                    self.assertEqual(run(self.tree, command).returncode, 2)
            for command in (f'ls {target}', f'cat {target}', f'grep text {target}',
                            f'cp -R {target} /tmp/copy'):
                with self.subTest(command=command):
                    self.assertEqual(run(self.tree, command).returncode, 0)
        for command in ('cp -R /tmp/new ~/.spellbook/local -f',
                        'cp -R -t ~/.spellbook/local /tmp/new',
                        'cp -R --target-directory=~/.spellbook/local /tmp/new'):
            self.assertEqual(run(self.tree, command).returncode, 2)
        for command in ('rm -rf ~/.spellbook/locality', 'find ~/.spellbook/local -print'):
            self.assertEqual(run(self.tree, command).returncode, 0)

    def test_config_editor_is_owner_only(self):
        for command in ('git config --edit', 'git config -e',
                        'git config --global --edit', 'git config -f /tmp/config -e'):
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)

    def test_scanner_paths_explain_automatic_hook(self):
        for command in ('rm -r ~/.spellbook/local/scripts/git-hooks',
                        'rm ~/.spellbook/local/scripts/git-hooks/pre-push-scan',
                        'cat /tmp/pre-push-scan'):
            with self.subTest(command=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 2)
                self.assertIn('the private push scanner is owner-only', result.stderr)
                self.assertIn('it runs automatically from the pre-push hook', result.stderr)
                self.assertNotIn('spellbook trust', result.stderr)
        result = run(self.tree, 'tee trusted-folders')
        self.assertEqual(result.returncode, 2)
        self.assertIn('run spellbook trust', result.stderr)
        self.assertEqual(run(self.tree, 'engine/git-hooks/pre-push origin unused').returncode, 0)

    def test_trust_control_reads_pass(self):
        for command in (
            'grep -n "x" ~/.spellbook/runtime/codex/personal/full/config.toml',
            'cat trusted-folders', 'cat folder-profiles',
            "cat > /tmp/report.txt <<'EOF'\ntrusted-folders\nEOF",
            'sed -n 16,51p ~/.spellbook/runtime/codex/personal/full/config.toml | cut -c1-400',
            'git config --file ~/.spellbook/runtime/codex/personal/full/config.toml --get codex_home',
            # Codex saves generated images in its runtime folder; a plain copy only reads the source.
            'cp ~/.spellbook/runtime/codex/work/full/generated_images/t/exec-1.png /tmp/sheet-0.png',
            'cp -p ~/.spellbook/runtime/codex/work/full/generated_images/t/exec-1.png /tmp/out/',
            'cp -s ~/.spellbook/runtime/codex/work/full/generated_images/t/exec-1.png /tmp/sheet-0.png',
            'cp /tmp/input ~/.spellbook/runtime/codex/work/full/',
            # Runtime state other than its control files is free to read with any command.
            'shasum -a 256 /tmp/x.png ~/.spellbook/runtime/codex/work/full/generated_images/t/exec-1.png',
            'find "$CODEX_HOME"/generated_images -type f -mtime -1 | tail -5',
            'cd ~/.spellbook/runtime/codex/work/full; f=$(grep -rl x sessions | head -1); echo "$f"',
        ):
            with self.subTest(command=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_trust_control_writes_stay_blocked(self):
        for command in (
            'grep x /tmp/input > ~/.spellbook/runtime/codex/personal/full/config.toml',
            'sed -i s/x/y/ ~/.spellbook/runtime/codex/personal/full/config.toml',
            'cp /tmp/input trusted-folders', 'tee folder-profiles',
            'git config --file ~/.spellbook/runtime/codex/personal/full/config.toml codex_home /tmp',
            'spellbook trust /tmp',
            'cp /tmp/input ~/.spellbook/runtime/codex/personal/full/config.toml',
            'cp --link ~/.spellbook/runtime/codex/work/full/auth.json /tmp/auth.json',
            # Into a directory: the written path is <directory>/<source name>.
            'cp -t ~/.spellbook/runtime/codex/work/full /tmp/config.toml',
            'cp /tmp/config.toml ~/.spellbook/runtime/codex/personal/full/',
            'cp /tmp/hooks.json ~/.spellbook/runtime/codex/personal/full',
            'mv /tmp/hooks.json ~/.spellbook/runtime/codex/personal/full',
            'install /tmp/hooks.json ~/.spellbook/runtime/codex/personal/full/',
            'ln /tmp/auth.json ~/.spellbook/runtime/codex/personal/full',
            'CODEX_HOME=/tmp/home codex exec hi', 'export CODEX_HOME=/tmp/home',
        ):
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)

    def test_protected_repository_git_reads_pass(self):
        for args in (
            'status', 'log -n 3', 'diff', 'show HEAD', 'ls-files', 'ls-tree HEAD',
            'rev-parse --show-toplevel', 'submodule status catalog/plugins/spells',
            'submodule summary catalog/plugins/spells', 'config --get core.hooksPath',
            'config --get-all pre-push.allowedEmail', 'config --get-regexp pre-push',
            'remote -v', 'branch --list', 'branch --list feature/*',
        ):
            for prefix in ('git -C ~/.spellbook ', 'git -C~/.spellbook '):
                with self.subTest(command=prefix + args):
                    result = run(self.tree, prefix + args)
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_protected_repository_git_writes_stay_blocked(self):
        for args in (
            'submodule update catalog/plugins/spells', 'submodule add /tmp/new catalog/plugins/spells',
            'config core.hooksPath /tmp/hooks', 'remote add upstream /tmp/repo',
            'branch new', 'branch --list --delete main', 'branch --list --force main',
            'diff --output ~/.spellbook/runtime/codex/personal/full/config.toml',
            'status > ~/.spellbook/runtime/codex/personal/full/config.toml',
            '-c core.hooksPath=/tmp/hooks status',
        ):
            with self.subTest(args=args):
                self.assertEqual(run(self.tree, 'git -C ~/.spellbook ' + args).returncode, 2)

    def test_cd_and_then_git_resolves_the_cd_target(self):
        repo = self.tree / 'cd-project'
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
        workflow = repo / '.github/workflows/secret-scan.yml'
        workflow.parent.mkdir(parents=True)
        workflow.write_text('workflow')
        def git(*args):
            subprocess.run(['git', '-C', str(repo), '-c', 'user.name=fixture',
                            '-c', 'user.email=fixture@example.com', *args], check=True, capture_output=True)
        git('add', '.')
        git('commit', '-qm', 'initial')
        worktree = self.tree / 'cd-worktree'
        git('worktree', 'add', '-q', '-b', 'feature', str(worktree))
        # The guard's own directory is not a repository, as when a session starts outside the worktree.
        outside = self.tree / 'outside'
        outside.mkdir()
        def invoke(command):
            return run_payload(self.tree, {'cwd': str(outside), 'tool_input': {'command': command}})
        for command in (f'cd {worktree} && git rebase main', f'cd {worktree} && git status && git rebase main',
                        f'cd {self.tree} && cd cd-worktree && git rebase main',
                        f'git -C {worktree} rebase main'):
            with self.subTest(command=command):
                result = invoke(command)
                self.assertEqual(result.returncode, 0, result.stderr)
        (worktree / '.github/workflows/secret-scan.yml').write_text('changed')
        git_in_worktree = ['git', '-C', str(worktree)]
        subprocess.run([*git_in_worktree, 'add', '.'], check=True)
        for command in (f'cd {worktree}; git rebase main', f'cd {worktree} || git rebase main',
                        f'cd {worktree} && git status; git rebase main', f'(cd {worktree}) && git rebase main',
                        f'cd {worktree} && git commit -m x', f'cd {worktree} && git commit -n -m x',
                        f'cd {worktree} && tee .git', f'cd {repo} && tee .git/hooks/pre-commit',
                        f'CDPATH={self.tree} cd {worktree} && git commit -m x',
                        f'cd {worktree} && cd "$OTHER" && git rebase main',
                        f'cd {worktree} && popd && git rebase main',
                        f'cd {outside} && (cd {worktree}) && git rebase main',
                        f"cd {worktree} && eval 'cd {outside}' && git rebase main"):
            with self.subTest(command=command):
                self.assertEqual(invoke(command).returncode, 2)

    def test_env_chdir_git_checkout_uses_effective_cwd(self):
        # env -C/--chdir must not leave Git pathspec policy on the caller's cwd (T42).
        repo = self.tree / 'env-chdir-project'
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        (repo / 'sub').mkdir()
        workflow = repo / '.github/workflows/secret-scan.yml'
        workflow.parent.mkdir(parents=True)
        workflow.write_text('old workflow')
        (repo / 'ordinary.txt').write_text('ordinary')
        def git(*args):
            return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=fixture',
                                   '-c', 'user.email=fixture@example.com', *args], check=True,
                                  capture_output=True, text=True).stdout.strip()
        git('add', '.')
        git('commit', '-qm', 'old')
        old = git('rev-parse', 'HEAD')
        workflow.write_text('current workflow')
        git('commit', '-qam', 'current')
        def invoke(command):
            return run_payload(self.tree, {'cwd': str(repo), 'tool_input': {'command': command}})
        for command in [
            f'env -C sub git checkout {old} -- ../.github/workflows/secret-scan.yml',
            f'env -C .github git checkout {old} -- workflows/secret-scan.yml',
            f'env --chdir=.github git checkout {old} -- workflows/secret-scan.yml',
            f'env --chdir .github git checkout {old} -- workflows/secret-scan.yml',
            f'env -C .github/workflows git checkout {old} -- secret-scan.yml',
            f'env -C "$OTHER" git checkout {old} -- .github/workflows/secret-scan.yml',
        ]:
            with self.subTest(command=command):
                result = invoke(command)
                self.assertEqual(result.returncode, 2, result.stderr)
        for command in [f'env -C sub git status', f'env -C .github git status',
                        f'env -C sub git checkout {old} -- ../ordinary.txt']:
            with self.subTest(allowed=command):
                result = invoke(command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_subdir_whole_tree_revision_ops_check_repo_root(self):
        # Pathspec '.' / reset --hard / read-tree -u cover the worktree from the repo root (T42b).
        repo = self.tree / 'subdir-whole-tree'
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        (repo / 'sub').mkdir()
        workflow = repo / '.github/workflows/secret-scan.yml'
        workflow.parent.mkdir(parents=True)
        workflow.write_text('old workflow')
        (repo / 'ordinary.txt').write_text('ordinary')
        def git(*args):
            return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=fixture',
                                   '-c', 'user.email=fixture@example.com', *args], check=True,
                                  capture_output=True, text=True).stdout.strip()
        git('add', '.')
        git('commit', '-qm', 'old')
        old = git('rev-parse', 'HEAD')
        workflow.write_text('current workflow')
        git('commit', '-qam', 'current')
        def invoke(command):
            return run_payload(self.tree, {'cwd': str(repo), 'tool_input': {'command': command}})
        for command in [
            f'env -C sub git reset --hard {old}',
            f'env -C sub git checkout {old} -- .',
            f'env -C sub git restore --source={old} -- .',
            f'env -C sub git read-tree -u {old}',
            f'git -C sub reset --hard {old}',
            f'cd sub && git reset --hard {old}',
            f'env -C sub git checkout {old} -- ../.github/workflows/secret-scan.yml',
        ]:
            with self.subTest(command=command):
                result = invoke(command)
                self.assertEqual(result.returncode, 2, result.stderr)
        for command in [f'env -C sub git status',
                        f'env -C sub git checkout {old} -- ../ordinary.txt']:
            with self.subTest(allowed=command):
                result = invoke(command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_orca_message_text_naming_hook_config_passes(self):
        for command in ("orca orchestration send --body 'the core.hooksPath setting stays unchanged'",
                        'orca orchestration reply --body "pre-push.requireScanner and core.hooksPath were read"',
                        "orca orchestration send --body 'ran git config --get core.hooksPath'"):
            with self.subTest(command=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 0, result.stderr)
        for command in ('orca x -c core.hooksPath=/tmp/hooks', 'orca x --config-env=core.hooksPath=H',
                        "orca orchestration send --body done; git config core.hooksPath /tmp/hooks",
                        'git -c core.hooksPath=/tmp/hooks commit -m x', 'git config core.hooksPath /tmp/hooks'):
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)

    def test_sed_cut_read_pipeline(self):
        result = run(self.tree, 'sed -n 16,51p /tmp/input | cut -c1-400')
        self.assertEqual(result.returncode, 0, result.stderr)
        for command in (
            'sed -i s/x/y/ ~/.spellbook/runtime/codex/personal/full/config.toml | cut -c1-400',
            'sed -n 16,51p /tmp/input | cut -c1-400 > ~/.spellbook/runtime/codex/personal/full/config.toml',
            'sed -n 16,51p /tmp/input | sh',
        ):
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)

    def test_scanner_config_reads_pass(self):
        for command in (
            'git config --get pre-push.requireScanner',
            'git config --global --get-all pre-push.allowedEmail',
            "git config --get-regexp 'pre-push.*'",
            'git config -f /tmp/config --get pre-push.requireScanner',
            'git config --file=/tmp/config get pre-push.requireScanner',
            'git config --list',
            'git config --get pre-push.requireScanner; git status',
        ):
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 0)
        self.assertEqual(run(self.tree, 'git config --get pre-push.requireScanner; '
                             'git config --unset pre-push.requireScanner').returncode, 2)

    def test_ordinary_commands_pass(self):
        for command in ALLOWED:
            with self.subTest(command=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_pipeline_substitutions_and_data_consumers(self):
        for command in ("ps -E -p $(pgrep -x Orca) | tr ' ' '\\n' | grep X",
                        'git log --format=%H | head -1 | xargs -I{} echo {}'):
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 0)
        for command in ('echo $(open -a Orca) | cat', 'x=$(pgrep Orca) | sh'):
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)

    def test_read_pipeline_and_file_heredoc_regressions(self):
        commands = [
            'sed -n 16,51p /tmp/notes.txt | cut -c1-400; grep -n "T27-A" /tmp/notes.txt | cut -c1-300',
            "cat > /tmp/report.txt <<'EOF'\nplain report\nEOF\norca orchestration task-update --note done",
            'cat /tmp/notes.txt | sed -n 1,20p | grep text | cut -c1-20 | head -5 | tail -2 | sort | wc -l',
            "cat >> '/tmp/report file.txt' <<'EOF'\nplain report\nEOF",
        ]
        for command in commands:
            with self.subTest(command=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_sed_pipeline_scripts_are_bounded(self):
        for script in ('-n 1,5p', "-e '1,5p'", "--expression='1,5p'"):
            result = run(self.tree, 'cat /tmp/notes.txt | sed ' + script)
            self.assertEqual(result.returncode, 0, result.stderr)
        for script in ('e', "'s/^//e'", "'w /tmp/x'", "'W /tmp/x'",
                       "'r /tmp/x'", "'R /tmp/x'", '-f script', '--file=script',
                       '-i 1,5p', '--in-place 1,5p', "-e 'e'",
                       "--expression='s/^//e'", '-e 1p -e e',
                       '1p -f script', '"$SCRIPT"', '*'):
            for producer in ('cat /tmp/notes.txt', "echo 'git status'"):
                with self.subTest(script=script, producer=producer):
                    result = run(self.tree, producer + ' | sed ' + script)
                    self.assertEqual(result.returncode, 2, result.stderr)

    def test_wrapped_pipeline_consumers(self):
        wrappers = ('env', 'env -i -u UNUSED LC_ALL=C', 'command -p',
                    'nice -n 5', 'nice --adjustment=5', 'nohup', 'time -p',
                    'time -f %E', 'stdbuf -o L', 'stdbuf --output=L',
                    'timeout -s TERM -k 1 5', 'env LC_ALL=C nice -n 5')
        for wrapper in wrappers:
            for producer in ('cat x', "echo 'git status'"):
                for script in ('e', 'w /tmp/y'):
                    command = producer + ' | ' + wrapper + ' sed ' + script
                    with self.subTest(command=command):
                        self.assertEqual(run(self.tree, command).returncode, 2)
            for consumer in ('sed -n 1p', 'cut -c1-20'):
                command = 'cat x | ' + wrapper + ' ' + consumer
                with self.subTest(command=command):
                    result = run(self.tree, command)
                    self.assertEqual(result.returncode, 0, result.stderr)
        for command in ('cat x | env sed e', 'cat x | nice sed w /tmp/y'):
            self.assertEqual(run(self.tree, command).returncode, 2)
        result = run(self.tree, 'cat x | env LC_ALL=C sed -n 1p')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_ambiguous_execution_stays_closed(self):
        commands = ['cat /tmp/notes.txt | sh', 'cat /tmp/notes.txt | xargs',
                    '$(cat /tmp/notes.txt)',
                    "cat > trusted-folders <<'EOF'\nplain text\nEOF"]
        for consumer in ('sh', 'bash', 'zsh', 'python', 'node', 'eval'):
            commands.append(consumer + " > /tmp/report.txt <<'EOF'\nplain text\nEOF")
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)

    def test_safe_heredoc_arguments(self):
        for delimiter in ("'EOF'", '"EOF"', 'EOF'):
            payload = {"tool_name": "Bash", "tool_input": {
                "command": 'git commit -m "$(cat <<{}\nplain message\nEOF\n)"'.format(delimiter)}}
            self.assertEqual(run_payload(self.tree, payload).returncode, 0)
        self.assertEqual(run(self.tree, 'cat <<EOF\n$(printf safe)\nEOF').returncode, 0)
        command = "git commit -m \"$(cat <<'EOF'\n$(open -a Orca) and `killall Orca`\nEOF\n)\""
        self.assertEqual(run(self.tree, command).returncode, 0)

    def test_unsafe_heredocs_fail_closed(self):
        cases = [
            "cat <<EOF\n$(open -a Orca)\nEOF",
            "cat <<EOF\n'$(open -a Orca)'\nEOF",
            "cat <<'EOF' | sh\nkillall Orca\nEOF",
            "sh <<'EOF'\nkillall Orca\nEOF",
            "unknown <<'EOF'\nkillall Orca\nEOF",
            "cat <<-'EOF'\n\tmessage\n EOF",
            "cat <<'EOF' <<'END'\nx\nEOF\ny\nEND",
            "cat <<'EOF'\nmissing terminator",
            "cat <<'EOF'\n'EOF'\nEOF",
            "$(cat <<'EOF'\nopen -a Orca\nEOF\n)",
        ]
        for consumer in ('bash', 'zsh', 'dash', 'ksh', 'eval', 'source', '.', 'xargs', 'env',
                         'python -', 'perl', 'ruby', 'node -', 'osascript'):
            cases.append(consumer + " <<'EOF'\nkillall Orca\nEOF")
        for prefix in ('X=value ', 'env ', 'bash -c ', 'unknown '):
            cases.append(prefix + "\"$(cat <<'EOF'\nopen -a Orca\nEOF\n)\"")
        for payload in ('`killall Orca`', '$(echo $(open -a Orca))', '${x:-$(open -a Orca)}'):
            cases.append('cat <<EOF\n' + payload + '\nEOF')
        for command in cases:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)
        for text in ('Generated with Some Agent', 'trusted-folders', 'git config core.hooksPath /tmp'):
            payload = {"tool_name": "Bash", "tool_input": {
                "command": "git commit -m \"$(cat <<'EOF'\n{}\nEOF\n)\"".format(text)}}
            self.assertEqual(run_payload(self.tree, payload).returncode, 2)

    def test_literal_execution_channels(self):
        cases = ["echo 'open -a Orca' | (sh)", "echo 'open -a Orca' > >(sh)", "echo 'open -a Orca' | sh", 'echo "open -a Orca" | bash',
                 "echo 'git commit -n -m x' | bash",
                 "printf '%s' \"$(cat <<'EOF'\nopen -a Orca\nEOF\n)\" | bash",
                 "echo '$payload' | sh", 'echo "$payload" | sh',
                 "gh alias set --shell restart 'open -a Orca'"]
        for consumer in ('zsh', 'dash', 'ksh', 'eval', 'source', 'xargs', 'env',
                         'python', 'perl', 'ruby', 'node', 'osascript', 'unknown'):
            cases.append("echo 'open -a Orca' | " + consumer)
        for command in cases:
            with self.subTest(command=command):
                self.assertEqual(run(self.tree, command).returncode, 2)
        for command in ("echo 'git status' | sh", "printf '%s' 'git status' | bash",
                        'false || true', 'true && true'):
            self.assertEqual(run(self.tree, command).returncode, 0)
        self.assertEqual(run(self.tree, 'git -c user.name=x commit -m plain').returncode, 0)

    def test_command_config_values(self):
        keys = ('alias.run', 'core.sshCommand', 'core.fsmonitor', 'core.pager',
                'core.editor', 'core.askPass', 'sequence.editor', 'credential.helper', 'gpg.program',
                'diff.foo.textconv', 'diff.foo.command', 'filter.foo.clean',
                'filter.foo.smudge', 'filter.foo.process', 'merge.foo.driver',
                'remote.foo.uploadpack', 'remote.foo.receivepack')
        for key in keys:
            value = '!open -a Orca' if key.startswith('alias.') else 'open -a Orca'
            cases = [f"git -c {key}='{value}' status",
                     f"git --config-env={key}=PAYLOAD status"]
            for action in ('', 'set ', 'add ', '--replace-all ', '--add '):
                cases.append(f"git config {action}{key} '{value}'")
            cases.append(f"git config {key} \"$(cat <<'EOF'\n{value}\nEOF\n)\"")
            for command in cases:
                with self.subTest(command=command):
                    self.assertEqual(run(self.tree, command).returncode, 2)

    def test_command_environment_values(self):
        names = ('GIT_SSH_COMMAND', 'GIT_SSH', 'GIT_PAGER', 'PAGER',
                 'GIT_EDITOR', 'GIT_SEQUENCE_EDITOR', 'VISUAL', 'EDITOR',
                 'GIT_ASKPASS', 'SSH_ASKPASS', 'GIT_EXTERNAL_DIFF')
        for name in names:
            for command in (f"{name}='open -a Orca' git log",
                            f"env {name}='open -a Orca' git log",
                            f"export {name}='open -a Orca'; git log"):
                with self.subTest(command=command):
                    self.assertEqual(run(self.tree, command).returncode, 2)
        for value in ('cat', 'less', 'more', 'true', 'less -R', 'delta', '/tmp/x', '/usr/bin/less'):
            # Only bare cat, less, more or true pass as GIT_PAGER or -c core.pager; plain PAGER keeps value scanning.
            expected = 0 if value in ('cat', 'less', 'more', 'true') else 2
            for command in (f"git -c core.pager='{value}' log", f"GIT_PAGER='{value}' git log"):
                with self.subTest(command=command):
                    result = run(self.tree, command)
                    self.assertEqual(result.returncode, expected, result.stderr)
                    if expected:
                        self.assertIn('use git --no-pager', result.stderr)
        for value in ('less', 'less -R', 'delta'):
            with self.subTest(pager=value):
                self.assertEqual(run(self.tree, f"env PAGER='{value}' git log").returncode, 0)
        self.assertEqual(run(self.tree, "git config core.pager less").returncode, 2)
        for payload in ('git commit -n -m x', 'spellbook trust /tmp',
                        'git config core.hooksPath /tmp'):
            self.assertEqual(run(self.tree, f"GIT_EDITOR='{payload}' git commit").returncode, 2)
        for value in ('less -R', 'open -a Orca'):
            self.assertEqual(run(self.tree, f"PAYLOAD='{value}' git --config-env=core.pager=PAYLOAD log").returncode, 2)
        command = "git -c core.pager=\"$(cat <<'EOF'\nless -R\nEOF\n)\" log"
        self.assertEqual(run(self.tree, command).returncode, 2)
        self.assertEqual(run(self.tree, "PAGER='open -a Orca' unrelated").returncode, 0)
        self.assertEqual(run(self.tree, "git -c core.pager='$UNKNOWN' log").returncode, 2)

    def test_without_an_overlay_list_message_text_is_not_checked(self):
        tree = make_tree(None)
        self.addCleanup(shutil.rmtree, tree)
        self.assertEqual(run(tree, 'git commit -m "Generated with Some Agent"').returncode, 0)
        self.assertEqual(run(tree, "git commit --no-verify -m x").returncode, 2)

    def test_an_invalid_overlay_pattern_blocks(self):
        tree = make_tree("broken(\n")
        self.addCleanup(shutil.rmtree, tree)
        result = run(tree, "git commit -m x")
        self.assertEqual(result.returncode, 2)
        self.assertIn("failed", result.stderr)

    def test_handoff_launcher_runs_but_protected_writes_stay_blocked(self):
        scripts = self.tree / "catalog/plugins/spells/plugins/spell/skills/handoff/scripts"
        scripts.mkdir(parents=True)
        launcher = scripts / "continue.sh"
        launcher.write_text("fixture")
        (scripts / "other.sh").write_text("fixture")
        project = self.tree / "project"
        project.mkdir()
        for command in (f"bash {launcher} codex demo-task {project}",
                        f"bash {launcher} --fresh claude {project}",
                        f"bash {launcher} --account work codex demo-task {project}"):
            with self.subTest(command=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 0, result.stderr)
        guard = self.tree / "catalog/hooks/guards/guard_common.py"
        for command in (f"bash {scripts / 'other.sh'} codex demo-task {project}",
                        f"bash {self.tree / 'catalog/other.sh'} codex demo-task {project}",
                        f"sh {launcher} codex demo-task {project}",
                        f"bash -x {launcher} codex demo-task {project}",
                        f"cd {self.tree} && bash {launcher.relative_to(self.tree)} codex demo-task {project}",
                        f"bash {launcher} codex demo-task {self.tree / 'catalog'}",
                        f"bash {launcher} codex demo-task {project} > {guard}",
                        f"bash -c 'echo x > {guard}'",
                        f"bash -c 'bash {launcher} codex demo-task {project} > {guard}'",
                        f"echo x > {launcher}",
                        f"cp /tmp/x {launcher}"):
            with self.subTest(command=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("protected", result.stderr)

    def test_rendered_handoff_launchers_run(self):
        plugin = self.tree / "catalog/plugins/spells/build"
        project = self.tree / "project"
        project.mkdir()
        for skill in ("claude/spell/skills/handoff", "codex/spell/skills/spell-handoff"):
            scripts = plugin / skill / "scripts"
            scripts.mkdir(parents=True)
            launcher = scripts / "continue.sh"
            launcher.write_text("fixture")
            (scripts / "other.sh").write_text("fixture")
            with self.subTest(launcher=skill):
                result = run(self.tree, f"bash {launcher} claude demo-task {project}")
                self.assertEqual(result.returncode, 0, result.stderr)
                result = run(self.tree, f"bash {scripts / 'other.sh'} claude demo-task {project}")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("protected", result.stderr)

    def test_pwd_operand_resolves_to_the_session_directory(self):
        scripts = self.tree / "catalog/plugins/spells/build/claude/spell/skills/handoff/scripts"
        scripts.mkdir(parents=True)
        launcher = scripts / "continue.sh"
        launcher.write_text("fixture")
        project = self.tree / "project"
        project.mkdir()
        guards = self.tree / "catalog/hooks/guards"

        def run_in(cwd, command):
            return run_payload(self.tree, {"tool_name": "Bash", "cwd": str(cwd), "tool_input": {"command": command}})

        for command in (f'bash {launcher} claude demo-task "$PWD"',
                        f'bash {launcher} claude demo-task "${{PWD}}"',
                        'echo x > "$PWD/notes.txt"'):
            with self.subTest(command=command):
                result = run_in(project, command)
                self.assertEqual(result.returncode, 0, result.stderr)
        for cwd, command in ((guards, 'echo x > "$PWD/guard_common.py"'),
                             (guards, f'bash {launcher} claude demo-task "$PWD"'),
                             (project, f'cd {guards} && echo x > "$PWD/guard_common.py"'),
                             (project, f'PWD={guards} echo x > "$PWD/guard_common.py"'),
                             (project, f'export PWD={guards}; echo x > "$PWD/guard_common.py"'),
                             (project, f'cd "$X" && echo x > "$PWD/notes.txt"'),
                             (project, 'echo x > "$OLDPWD/notes.txt"'),
                             (project, 'echo x > "${PWD:-/tmp}/notes.txt"')):
            with self.subTest(cwd=cwd, command=command):
                result = run_in(cwd, command)
                self.assertEqual(result.returncode, 2, result.stderr)

    def test_substitution_after_quoted_separator_is_parsed(self):
        result = run(self.tree, 'echo "a: $(grep -c x "$f") b; c: $(grep -c y "$f")"')
        self.assertEqual(result.returncode, 0, result.stderr)
        result = run(self.tree, 'for f in a b; do echo "$f; $(wc -l "$f")"; done')
        self.assertNotIn("failed (", result.stderr)

    def test_clone_remote_source_is_not_a_write_destination(self):
        for command in ("git clone --depth=1 https://github.com/example/game-studio.git /tmp/game-studio-source",
                        "git clone git@example.com:example/game-studio.git /tmp/game-studio-source",
                        "git clone -b main ssh://git@example.com/game.git /tmp/game-source"):
            with self.subTest(command=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 0, result.stderr)
        for command in (f"git clone https://github.com/example/game.git {self.tree / 'catalog'}",
                        "git clone https://github.com/example/game.git game.git",
                        f"git clone --separate-git-dir https://x/.git https://github.com/example/game.git /tmp/game-source",
                        f"cp /tmp/x https://example.com/.git"):
            with self.subTest(command=command):
                result = run(self.tree, command)
                self.assertEqual(result.returncode, 2, result.stderr)

    def test_unreadable_input_blocks(self):
        hook = self.tree / "catalog" / "hooks" / "guards" / "git-hooks-guard.py"
        result = subprocess.run([sys.executable, "-I", str(hook)], input="not json", capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
