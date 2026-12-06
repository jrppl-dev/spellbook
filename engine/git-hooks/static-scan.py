"""Scan only pushed history, without trusting working tree files or tool config."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def run(args, **kwargs):
    if args[0] == 'git':
        args = ['git', '--literal-pathspecs', *args[1:]]
        env = dict(kwargs.pop('env', os.environ))
        for key in ('GIT_GLOB_PATHSPECS', 'GIT_NOGLOB_PATHSPECS', 'GIT_ICASE_PATHSPECS'):
            env.pop(key, None)
        kwargs['env'] = env
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, **kwargs).stdout


def terminal_path(path):
    """Keep locations readable while escaping terminal control characters."""
    return ''.join(f'\\x{ord(char):02x}' if ord(char) < 32 or 127 <= ord(char) <= 159
                   else char for char in str(path))


def main():
    hooks = Path(__file__).resolve().parent
    required, remote = sys.argv[1:3]
    refs = sys.stdin.buffer.read()
    revisions = run([str(hooks / 'push-revisions.sh'), remote], input=refs).decode().splitlines()
    commits = set()
    ranges = []
    for line in revisions:
        _, *revision = line.split()
        commits.update(run(['git', 'rev-list', *revision]).decode().splitlines())
        ranges.append(revision)
    if not commits:
        print('static-scan: no pushed commits; skipped', file=sys.stderr)
        return 0
    missing = [tool for tool in ('gitleaks', 'semgrep') if not shutil.which(tool)]
    if missing:
        print('static-scan: missing ' + ', '.join(missing) + ('; push blocked' if required == 'true' else '; skipped'), file=sys.stderr)
        return 1 if required == 'true' else 0
    with tempfile.TemporaryDirectory(prefix='spellbook-scan-') as tmp:
        root = Path(tmp)
        # Explicit empty config prevents repository configuration from disabling detectors.
        config = root / 'gitleaks.toml'
        config.write_text('[extend]\nuseDefault = true\n')
        # Gitleaks also reads <source>/.gitleaksignore even with an explicit flag.
        # A private Git view exposes the same objects without repository suppressions.
        git_dir = run(['git', 'rev-parse', '--absolute-git-dir']).decode().strip()
        git_view = root / 'git-view'
        git_view.mkdir()
        (git_view / '.git').write_text('gitdir: ' + git_dir + '\n')
        git_env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        ignore = root / '.gitleaksignore'
        ignore.touch()
        for index, revision in enumerate(ranges):
            report_path = root / f'gitleaks-{index}.json'
            result = subprocess.run(
                ['gitleaks', 'git', '--redact', '--no-banner', '--ignore-gitleaks-allow',
                 '--gitleaks-ignore-path', str(ignore), '--config', str(config),
                 '--report-format', 'json', '--report-path', str(report_path),
                 '--log-opts=' + ' '.join(['--text', '--no-textconv', '--no-ext-diff',
                                          '--diff-merges=first-parent', *revision]), str(git_view)],
                cwd=git_view, env=git_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if result.returncode == 1:
                findings = json.loads(report_path.read_text())
                if not findings:
                    raise RuntimeError('gitleaks failed without findings')
                for finding in findings:
                    print(f'static-scan: ERROR {finding["RuleID"]} '
                          f'{finding["Commit"]}:{terminal_path(finding["File"])}:{finding["StartLine"]}', file=sys.stderr)
                return 1
            if result.returncode:
                raise RuntimeError('gitleaks failed')
        for commit in sorted(commits):
            names = run(['git', 'diff-tree', '--root', '-m', '-r', '--no-commit-id',
                         '--name-only', '-z', '--diff-filter=ACMR', commit]).split(b'\0')
            snapshot = root / commit
            snapshot.mkdir()
            # An explicit empty ignore overrides Semgrep's default exclusions.
            (snapshot / '.semgrepignore').touch()
            targets = 0
            original_paths = {}
            for name in set(names) - {b''}:
                # Gitlinks and symlinks must never be followed outside the snapshot.
                entry = run(['git', 'ls-tree', commit, '--', os.fsdecode(name)])
                if not entry.startswith((b'100644 ', b'100755 ')):
                    continue
                original = Path(os.fsdecode(name))
                # Neutralize config-like names, preserving extensions. Escape existing
                # underscores too, so ordinary names cannot collide with renamed ones.
                relative = Path(*(('_' + part[1:]) if part.startswith('.semgrep')
                                  else ('_' + part) if part.startswith('_') else part
                                  for part in original.parts))
                original_paths[relative] = original
                path = snapshot / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(run(['git', 'show', commit + ':' + os.fsdecode(name)]))
                targets += 1
            if not targets:
                continue
            env = dict(os.environ, SEMGREP_SEND_METRICS='off', SEMGREP_ENABLE_VERSION_CHECK='0')
            raw = run(['semgrep', 'scan', '--config', str(hooks / 'semgrep'), '--json',
                       '--metrics=off', '--disable-version-check', '--no-git-ignore',
                       '--no-rewrite-rule-ids', '--disable-nosem', '--max-target-bytes=0',
                       '--verbose', '--project-root', str(snapshot), str(snapshot)], env=env, stderr=subprocess.PIPE)
            report = json.loads(raw)
            if report.get('errors') or report.get('paths', {}).get('skipped'):
                raise RuntimeError('semgrep could not scan all changed files')
            blocked = False
            for finding in report['results']:
                severity = finding['extra']['severity']
                # Print locations and rule IDs only, never matched source or tool output.
                relative = original_paths[Path(finding['path']).relative_to(snapshot)]
                print(f'static-scan: {severity} {finding["check_id"]} {commit[:12]}:{terminal_path(relative)}:{finding["start"]["line"]}', file=sys.stderr)
                blocked |= severity == 'ERROR'
            if blocked:
                return 1
    print('static-scan: pushed history passed', file=sys.stderr)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError):
        print('static-scan: tool failure, finding, or unreadable range; push blocked', file=sys.stderr)
        sys.exit(1)
