#!/usr/bin/env python3
"""PreToolUse (Bash) guard: block commands that skip or switch off git hooks and harness guards, and commit or PR text the
machine overlay forbids.

policy-guards.md (Commits) forbids skipping hooks. Blocked: `--no-verify` and its unambiguous abbreviations, `-n` in a
`git commit` short-option cluster, any change of `core.hooksPath` (`git config`, `git -c`), git configuration injected through
GIT_CONFIG_* variables, writes to pre-push configuration, scanner paths, and setting the PRE_PUSH_CHECK or SELF_REVIEW_GUARD switches. When the overlay has
local/commit-message-deny (extended regexes, one per line), `git commit`, `git notes` and PR or merge request create/edit
commands whose text matches one are blocked too; the commit-msg git hook checks the same list for messages given in files.

Shell write destinations are checked against write-guard policy; unresolved dynamic destinations fail closed.
It reads text, it does not run a shell: scripts and interpreter one-liners (python3 -c, node -e)
can hide file writes that this guard cannot discover, and commit text
that merely mentions a blocked flag is blocked (write such messages to a file and use -F). Exit 2 blocks the call; unreadable
input or a fault in this hook blocks too (guard_common.run_guard).
Standalone script execution, such as `sed e file`, `sh file`, and interpreter one-liners, remains outside this text guard's
coverage; pipeline consumers are checked separately, including leading command wrappers.

See the [guards threat model](../../../docs/guards-threat-model.md) for accepted residual classes and the review rule.
"""
import errno
import os
import importlib.util
from functools import lru_cache
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))   # guard_common sits beside this hook
try:
    import guard_common
    from guard_common import normalized, run_guard
except Exception:
    print("guard startup failed; command blocked", file=sys.stderr)
    sys.exit(2)

OVERLAY_LIST = Path(__file__).resolve().parents[3] / "engine" / "git-hooks" / "overlay-list.sh"
NO_VERIFY = re.compile(r"(?<![\w-])--no-veri(?:f|fy)?(?![\w-])", re.I)   # --no-ver is ambiguous with --no-verbose
PROTECTED_CONFIG = re.compile(r"hookspath|pre-push(?:\.|(?=\s|$))", re.I)
# Shell assignments only (start of a word, as in `X=1 cmd`, `export X=1`, `env X=1`); a quoted name is not an assignment.
GIT_CONFIG_ENV = re.compile(r"(?:^|[\s;&|(])GIT_CONFIG(?:_[A-Za-z0-9_]+)?=")
SWITCH = re.compile(r"(?:^|[\s;&|(])(PRE_PUSH_CHECK|SECURITY_SCAN|SELF_REVIEW_GUARD)=")
OWNER_CHANGE = {'trust', 'untrust', 'use', 'save', 'orca', 'vendor', 'add-tool'}
ORCA_NAME = re.compile(r"(?<![\w.-])orca(?:\.app)?(?![\w.-])|com\.stablyai\.orca")
ORCA_PROCESS = {"open", "kill", "pkill", "killall", "osascript", "launchctl", "lsappinfo"}
MESSAGE_COMMAND = re.compile(
    r"(?<![\w-])(?:git\b.*?\b(?:commit|notes|tag)|gh\s+pr\s+(?:create|edit)|glab\s+mr\s+(?:create|update))(?![\w-])", re.I | re.S
)
# Versioned CI policy must work even without a private commit-message-deny overlay.
CI_SKIP = re.compile(
    r"\[(?:skip ci|ci skip|no ci|skip actions|actions skip)\]|(?<![\w-])skip-checks:[ \t]*true(?![\w-])", re.I
)
SHORT_CLUSTER = re.compile(r"^-[A-Za-z]+$")
INDEX_SOURCE = object()   # Workflow comparison source: the index rather than a revision.
WORKFLOW_PATH = '.github/workflows/secret-scan.yml'
RECORDING_ACTIONS = {'commit', 'merge', 'cherry-pick', 'revert', 'rebase', 'am'}
INDEX_REPLACING_ACTIONS = {'reset', 'read-tree', 'update-index', 'checkout-index'}
RSYNC_PATH_OPTIONS = {'--log-file', '--backup-dir', '--temp-dir', '--partial-dir', '--compare-dest', '--copy-dest',
                      '--link-dest', '--write-batch', '--only-write-batch', '--read-batch', '--files-from',
                      '--exclude-from', '--include-from', '--password-file'}
RSYNC_DESTINATION_RELATIVE = {'--backup-dir', '--partial-dir', '--temp-dir', '-T', '--compare-dest', '--copy-dest',
                              '--link-dest'}
VALUE_OPTIONS = set("mFcCt")   # commit short options whose value is the rest of the cluster or the next word
LONG_VALUE_OPTIONS = {
    "--message", "--file", "--template", "--reuse-message", "--reedit-message", "--author", "--date", "--cleanup",
    "--fixup", "--squash", "--trailer", "--pathspec-from-file",
}
OPERATORS = {";", "&&", "||", "|", "&", "\n", "(", ")"}


def tokens(command: str) -> list[str]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:   # unbalanced quotes: fall back to the quote-stripped words
        return normalized(command).split()


def commit_skips_hooks(command: str) -> bool:
    """`git ... commit ... -n` (or a cluster such as -an) in the same simple command."""
    in_git, in_commit, value_next = False, False, False
    for token in tokens(command):
        if token in OPERATORS or set(token) <= set(";&|()"):
            in_git = in_commit = value_next = False
        elif value_next:   # the argument of -m, -F, --author ... is text, not an option
            value_next = False
        elif token == "git" or token.endswith("/git"):
            in_git, in_commit = True, False
        elif in_git and not in_commit and token == "commit":
            in_commit = True
        elif in_commit and token in LONG_VALUE_OPTIONS:
            value_next = True
        elif in_commit and SHORT_CLUSTER.match(token):
            for index, letter in enumerate(token[1:], start=1):
                if letter == "n":
                    return True
                if letter in VALUE_OPTIONS:
                    value_next = index == len(token) - 1   # `-am` takes the next word; `-mtext` holds it
                    break
    return False


PROTECTED_GIT_KEY = re.compile(r'^(?:core\.hookspath|pre-push(?:\..*)?|include\.path|includeif\..*\.path|init\.templatedir|protocol\.(?:ext|fd)\.allow)$', re.I)
CONFIG_READS = {'--get', '--get-all', '--get-regexp', '--get-urlmatch', '--get-color', '--get-colorbool', '--list', '-l'}


def config_request(args):
    """Extract config action, scope and key; unrecognized forms are writes, never reads."""
    scope, operands, read, write, operation = 'local', [], False, False, None
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == '--':
            operands.extend(args[index + 1:])
            break
        if arg in CONFIG_READS:
            read = True
        elif arg in {'--global', '--system', '--local', '--worktree'}:
            scope = arg[2:]
        elif arg in {'-f', '--file', '--blob'} or arg.startswith(('--file=', '--blob=')) or (arg.startswith('-f') and len(arg) > 2):
            scope = 'file'
            if arg in {'-f', '--file', '--blob'}:
                index += 1
        elif arg in {'--type', '-t', '--default', '--comment', '--value', '--value-pattern'}:
            index += 1
        elif arg in {'--null', '-z', '--name-only', '--show-origin', '--show-scope', '--includes', '--no-includes',
                     '--fixed-value', '--bool', '--int', '--bool-or-int', '--path', '--expiry-date',
                     '--all', '--regexp', '--url', '--append'} or arg.startswith(('--type=', '--default=', '--comment=', '--value=', '--value-pattern=')):
            pass
        elif arg.startswith('-'):
            write = True
            operations = {'--rename-section': 'rename-section', '--remove-section': 'remove-section',
                          '--edit': 'edit', '-e': 'edit', '--add': 'add', '--replace-all': 'set',
                          '--unset': 'unset', '--unset-all': 'unset'}
            if arg in operations:
                operation = operations[arg]
            else:
                scope = 'unknown'
        else:
            operands.append(arg)
        index += 1
    action = operation or (operands.pop(0) if operands and operands[0] in {'get', 'list', 'set', 'add', 'unset', 'rename-section', 'remove-section', 'edit'} else None)
    if action in {'get', 'list'}:
        read = True
    elif action:
        write = True
    is_read = (operation is None and action in {'get', 'list'}) or (not write and (read or (action is None and len(operands) <= 1)))
    return is_read, scope, operands[0] if operands else '', action


def git_invocation(words, cwd):
    """Return the Git action and literal global options without executing the requested command."""
    index, configs, directories = 1, [], []
    while index < len(words) and words[index].startswith('-'):
        arg = words[index]
        if arg in {'-C', '-c', '--config-env', '--git-dir', '--work-tree', '--namespace', '--super-prefix', '--attr-source'}:
            if index + 1 == len(words):
                raise ValueError('missing Git global option value')
            index += 1
            value = words[index]
        elif arg.startswith(('--config-env=', '--git-dir=', '--work-tree=')):
            arg, value = arg.split('=', 1)
        elif arg.startswith(('-c', '-C')) and len(arg) > 2:
            arg, value = arg[:2], arg[2:]
        elif (arg in {'--no-pager', '-P', '--paginate', '-p', '--bare', '--no-replace-objects',
                       '--literal-pathspecs', '--glob-pathspecs', '--noglob-pathspecs', '--icase-pathspecs',
                       '--no-optional-locks', '--no-lazy-fetch', '--no-advice', '--version', '-v', '--help', '-h',
                       '--html-path', '--man-path', '--info-path', '--exec-path'}
              or arg.startswith(('--namespace=', '--super-prefix=', '--attr-source=', '--exec-path=', '--list-cmds='))):
            index += 1
            continue
        else:
            raise ValueError('cannot resolve Git global options')
        if arg == '-C':
            if '$' in value or '`' in value:
                raise ValueError('cannot resolve Git working directory')
            cwd = (cwd / Path(value).expanduser()).resolve()
        elif arg in {'-c', '--config-env'}:
            key, _, setting = value.partition('=')
            configs.append((key, setting, arg))
        elif arg in {'--git-dir', '--work-tree'}:
            directories.append((arg, value))
        index += 1
    return index, cwd, configs, directories


def git_policy_reason(words, cwd):
    if not words or Path(words[0]).name.casefold() != 'git':
        return None
    index, git_cwd, configs, directories = git_invocation(words, cwd)
    if any(PROTECTED_GIT_KEY.fullmatch(key) for key, _, _ in configs):
        return 'Git includes, templates, protocol and hook configuration are owner-only'
    for key, setting, option in configs:
        if key.casefold() == 'core.pager':
            if option == '-c' and setting in SAFE_PAGERS:
                continue
            return 'core.pager is limited to cat, less, more or true; use git --no-pager'
        bang_valued = re.fullmatch(r'alias\..+|submodule\..+\.update', key, re.I)
        if COMMAND_CONFIG.fullmatch(key) or (bang_valued and (option == '--config-env'
                                                              or setting.lstrip().startswith('!'))):
            return 'Git configuration that runs a program is owner-only'
    if directories:
        expected = subprocess.run(['git', '-C', str(git_cwd), 'rev-parse', '--show-toplevel', '--absolute-git-dir'],
                                  capture_output=True, text=True)
        if expected.returncode or len(expected.stdout.splitlines()) != 2:
            return 'cannot resolve repository for Git directory overrides'
        worktree, gitdir = map(Path, expected.stdout.splitlines())
        for option, raw in directories:
            expanded = re.sub(r'\$\{HOME\}|\$HOME(?![A-Za-z_0-9])', lambda _: str(Path.home()), raw)
            if '$' in expanded or '`' in expanded:
                return 'cannot resolve Git directory override'
            path = (git_cwd / Path(expanded).expanduser()).resolve()
            allowed = gitdir if option == '--git-dir' else worktree
            if write_protection().folded(path) != write_protection().folded(allowed.resolve()):
                return 'Git directory overrides outside the resolved repository are blocked'
    if index < len(words) and words[index] == 'config':
        read, scope, key, action = config_request(words[index + 1:])
        if read:
            return None
        if action in {'rename-section', 'remove-section', 'edit'} or scope not in {'local', 'global', 'system', 'worktree'}:
            return 'Git configuration writes are limited to approved identity and local repository keys'
        key = key.casefold()
        if key in {'user.name', 'user.email'}:
            return None
        if scope == 'local' and key.startswith(('branch.', 'remote.')) and not COMMAND_CONFIG.fullmatch(key):
            return None
        return 'Git configuration writes are limited to approved identity and local repository keys'
    return None


def git_worktree_revision_reason(words, cwd):
    if not words or Path(words[0]).name.casefold() != 'git':
        return None
    index, git_cwd, _, _ = git_invocation(words, cwd)
    if index == len(words):
        return None
    action, args = words[index], words[index + 1:]
    if action in {'checkout', 'restore'} and any(arg.startswith(('--pathspec-from-file', '--pathspec-file-nul'))
                                                 for arg in args):
        return 'cannot inspect pathspecs read from a file'
    revisions, pathspecs = [], []   # INDEX_SOURCE compares the index instead of a revision.
    if action == 'reset' and '--hard' in args:
        revisions = [next((arg for arg in args if not arg.startswith('-')), 'HEAD')]
        pathspecs = ['.']
    elif action == 'checkout' and '--' in args:
        separator = args.index('--')
        revisions = [arg for arg in args[:separator] if not arg.startswith('-')][:1]
        pathspecs = args[separator + 1:] or ['.']
    elif action == 'checkout' and not {'-b', '-B', '--orphan'} & set(args):
        positionals = [arg for arg in args if not arg.startswith('-')]
        if len(positionals) > 1:   # <rev> <paths>; a single word is a branch switch.
            revisions, pathspecs = positionals[:1], positionals[1:]
        elif any(arg == '--patch' or re.fullmatch(r'-[A-Za-z]*p[A-Za-z]*', arg) for arg in args):
            # checkout -p never switches: with no pathspec it patches every changed path.
            if not positionals or any(char in positionals[0] for char in '$`'):
                return 'checkout -p without a pathspec cannot be checked; name the paths'
            tree = subprocess.run(['git', '-C', str(git_cwd), 'rev-parse', '--verify', '-q',
                                   positionals[0] + '^{tree}'], capture_output=True)
            if tree.returncode == 0:
                return 'checkout -p from a tree-ish without a pathspec cannot be checked; name the paths'
            pathspecs = positionals
    elif action == 'restore':
        revision = None
        index = 0
        while index < len(args):
            arg = args[index]
            if arg in {'--source', '-s'}:
                index += 1
                if index == len(args):
                    return 'cannot resolve workflow restore revision'
                revision = args[index]
            elif arg.startswith('--source='):
                revision = arg.split('=', 1)[1]
            elif arg.startswith('-s') and len(arg) > 2:
                revision = arg[2:]
            elif arg != '--' and not arg.startswith('-'):
                pathspecs.append(arg)
            index += 1
        revisions = [] if revision is None else [revision]
        pathspecs = pathspecs or ['.']
    elif action == 'read-tree' and any(re.fullmatch(r'-[a-z]*u[a-z]*', arg) for arg in args):
        if '--empty' in args:
            return 'read-tree -u --empty deletes the protected CI workflow'
        revisions = [arg for arg in args if not arg.startswith('-')]
        if not revisions:
            return 'cannot resolve workflow replacement revision'
        pathspecs = ['.']   # Every tree read into the worktree must match HEAD for the workflow.
    elif action == 'checkout-index':
        separator = args.index('--') if '--' in args else len(args)
        options, prefix = list(args[:separator]), None
        # Git accepts unambiguous abbreviations such as --pre=; with several prefixes the last one wins.
        prefixes = [position for position, arg in enumerate(options)
                    if len(arg.split('=', 1)[0]) > 2 and '--prefix'.startswith(arg.split('=', 1)[0])]
        if len(prefixes) > 1:
            return 'checkout-index with more than one --prefix cannot be checked'
        if prefixes:
            position = prefixes[0]
            if '=' in options[position]:
                prefix = options.pop(position).split('=', 1)[1]
            elif position + 1 == len(options):
                return 'cannot resolve checkout-index --prefix'
            else:
                prefix = options.pop(position + 1)
                options.pop(position)
        pathspecs = [arg for arg in options if not arg.startswith('-')] + args[separator + 1:]
        if '--stdin' in options:
            return 'cannot resolve checkout-index paths from stdin'
        if prefix:   # An empty prefix is the plain checkout below.
            return checkout_index_prefix_reason(prefix, pathspecs, git_cwd)
        revisions = [INDEX_SOURCE] if pathspecs else []   # -a without paths keeps the index checkout allowed.
    if action in {'checkout', 'restore', 'checkout-index'} and pathspecs:
        found = checkout_pathspec_reason(pathspecs, git_cwd)
        if found:
            return found
    if not revisions:
        return None   # Index-only checkout and restore are not revision replacement.
    root = repository_root(git_cwd)
    if root is None:
        return 'cannot resolve repository for workflow revision comparison'
    workflow = root / WORKFLOW_PATH
    affected = False
    for spec in pathspecs:
        if spec.startswith(':') or any(char in spec for char in '*?[$`'):
            affected = True   # Ambiguous pathspecs cannot prove the workflow is excluded.
            break
        # '.' is the whole worktree (reset --hard, read-tree -u, checkout/restore -- .),
        # even when the Git cwd is a subdirectory of the repository.
        candidate = root.resolve() if spec == '.' else (git_cwd / spec).resolve()
        prefix = write_protection().folded(candidate)
        if write_protection().folded(workflow)[:len(prefix)] == prefix:
            affected = True
            break
    if not affected:
        return None
    for revision in revisions:
        if revision is INDEX_SOURCE:
            source = ['--cached']
        elif not revision or revision.startswith('-') or '$' in revision or '`' in revision:
            return 'cannot resolve workflow replacement revision'
        else:
            source = [revision]
        if workflow_differs(root, *source):
            return 'revision replaces the protected CI workflow or cannot be compared'
    return None


def checkout_index_prefix_reason(prefix, pathspecs, git_cwd):
    """checkout-index --prefix writes prefix+path: check each output, or the prefix tree for -a."""
    if pathspecs:
        for spec in pathspecs:
            found = write_target_reason(prefix + spec, git_cwd)
            if found:
                return found
        return None
    if not prefix.endswith('/'):
        return 'checkout-index -a --prefix without a trailing slash cannot be checked'
    return write_target_reason(prefix, git_cwd, True)   # Every indexed path lands under the prefix tree.


def checkout_pathspec_reason(pathspecs, git_cwd):
    """Files written from a revision or the index get the same protected-path policy as shell writes."""
    root = repository_root(git_cwd)
    folded = write_protection().folded
    for spec in pathspecs:
        if spec.startswith(':'):
            return 'cannot resolve pathspec magic for a protected-path check'
        if root and folded((git_cwd / spec).resolve()) == folded((root / WORKFLOW_PATH).resolve()):
            continue   # The CI workflow is compared against HEAD instead.
        found = write_target_reason(spec, git_cwd)
        if found:
            return found
    return None


def repository_root(git_cwd):
    found = subprocess.run(['git', '-C', str(git_cwd), 'rev-parse', '--show-toplevel'], capture_output=True, text=True)
    return None if found.returncode else Path(found.stdout.strip())


def workflow_differs(root, *source):
    """True when the workflow in source (a revision, --cached, or nothing for the worktree) differs from HEAD or cannot be compared."""
    compared = subprocess.run(['git', '-C', str(root), 'diff', '--quiet', *source, 'HEAD', '--', WORKFLOW_PATH],
                              capture_output=True, text=True)
    return compared.returncode != 0


def git_commit_workflow_reason(words, cwd):
    """Choke point: whatever replaced the index, a recorded commit must carry HEAD's workflow."""
    if not words or Path(words[0]).name.casefold() != 'git':
        return None
    index, git_cwd, _, _ = git_invocation(words, cwd)
    if index == len(words) or words[index] not in RECORDING_ACTIONS or {'--abort', '--quit'} & set(words[index + 1:]):
        return None
    root = repository_root(git_cwd)
    if root is None:
        return 'cannot resolve repository for the workflow commit check'
    if subprocess.run(['git', '-C', str(root), 'rev-parse', '--verify', '-q', 'HEAD'], capture_output=True).returncode:
        history = subprocess.run(['git', '-C', str(root), 'rev-list', '-n', '1', '--all'], capture_output=True, text=True)
        if history.returncode == 0 and not history.stdout.strip():
            return None   # First commit of a new repository: there is no workflow to drop.
        return 'an unborn branch in a repository with history cannot be compared to the CI workflow'
    # Commit can take worktree content (-a, -i, -o, pathspecs); checking the worktree always is the closed superset.
    sources = [['--cached'], []] if words[index] == 'commit' else [['--cached']]
    if any(workflow_differs(root, *source) for source in sources):
        return 'the recorded commit would change the protected CI workflow or cannot be compared'
    return None


def git_update_index_reason(words, cwd):
    if not words or Path(words[0]).name.casefold() != 'git':
        return None
    index, git_cwd, _, _ = git_invocation(words, cwd)
    if index == len(words) or words[index] != 'update-index':
        return None
    args = words[index + 1:]
    root = None
    for position, arg in enumerate(args):
        name = arg.split('=', 1)[0]
        if len(name) > len('--index-') and '--index-info'.startswith(name):
            return 'update-index --index-info input is not inspected'
        if not (len(name) > len('--c') and '--cacheinfo'.startswith(name)):
            continue
        values = [arg.split('=', 1)[1]] if '=' in arg else args[position + 1:position + 2]
        if values and values[0].count(',') >= 2:
            path = values[0].split(',', 2)[2]
        elif '=' not in arg and position + 3 < len(args):
            path = args[position + 3]
        else:
            return 'cannot resolve update-index --cacheinfo path'
        if '$' in path or '`' in path:
            return 'cannot resolve update-index --cacheinfo path'
        root = root or repository_root(git_cwd)
        if root is None:
            return 'cannot resolve repository for update-index --cacheinfo'
        folded = write_protection().folded
        if folded((git_cwd / path).resolve()) == folded((root / WORKFLOW_PATH).resolve()):
            return 'update-index --cacheinfo replaces the protected CI workflow in the index'
    return None


def git_message_file_reason(words, cwd):
    if not words or Path(words[0]).name.casefold() != 'git':
        return None
    index, git_cwd, _, _ = git_invocation(words, cwd)
    if index == len(words) or words[index] not in {'commit', 'merge', 'tag'}:
        return None
    action, args = words[index], words[index + 1:]
    index = 0
    while index < len(args):
        arg, raw = args[index], None
        if arg == '--':
            break
        if arg in {'-F', '--file'}:
            index += 1
            if index == len(args):
                return 'cannot resolve commit message file'
            raw = args[index]
        elif arg.startswith('--file='):
            raw = arg.split('=', 1)[1]
        elif arg in LONG_VALUE_OPTIONS | {'--strategy', '--strategy-option', '-X'}:
            index += 1   # These values are data, including a literal -F message.
        elif arg.startswith('-S'):
            pass   # Optional signing-key value is attached; a later -F is still an option.
        elif arg.startswith('-') and not arg.startswith('--'):
            values = VALUE_OPTIONS | ({'s', 'X'} if action == 'merge' else {'u'} if action == 'tag' else set())
            letters = arg[1:]
            value = next((i for i, letter in enumerate(letters) if letter in values), None)
            if value is not None:
                if value + 1 < len(letters):
                    raw = letters[value + 1:] if letters[value] == 'F' else None
                else:
                    index += 1
                    if index == len(args):
                        return 'cannot resolve commit message option value'
                    raw = args[index] if letters[value] == 'F' else None
        index += 1
        if raw is None:
            continue
        if raw == '-' or '$' in raw.replace('${HOME}', '').replace('$HOME/', '') or '`' in raw:
            return 'commit message file input is unresolved; stdin is not inspected'
        expanded = re.sub(r'\$\{HOME\}|\$HOME(?![A-Za-z_0-9])', lambda _: str(Path.home()), raw)
        path = git_cwd / Path(expanded).expanduser()
        if not path.is_file():
            return 'cannot inspect commit message file'
        try:
            with path.open() as stream:
                text = stream.read(1024 * 1024 + 1)
            if len(text) > 1024 * 1024:
                return 'commit message file exceeds the guard inspection limit'
            if CI_SKIP.search(text):
                return 'the commit message file contains a workflow-skip directive; CI scans are required'
        except (OSError, UnicodeError):
            return 'cannot inspect commit message file'
    return None


def message_supplied(action, args):
    """Return True only when the message comes from -m, -F, -C or --no-edit and no editor is forced."""
    supplied, index = False, 0
    values = VALUE_OPTIONS | ({'s', 'X'} if action == 'merge' else {'u'} if action == 'tag' else set())
    while index < len(args) and args[index] != '--':
        arg = args[index]
        name = arg.split('=', 1)[0]
        if name in {'--edit', '-e'}:
            return False
        if name in {'--message', '--file', '--reuse-message', '--no-edit'}:
            supplied = True
        if name in LONG_VALUE_OPTIONS | {'--strategy', '--strategy-option'} and '=' not in arg:
            index += 1
        elif arg.startswith('-') and not arg.startswith(('--', '-S')):
            for position, letter in enumerate(arg[1:]):
                if letter == 'e':
                    return False
                if letter in values:
                    supplied |= letter in 'mFC'
                    if position + 2 == len(arg):
                        index += 1   # A value letter ending the cluster takes the next word.
                    break
        index += 1
    return supplied


def git_editor_message_reason(words, editor_override):
    """An overridden editor writes an uninspected message, so commit, merge and tag need -m or -F."""
    if not words or Path(words[0]).name.casefold() != 'git':
        return None
    index = git_invocation(words, Path.cwd())[0]   # -c core.editor is refused as command-valued config.
    if index == len(words) or words[index] not in {'commit', 'merge', 'tag'} or not editor_override:
        return None
    if message_supplied(words[index], words[index + 1:]):
        return None
    return 'an editor override would supply an uninspected message; pass -m or -F instead'


FIND_PATTERNS = {'-name', '-iname', '-path', '-ipath', '-regex', '-iregex'}
FIND_MUTATORS = {'-delete', '-exec', '-execdir', '-ok', '-okdir', '-fprint', '-fprint0', '-fprintf', '-fls'}


def find_expression_tokens(words):
    result, skip = [], False
    for arg in words[1:]:
        if skip:
            skip = False
        elif arg in FIND_PATTERNS:
            skip = True
        else:
            result.append(arg)
    return result


def find_path_operands(words):
    args, starts, index = words[1:], [], 0
    while index < len(args) and args[index] in {'-H', '-L', '-P'}:
        index += 1
    while index < len(args) and not args[index].startswith('-') and args[index] not in {'!', '('}:
        starts.append(args[index])
        index += 1
    starts = starts or ['.']
    expression = args[index:]
    # This exact cleanup only removes disposable Python bytecode, not control files.
    if expression in (['-name', '*.pyc', '-delete'], ['-iname', '*.pyc', '-delete']):
        return []
    operands = list(starts)
    index = 0
    while index < len(expression):
        arg = expression[index]
        if arg in {'-exec', '-execdir', '-ok', '-okdir'}:
            end = index + 1
            while end < len(expression) and expression[end] not in {';', '+'}:
                end += 1
            child = [word for word in expression[index + 1:end] if word != '{}']
            operands.extend(command_path_operands(child))
            index = end
        elif arg in FIND_PATTERNS:
            index += 1
            if index == len(expression):
                raise ValueError('missing find pattern')
        elif arg not in {'{}', '+', ';', '!', '(', ')'} and not arg.startswith('-'):
            operands.append(arg)
        index += 1
    return operands


def destructive_ancestors(words):
    if not words:
        return False
    name = Path(words[0]).name.casefold()
    if name in {'rm', 'mv', 'chmod', 'chown'}:
        return True
    if name == 'find':
        return any(arg in FIND_MUTATORS for arg in find_expression_tokens(words))
    return name == 'rsync' and any(arg.startswith('--delete') or arg in {'--del', '--remove-source-files', '--remove-sent-files'} for arg in words[1:])


def git_config_changes_hooks(words: list[str]) -> bool:
    for index, word in enumerate(words):
        if word != "git" and not word.endswith("/git"):
            continue
        index += 1
        while index < len(words) and words[index].startswith("-"):
            index += 2 if words[index] in {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"} else 1
        if index >= len(words) or words[index] != "config":
            continue
        args = words[index + 1:]
        if config_request(args)[0]:
            return False
        if any(arg in {"--edit", "-e"} for arg in args):
            return True
        key = next((i for i, arg in enumerate(args) if PROTECTED_CONFIG.search(arg)), len(args))
        reads = {"--get", "--get-all", "--get-regexp", "--list", "-l", "get", "list"}
        if not any(arg in reads for arg in args[:key]):
            return True
    return False


def segment_changes_hooks_path(segment: str) -> bool:
    text = normalized(segment)
    if not PROTECTED_CONFIG.search(text) and not re.search(r"(?:^|\s)(?:--edit|-e)(?=\s|$)", text):
        return False
    if re.search(r"(?:^|\s)(?:-c\s*|--config-env(?:=|\s+))(?:core\.hookspath|pre-push\.[^=\s]+)=", text, re.I):
        return True
    return git_config_changes_hooks(tokens(segment))


def changes_hooks_path(command: str) -> bool:
    return any(segment_changes_hooks_path(segment)
               for text in (command, normalized(command))
               for segment in re.split(r";|&&|\|\||\||\n", text))


def alias_skips_hooks(command: str) -> bool:
    text = normalized(command)
    return bool(re.search(r"\bgit\b.*(?:\bconfig\s+|\s-c\s*)alias\.", text, re.S)
                and re.search(r"\bcommit\s+.*(?<!\w)-[A-Za-z]*n", text))


def ci_skip_message_text(command, words):
    if not words or not (CI_SKIP.search(command) or CI_SKIP.search(normalized(command))):
        return False
    name = Path(words[0]).name.casefold()
    if name == 'git':
        index = git_invocation(words, Path.cwd())[0]
        return index < len(words) and words[index] in {'commit', 'notes', 'tag', 'merge', 'revert', 'rebase', 'cherry-pick', 'pull', 'am', 'commit-tree', 'stash'}
    group, actions = ('pr', {'create', 'edit'}) if name == 'gh' else ('mr', {'create', 'update', 'edit'})
    return name in {'gh', 'glab'} and any(
        command_group == group and action in actions for command_group, action in zip(words[1:], words[2:]))


def denied_message_text(command: str) -> bool:
    if not MESSAGE_COMMAND.search(command) and not MESSAGE_COMMAND.search(normalized(command)):
        return False
    listed = subprocess.run([str(OVERLAY_LIST), "commit-message-deny"], capture_output=True, text=True, check=True).stdout
    if not listed.strip():
        return False
    # grep, not re: the commit-msg and pre-push hooks read the same extended regexes with grep -E.
    with tempfile.NamedTemporaryFile("w", suffix=".ere") as patterns:
        patterns.write(listed)
        patterns.flush()
        match = subprocess.run(
            ["grep", "-Eiq", "-f", patterns.name], input=command + "\n" + normalized(command), capture_output=True, text=True
        )
    if match.returncode > 1:
        raise RuntimeError("local/commit-message-deny holds an invalid pattern")
    return match.returncode == 0


def heredoc_expansions(body: str, depth: int):
    # Heredoc quotes are data; only backslash, dollar and backtick expand.
    escaped, cursor = [], 0
    while cursor < len(body):
        char = body[cursor]
        if char == '\\' and cursor + 1 < len(body):
            escaped.append(body[cursor:cursor + 2])
            cursor += 2
            continue
        escaped.append('\\"' if char == '"' else char)
        cursor += 1
    _, nested, _ = shell_text('"' + ''.join(escaped) + '"', depth=depth + 1)
    return nested


def shell_text(source: str, start: int = 0, closing: str = '', depth: int = 0, heredoc_argument: bool = False):
    """Separate executable substitutions from literal text, retaining shell quoting."""
    if depth > 20:
        raise ValueError('shell syntax nested too deeply')
    output, children = [], []
    quote = ''
    index = start
    while index < len(source):
        char = source[index]
        if quote == "'":
            output.append(char)
            if char == "'":
                quote = ''
            index += 1
            continue
        if char == '\\':
            if index + 1 == len(source):
                raise ValueError('unfinished shell escape')
            output.append(source[index:index + 2])
            index += 2
            continue
        if char == '"':
            quote = '' if quote == '"' else '"'
            output.append(char)
            index += 1
            continue
        if char == "'" and not quote:
            quote = char
            output.append(char)
            index += 1
            continue
        if not quote and char == '#' and (index == 0 or source[index - 1] in ' \t\r\n;&|('):
            end = source.find('\n', index)
            index = len(source) if end < 0 else end
            continue
        if source.startswith(('$(', '<(', '>('), index):
            body_start = index + 2
            prefix = re.split(r'[;&|\n()]', source[start:index])[-1]
            # Only a substitution following a command word is an argument.
            try:
                prefix_words = shlex.split(prefix + ('"' if quote == '"' else ''))
            except ValueError:   # the separator split ignores quotes; non-argument is the stricter reading
                prefix_words = []
            argument = (source.startswith('$(', index) and bool(prefix_words)
                        and prefix_words[0] in {'git', 'gh', 'glab', 'orca', 'echo', 'printf'})
            _, _, end = shell_text(source, body_start, ')', depth + 1, argument)
            marker = f'__spellbook_substitution_{index}__'
            children.append((marker, source[body_start:end], argument))
            if source.startswith('>(', index):
                output.append(('>',))
            output.append(marker)
            index = end + 1
            continue
        if source.startswith('${', index):
            text, nested, end = shell_text(source, index + 2, '}', depth + 1)
            output.append('${' + ''.join(item[0] if isinstance(item, tuple) else item for item in text) + '}')
            children.extend(nested)
            index = end + 1
            continue
        if char == '`':
            end = index + 1
            while end < len(source):
                if source[end] == '\\':
                    end += 2
                elif source[end] == '`':
                    break
                else:
                    end += 1
            if end >= len(source):
                raise ValueError('unfinished backtick substitution')
            body = source[index + 1:end]
            marker = f'__spellbook_substitution_{index}__'
            children.append((marker, re.sub(r'\\([$`\\])', r'\1', body), False))
            output.append(marker)
            index = end + 1
            continue
        if not quote and char == closing:
            return output, children, index
        if not quote and char == '(':
            text, nested, end = shell_text(source, index + 1, ')', depth + 1)
            output.extend([('(',), *text, (')',)])
            children.extend(nested)
            index = end + 1
            continue
        if not quote and char == ')':
            raise ValueError('unexpected closing parenthesis')
        if not quote and (char in '<>' or source.startswith('&>', index)):
            if source.startswith('<<', index):
                header_end = source.find('\n', index)
                if header_end < 0:
                    raise ValueError('missing here-document body')
                header = source[index:header_end]
                match = re.fullmatch(r"<<[ \t]*(?:'([A-Za-z_][A-Za-z_0-9]*)'|\"([A-Za-z_][A-Za-z_0-9]*)\"|([A-Za-z_][A-Za-z_0-9]*))[ \t]*", header)
                # Inspect only this simple command, preserving quoted filenames and
                # redirection tokens already identified by the lexer.
                boundary = next((i + 1 for i in range(len(output) - 1, -1, -1)
                                 if isinstance(output[i], tuple)
                                 and output[i][0] in {';', '&', '|', '\n', '(', ')'}), 0)
                consumer = ''.join(item[0] if isinstance(item, tuple) else item
                                   for item in output[boundary:])
                lexer = shlex.shlex(consumer, posix=True, punctuation_chars='<>')
                lexer.whitespace_split = True
                consumer_words = list(lexer)
                file_write = (len(consumer_words) == 3 and consumer_words[0] == 'cat'
                              and consumer_words[1] in {'>', '>>'}
                              and bool(consumer_words[2])
                              and not any(term in consumer_words[2]
                                          for term in ('$', '`', '__spellbook_substitution_')))
                if not match or (consumer_words != ['cat'] and not file_write):
                    raise ValueError('unsupported here-document consumer or header')
                delimiter = next(group for group in match.groups() if group is not None)
                quoted = match.group(3) is None
                if quoted and not heredoc_argument and not file_write:
                    raise ValueError('literal here-document must be a cat argument substitution')
                body_start = header_end + 1
                end = body_start
                while end < len(source):
                    line_end = source.find('\n', end)
                    if line_end < 0:
                        line_end = len(source)
                    line = source[end:line_end]
                    if line == delimiter:
                        break
                    if delimiter in line:
                        raise ValueError('ambiguous here-document terminator')
                    end = line_end + 1
                else:
                    raise ValueError('missing here-document terminator')
                body = source[body_start:end]
                if not quoted:
                    children.extend(heredoc_expansions(body, depth))
                output.append(' ' + shlex.quote(body))
                index = line_end
                continue
            operator = re.match(r'&>>?|>>|>\||[<>]&|<>|[<>]', source[index:]).group()
            output.append((operator,))
            index += len(operator)
            continue
        output.append((char,) if not quote and char in ';&|\n' else char)
        index += 1
    if quote or closing:
        raise ValueError('unfinished shell quote or substitution')
    return output, children, index


# Only these consumers are known to treat stdin as data. Everything else is
# an execution channel; never infer safety from an unfamiliar command name.
DATA_CONSUMERS = {'cat', 'cut', 'grep', 'rg', 'sort', 'uniq', 'wc', 'head', 'tail', 'tr'}


def jq_data_consumer(words):
    """jq writes no file and runs no command, but -f/--from-file and --run-tests can read the program from stdin."""
    if not words or Path(words[0]).name != 'jq':
        return False
    for word in words[1:]:
        if word == '--':
            break
        if word in {'--from-file', '--run-tests'} or word.startswith(('--from-file=', '--run-tests=')):
            return False
        if re.fullmatch(r'-[A-Za-z]*f[A-Za-z]*', word):
            return False
    return True


class Wrapper(NamedTuple):
    flags: frozenset = frozenset()
    valued: frozenset = frozenset()     # Options taking a value.
    paths: frozenset = frozenset()      # Valued options that name a written file.
    leading: str = ''                   # Positional before the command: duration, value or (optional) path.
    commands: frozenset = frozenset()   # Options whose value is an uninspected command string.


def wrapper(flags='', valued='', paths='', leading='', commands=''):
    return Wrapper(*(frozenset(item.split()) for item in (flags, valued, paths)), leading, frozenset(commands.split()))


WRAPPER_OPTIONS = {
    'env': wrapper('-i --ignore-environment -0 --null -v --debug', '-u --unset -C --chdir -S --split-string'),
    'command': wrapper('-p -v -V'),
    'nice': wrapper(valued='-n --adjustment'),
    'nohup': wrapper(),
    'time': wrapper('-p -v --verbose -a --append -q --quiet -l -h', '-f --format -o --output', '-o --output'),
    'stdbuf': wrapper(valued='-i -o -e --input --output --error'),
    'timeout': wrapper('--foreground --preserve-status -v --verbose', '-s --signal -k --kill-after',
                       leading='duration'),
    'setsid': wrapper('-c --ctty -f --fork -w --wait'),
    'caffeinate': wrapper('-d -i -m -s -u', '-t -w'),
    'script': wrapper('-a -d -e -f -k -p -q -r --append --return --flush --quiet',
                      '-F -t -T -O -I -B -E -m -o --log-out --log-in --log-io --log-timing --timing --echo '
                      '--logging-format --output-limit -c --command',
                      '-F -T -O -I -B --log-out --log-in --log-io --log-timing --timing', 'path', '-c --command'),
    'flock': wrapper('-s -x -e -n -u -o -F --shared --exclusive --nonblock --unlock --close --no-fork --verbose',
                     '-w --timeout -E --conflict-exit-code -c --command', leading='path', commands='-c --command'),
    'ionice': wrapper('-t --ignore', '-c --class -n --classdata -p --pid -P --pgid -u --uid'),
    'taskset': wrapper('-a --all-tasks -c --cpu-list', leading='value'),
    'chronic': wrapper('-e -v'),
    'unbuffer': wrapper('-p'),
    'watch': wrapper('-b -c -C -d -e -g -p -r -t -w -x --beep --color --no-color --differences --errexit '
                     '--chgexit --precise --no-rerun --no-title --no-wrap --exec', '-n --interval -q --equexit'),
    'doas': wrapper('-L -n -s', '-C -u'),
}


def unwrap_options(name, words, index):
    """Consume a wrapper's options and values from index; return (command index, words, written paths)."""
    spec = WRAPPER_OPTIONS[name]
    flags, valued, path_valued = spec.flags, spec.valued, spec.paths
    paths, separator, exec_argv = [], False, False
    while index < len(words):
        option = words[index]
        if option == '--':
            index += 1
            separator = True
            break
        if not option.startswith('-') or option == '-':
            break
        start = index
        index += 1
        key, equal, attached = option.partition('=')
        cluster = re.fullmatch(r'-[A-Za-z]{2,}', option) and all(f'-{letter}' in flags for letter in option[1:])
        if option in flags or (name == 'nice' and re.fullmatch(r'-[0-9]+', option)) or cluster:
            exec_argv |= option == '--exec' or (not option.startswith('--') and 'x' in option[1:])
            continue
        short = next((short for short in valued if len(short) == 2 and option.startswith(short)
                      and len(option) > 2 and not option.startswith('--')), None)
        if key in valued and not equal:
            if index == len(words):
                raise ValueError('missing wrapper option value')
            key, value = option, words[index]
            index += 1
        elif key in valued:
            value = attached
        elif short:
            key, value = short, option[2:]
        else:
            raise ValueError('unsupported wrapper option')
        if key in path_valued:
            paths.append(value)
        if key in spec.commands:
            raise ValueError(f'{name} {key} command strings are not inspected; run the command directly')
        if name == 'env' and key in {'-S', '--split-string'}:
            if '$' in value or '\\' in value or '`' in value:
                raise ValueError('cannot resolve env split string')
            words = words[:start] + shlex.split(value) + words[index:]   # env -S splits into the command line.
            index = start
    if spec.leading == 'duration':
        if index == len(words) or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?[smhd]?', words[index]):
            raise ValueError('cannot resolve timeout duration')
        index += 1
    elif spec.leading == 'value':
        if index == len(words):
            raise ValueError(f'missing {name} argument')
        index += 1
    elif spec.leading == 'path' and index < len(words) and not (name == 'script' and separator):
        paths.append(words[index])   # script's typescript file and flock's lock file are written.
        index += 1   # After `script --`, the rest is the command and there is no typescript path.
    if name == 'watch' and not exec_argv and index < len(words):
        # Without --exec, watch joins its arguments and runs them through sh -c; analyse them as that shell code.
        words = words[:index] + ['sh', '-c', ' '.join(words[index:])]
    return index, words, paths


def pipeline_consumer(words):
    """Resolve known wrappers; unknown options leave the execution channel closed."""
    index = 0
    while index < len(words):
        if re.match(r'^[A-Za-z_][A-Za-z_0-9]*=', words[index]):
            index += 1
            continue
        name = Path(words[index]).name
        if name not in WRAPPER_OPTIONS:
            return words[index:]
        index, words, _ = unwrap_options(name, words, index + 1)
    raise ValueError('missing wrapped pipeline consumer')


def sed_data_consumer(words):
    """Accept one literal script with a conservative, non-executing subset.

    Reject dangerous letters even in patterns/replacements rather than attempt
    to interpret sed's command grammar, delimiters, and platform extensions.
    """
    script = None
    args = iter(words[1:])
    for arg in args:
        if arg in {'-n', '-E', '-r', '--quiet', '--silent', '--regexp-extended', '--posix'}:
            continue
        if arg in {'-e', '--expression'}:
            if script is not None:
                return False
            script = next(args, None)
            if script is None:
                return False
        elif arg.startswith('--expression='):
            if script is not None:
                return False
            script = arg.split('=', 1)[1]
        elif arg.startswith('-'):
            # Includes script files, in-place writes, and unknown option clusters.
            return False
        elif script is None:
            script = arg
        # Remaining positional arguments are input filenames.
    return bool(script) and not re.search(r'[ewWrR$`*?\[]|__spellbook_substitution_', script)


def literal_output(words):
    """Extract a deliberately small echo/printf subset without running a shell."""
    resolved = []
    for word in words:
        if '$(' in word:
            match = re.fullmatch(r"\$\(cat <<(['\"])([A-Za-z_][A-Za-z_0-9]*)\1[ \t]*\n(.*?)\n\2\n?\)", word, re.S)
            if not match:
                raise ValueError('cannot extract piped substitution')
            word = match.group(3)
        elif '$' in word or '`' in word:
            raise ValueError('cannot extract dynamic piped text')
        resolved.append(word)
    if not resolved:
        raise ValueError('missing pipeline producer')
    name = Path(resolved[0]).name
    args = resolved[1:]
    if name == 'echo' and not any(arg.startswith('-') or '\\' in arg for arg in args):
        return ' '.join(args) + '\n'
    if name == 'printf' and args:
        if args[0] in {'%s', '%s\\n'}:
            return ('\n' if args[0].endswith('n') else '').join(args[1:])
        if len(args) == 1 and '%' not in args[0] and '\\' not in args[0]:
            return args[0]
    raise ValueError('cannot extract literal pipeline output')


XARGS_MUTATORS = {'rm', 'mv', 'chmod', 'chown', 'truncate', 'unlink', 'cp', 'ln', 'tee'}


def xargs_mutations(consumer, producer):
    if not consumer or Path(consumer[0]).name != 'xargs':
        return None
    index, replacement, delimiter, arg_file = 1, None, None, False
    while index < len(consumer) and consumer[index].startswith('-'):
        arg = consumer[index]
        if arg == '--':
            index += 1
            break
        if arg in {'-I', '--replace', '-i', '-d', '--delimiter', '-n', '--max-args', '-L', '--max-lines',
                   '-P', '--max-procs', '-s', '--max-chars', '-E', '--eof', '-a', '--arg-file'}:
            index += 1
            if index == len(consumer):
                raise ValueError('missing xargs option value')
            value = consumer[index]
            if arg in {'-a', '--arg-file'}:
                arg_file = True
            if arg in {'-I', '--replace', '-i'}:
                replacement = value
            if arg in {'-d', '--delimiter'}:
                delimiter = value
        elif arg.startswith('--arg-file=') or (arg.startswith('-a') and len(arg) > 2):
            arg_file = True
        elif arg.startswith(('--replace=', '--delimiter=')):
            option, value = arg.split('=', 1)
            if option == '--replace':
                replacement = value
            else:
                delimiter = value
        elif arg.startswith(('-I', '-i')) and len(arg) > 2:
            replacement = arg[2:]
        elif arg.startswith('-d') and len(arg) > 2:
            delimiter = arg[2:]
        elif arg in {'-0', '--null'}:
            delimiter = '\0'
        elif arg in {'-r', '--no-run-if-empty', '-t', '--verbose', '-x', '--exit'}:
            pass
        elif re.fullmatch(r'-(?:n|L|P|s)[0-9]+', arg) or arg.startswith(('--max-args=', '--max-lines=', '--max-procs=', '--max-chars=')):
            pass
        else:
            raise ValueError('cannot resolve xargs options')
        index += 1
    command = consumer[index:]
    if not command:
        return None
    parsed = command_segments(shlex.join(command))
    mutators = [Path(words[0]).name for words, *_ in parsed if words and Path(words[0]).name in XARGS_MUTATORS]
    if not mutators:
        return None
    if arg_file:
        raise ValueError('mutating xargs input from a file is unresolved')
    payload = literal_output(producer)   # Nonliteral producer output always fails closed.
    if delimiter is not None:
        delimiter = {'\\n': '\n', '\\0': '\0', '\\t': '\t'}.get(delimiter, delimiter)
        if len(delimiter) != 1:
            raise ValueError('cannot resolve xargs delimiter')
        arguments = payload.split(delimiter)
        if arguments and not arguments[-1]:
            arguments.pop()
    else:
        arguments = shlex.split(payload)
    if replacement is not None:
        if not replacement:
            raise ValueError('empty xargs replacement')
        lines = payload.split(delimiter) if delimiter is not None else payload.splitlines()
        if delimiter is None:
            if any(quote in line for line in lines for quote in ('\"', "'", '\\')):
                raise ValueError('cannot resolve xargs replacement quoting')
            lines = [line.lstrip(' \t') for line in lines]
        commands = [[word.replace(replacement, line) for word in command] for line in lines if line]
    else:
        commands = [command + arguments]
    # Batching can make any appended cp operand a destination, so check every operand too.
    if 'cp' in mutators:
        commands += [['unlink', *expanded[1:]] for expanded in tuple(commands)]
    return commands


def check_execution_pipes(lexed):
    for index, (word, operator) in enumerate(lexed[:-1]):
        if operator and word.startswith('>') and '$(' in lexed[index + 1][0]:
            raise ValueError('output redirected into an executable substitution')
    segments, current = [], []
    for word, operator in [*lexed, (';', True)]:
        if operator and word in {'|', ';', '&', '\n', '(', ')'}:
            if not current and segments and word in {'|', '&'} and segments[-1][1] == word:
                segments[-1] = (segments[-1][0], word * 2)
            else:
                segments.append((current, word))
            current = []
        else:
            current.append(word)
    expanded_xargs = {}
    for index, (words, ending) in enumerate(segments[:-1]):
        consumer = segments[index + 1][0]
        original_consumer = tuple(consumer)
        if ending == '|' and consumer:
            consumer = pipeline_consumer(consumer)
        if ending == '|' and not consumer:
            raise ValueError('cannot determine pipeline consumer')
        if ending == '|':
            mutations = xargs_mutations(consumer, words)
            if mutations is not None:
                for key in {original_consumer, tuple(consumer)}:
                    expanded_xargs.setdefault(key, []).extend(mutations)
                continue
        # This bounded xargs form invokes only echo with data arguments.
        echo_xargs = (consumer[:3] == ['xargs', '-I{}', 'echo']
                      and consumer[3:] == ['{}'])
        if ending == '|' and Path(consumer[0]).name == 'sed':
            if not sed_data_consumer(consumer):
                raise ValueError('cannot prove sed pipeline script is data-only')
            continue
        if (ending == '|' and Path(consumer[0]).name not in DATA_CONSUMERS and not echo_xargs
                and not jq_data_consumer(consumer)):
            payload = literal_output(words)
            found = reason(payload)
            if found:
                raise ValueError('piped executable text: ' + found)
    return expanded_xargs


COMMAND_CONFIG = re.compile(
    r'^(?:core\.(?:sshcommand|fsmonitor|pager|editor|askpass|gitproxy)|sequence\.editor|pager\..+|'
    r'credential\.(?:.+\.)?helper|gpg\.(?:.+\.)?program|diff\.external|diff\..+\.(?:textconv|command)|'
    r'filter\..+\.(?:clean|smudge|process)|merge\..+\.driver|uploadpack\.packobjectshook|hook\..+\.(?:command|event)|'
    r'(?:difftool|mergetool|man)\..+\.cmd|browser\..+\.(?:cmd|path)|sendemail\.smtpserver|'
    r'remote\..+\.(?:uploadpack|receivepack|vcs))$', re.I)
# Environment overrides that make Git run a program are refused outright; editors keep value scanning.
SAFE_PAGERS = {'cat', 'less', 'more', 'true'}   # Bare names only: no path, no arguments.
BLOCKED_COMMAND_ENV = {'GIT_EXTERNAL_DIFF', 'GIT_SSH', 'GIT_SSH_COMMAND', 'GIT_ASKPASS',
                       'GIT_PROXY_COMMAND'}


COMMAND_ENV = {'GIT_SSH_COMMAND', 'GIT_SSH', 'GIT_PAGER', 'GIT_EDITOR',
               'GIT_SEQUENCE_EDITOR', 'VISUAL', 'EDITOR', 'GIT_ASKPASS',
               'SSH_ASKPASS', 'GIT_EXTERNAL_DIFF'}
EDITOR_ENV = {'GIT_EDITOR', 'EDITOR', 'VISUAL'}


def command_value_reason(value):
    """Scan literal simple command values; unresolved execution stays closed."""
    if value.startswith('$('):
        match = re.fullmatch(r"\$\(cat <<(['\"])([A-Za-z_][A-Za-z_0-9]*)\1[ \t]*\n(.*?)\n\2\n?\)", value, re.S)
        if not match:
            return 'cannot extract command-valued configuration'
        value = match.group(3).rstrip('\n')
    if value.startswith('!'):
        value = value[1:]
    text, children, _ = shell_text(value)
    if children or any(isinstance(item, tuple) for item in text) or '$' in value or '`' in value:
        return 'cannot extract a literal simple configuration command'
    if not shlex.split(value):
        return 'empty command-valued configuration'
    return reason(value)


def environment_command_reason(words, context, git_present):
    assignments = context[:len(context) - len(words)] if words else context
    if words and words[0] in {'export', 'readonly', 'declare', 'typeset', 'local'}:
        assignments = assignments + words[1:]
    for assignment in assignments:
        key, separator, value = assignment.partition('=')
        if separator and key in {'GIT_DIR', 'GIT_WORK_TREE'}:
            return 'GIT_DIR and GIT_WORK_TREE overrides are blocked'
        if separator and key in {'GIT_ALLOW_PROTOCOL', 'GIT_PROTOCOL_FROM_USER'}:
            return 'Git protocol allow-list overrides are owner-only'
        if separator and key == 'GIT_INDEX_FILE':
            return 'GIT_INDEX_FILE overrides bypass the workflow commit check'
        if separator and key == 'GIT_PAGER':
            if value not in SAFE_PAGERS:
                return 'GIT_PAGER is limited to cat, less, more or true; use git --no-pager'
        elif separator and key in BLOCKED_COMMAND_ENV:
            return f'{key} makes Git run a program and is owner-only'
        if separator and (key in COMMAND_ENV or (key == 'PAGER' and git_present)):
            found = command_value_reason(value)
            if found:
                return found
    return None


def command_config(words, context):
    if not words or Path(words[0]).name != 'git':
        return None
    action, _, _, _ = git_invocation(words, Path.cwd())
    if action < len(words) and words[action] == 'config' and config_request(words[action + 1:])[0]:
        return None
    assignments = dict(word.split('=', 1) for word in context if re.match(r'^[A-Za-z_][A-Za-z_0-9]*=', word))
    for index, word in enumerate(words[1:], 1):
        config_env = word.startswith('--config-env=') or words[index - 1] == '--config-env'
        inline = word.startswith('-c') and word != '-c'
        candidate = word.split('=', 1)[1] if word.startswith('--config-env=') else word[2:] if inline else word
        key, _, value = candidate.partition('=')
        is_value = config_env or inline or words[index - 1] == '-c'
        if not is_value and 'config' in words[:index]:
            if any(arg in {'--get', '--get-all', '--get-regexp', '--list', '-l', 'get', 'list'} for arg in words[:index]):
                continue
            value = words[index + 1] if index + 1 < len(words) else ''
            is_value = True
        if is_value and (COMMAND_CONFIG.fullmatch(key) or
                         (key.lower().startswith('alias.') and (config_env or value.startswith('!') or '$(' in value))):
            if config_env:
                if value not in assignments:
                    return 'cannot resolve command-valued config-env'
                value = assignments[value]
            found = command_value_reason(value)
            if found:
                return found
    return None


def command_segments(command: str, depth: int = 0, heredoc_argument: bool = False):
    """Enumerate commands and their execution context, including substitutions."""
    if depth > 20:
        raise ValueError('shell wrappers nested too deeply')
    text, children, _ = shell_text(command, heredoc_argument=heredoc_argument)
    # Operators retain their lexical identity; quoted punctuation is always data.
    lexed, literal = [], []
    for item in [*text, ('',)]:
        if isinstance(item, tuple):
            lexed.extend((word, False) for word in shlex.split(''.join(literal), comments=False))
            literal = []
            if item[0]:
                lexed.append((item[0], True))
        else:
            literal.append(item)
    for marker, body, _ in children:
        lexed = [(word.replace(marker, '$(' + body + ')'), operator) for word, operator in lexed]
    expanded_xargs = check_execution_pipes(lexed)
    definitions = False
    segments, segment, redirect = [], [], []
    redirect_next = False
    ended_by_ampersand = False   # The previous token was an '&' that ended a command.
    for word, operator in lexed:
        if operator and word in {';', '&', '|', '(', ')', '\n'}:
            if redirect_next:
                raise ValueError('missing redirection target')
            if segment or redirect:
                definitions |= (word == '(' and segment == ['orca'])
                definitions |= len(segment) > 1 and segment[:2] == ['function', 'orca']
                segments.append((segment, redirect, False))
                segment, redirect = [], []
                redirect_next = False
                ended_by_ampersand = word == '&'
                continue
            if word == '&' and ended_by_ampersand:
                # The second '&' of '&&': the next command runs only if this one succeeded.
                segments[-1] = segments[-1][:2] + (True,)
        else:
            is_redirect = operator and word.startswith(('<', '>', '&>'))
            if not redirect_next and not is_redirect:
                segment.append(word)
            elif is_redirect and segment and segment[-1].isdigit():
                segment.pop()
            if (redirect_next and redirect_next not in {'<', '<&'}
                    and not (redirect_next == '>&' and re.fullmatch(r'[0-9]+|-', word))):
                redirect.append(word)
            redirect_next = word if is_redirect else False
        ended_by_ampersand = False
    if redirect_next:
        raise ValueError('missing redirection target')
    if segment or redirect:
        segments.append((segment, redirect, False))
    result = []
    for position, (original, redirect, and_then) in enumerate(segments):
        words = original
        index = 0
        while index < len(words):
            name = Path(words[index]).name.casefold()
            if words[index] in {'{', '}'} or re.match(r'^[A-Za-z_][A-Za-z_0-9]*=', words[index]):
                index += 1
            elif name in WRAPPER_OPTIONS:
                index, words, written = unwrap_options(name, words, index + 1)
                redirect = redirect + written   # time -o FILE is a write destination.
            elif name in {'sudo', 'builtin', 'exec'}:
                wrapper = name
                index += 1
                while index < len(words) and words[index].startswith('-'):
                    option = words[index]
                    index += 1
                    if ((wrapper == 'sudo' and option in {'-u', '-g', '-h', '-p', '-C', '-T', '--user', '--group'})
                            or (wrapper == 'exec' and option == '-a')):
                        index += 1
            else:
                break
        original = words   # env -S may have rewritten the command line.
        words = words[index:]
        if words and '$(' in words[0]:
            raise ValueError('substitution output used as a command')
        prefix = original[:index]
        altered = definitions or any(re.match(r'^(?:PATH|ORCA_CLI_COMMAND)=', word) for word in prefix)
        if words:
            name = Path(words[0]).name.casefold()
            altered |= words[0] == '.' or name == 'source'
            if name in {'export', 'readonly', 'declare', 'typeset', 'local'}:
                altered |= any(re.match(r'^(?:PATH|ORCA_CLI_COMMAND)=', word) for word in words[1:])
            if name == 'alias':
                altered |= any(word.startswith('orca=') for word in words[1:])
        # Shell program arguments are analyzed as code below, not as flat text.
        checked_words, checked_context = words, original
        if tuple(words) in expanded_xargs:
            nested = []
            for expanded in expanded_xargs[tuple(words)]:
                nested.extend(command_segments(shlex.join(expanded), depth + 1))
            checked_words, checked_context = [], prefix
        elif words and name == 'eval':
            nested = command_segments(' '.join(words[1:]), depth + 1)
            checked_words, checked_context = words[:1], prefix + words[:1]
        elif words and name in {'sh', 'bash', 'zsh', 'dash', 'ksh'}:
            script = next((i + 1 for i, arg in enumerate(words[1:], 1)
                           if arg.startswith('-') and 'c' in arg and not arg.startswith('--')), None)
            if script is not None and script < len(words):
                nested = command_segments(words[script], depth + 1)
                checked_words = words[:script] + words[script + 1:]
                checked_context = prefix + checked_words
            else:
                nested = []
        else:
            nested = []
        # Assignment-only segments still affect command lookup and environment.
        # Only a top-level command's '&&' successor is known to run next; nested and child commands are not chained.
        result.append((checked_words, checked_context, redirect, altered, and_then and not nested and not depth
                       and position + 1 < len(segments)))
        result.extend((inner, prefix + context, redir, changed, False)
                      for inner, context, redir, changed, _ in nested)
    for _, child, argument in children:
        result.extend(command_segments(child, depth + 1, argument))
    return result


# Runtime control files (hooks.json, config.toml, auth.json) are write destinations that write-guard protects.
TRUST_TERMS = ('trusted-folders', 'folder-profiles', 'set_trusted', 'use_profile', 'save_draft', 'draft.save')
# Pointing Codex at another home starts it without the rendered hooks.
CODEX_HOME_ASSIGNMENT = re.compile(r'(?<![\w$])codex_home=')
PWD_REFERENCE = re.compile(r'\$PWD(?![A-Za-z_0-9])|\$\{PWD\}')
LEADING_PWD = re.compile(r'^(?:\$PWD(?![A-Za-z_0-9])|\$\{PWD\})(?=/|$)')
SCANNER_TERMS = ('local/scripts/git-hooks', 'pre-push-scan')
ORCA_CLI = {'orca', '$ORCA_CLI_COMMAND', '${ORCA_CLI_COMMAND:-orca}'}


@lru_cache(maxsize=1)
def write_protection():
    spec = importlib.util.spec_from_file_location('write_guard', Path(__file__).with_name('write-guard.py'))
    protection = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(protection)
    return protection


@lru_cache(maxsize=128)
def repository_control_paths(cwd: Path):
    paths = subprocess.run(['git', '-C', str(cwd), 'rev-parse', '--path-format=absolute',
                            '--git-path', 'hooks', '--git-path', 'info', '--git-path', 'config'],
                           capture_output=True, text=True)
    roots = [Path(line) for line in paths.stdout.splitlines()] if paths.returncode == 0 else []
    config = subprocess.run(['git', '-C', str(cwd), 'config', '--path', '--get', 'core.hooksPath'],
                            capture_output=True, text=True)
    if config.returncode not in (0, 1):
        raise ValueError('cannot resolve core.hooksPath')
    if config.returncode == 0:
        hooks = Path(config.stdout.strip()).expanduser()
        if not hooks.is_absolute():
            repo = subprocess.run(['git', '-C', str(cwd), 'rev-parse', '--show-toplevel'],
                                  capture_output=True, text=True, check=True)
            hooks = Path(repo.stdout.strip()) / hooks
        roots.append(hooks)
    return tuple(roots), paths.returncode == 0


def unresolved_path(raw: str) -> bool:
    expanded = re.sub(r'\$\{HOME\}|\$HOME(?![A-Za-z_0-9])', lambda _: str(Path.home()), raw)
    return any(char in expanded for char in ('$', '`', '*', '?', '[', '{'))


@lru_cache(maxsize=512)
def write_target_reason(raw: str, cwd: Path, ancestors: bool = False):
    expanded = re.sub(r'\$\{HOME\}|\$HOME(?![A-Za-z_0-9])', lambda _: str(Path.home()), raw)
    if unresolved_path(raw):
        return 'cannot resolve shell write destination'
    path = Path(expanded).expanduser()
    if not path.is_absolute():
        path = cwd / path
    protection = write_protection()
    roots = (Path(__file__).resolve().parents[3], Path.home() / '.spellbook')
    files = protection.fixed_files(cwd, path)
    # Resolve before normalizing too: a symlink followed by .. follows shell filesystem semantics.
    paths = (Path(os.path.normpath(path)), path.resolve())
    # A long prose argument (for example a prompt) is not a destination: the filesystem refuses one of its
    # components, so any write to it fails the same way. Skip the remaining stat()-based checks, which would
    # crash, only when that is proven: a written component over NAME_MAX, the whole absolute path under the
    # smallest common PATH_MAX (so a relative write from cwd cannot succeed where this lookup fails), and
    # lstat failing with ENAMETOOLONG. Every other case runs all checks or fails closed.
    refused = False
    if (any(len(os.fsencode(part)) > 255 for part in path.parts)
            and len(os.fsencode(str(path))) < 1024):
        try:
            os.lstat(path)
        except OSError as error:
            refused = error.errno == errno.ENAMETOOLONG
    if any(protection.protected(candidate, roots, files)
           or any(protection.folded(candidate) == protection.folded(root.resolve()) for root in roots)
           for candidate in paths):
        return 'protected Git or harness write destination'
    if refused:
        return None
    control_paths, resolved_gitdir = repository_control_paths(cwd)
    if ancestors:
        protected_paths = [*files, *control_paths, Path.home() / '.config/git',
                           *(root / source for root in roots for source in protection.SOURCE_DIRS)]
        for candidate in paths:
            if candidate.is_dir() and (candidate / '.git').exists():
                return 'ancestor of repository Git controls'
            prefix = protection.folded(candidate)
            if any(protection.folded(control)[:len(prefix)] == prefix
                   for target in protected_paths for control in (target.absolute(), target.resolve())):
                return 'ancestor of a protected Git or harness control path'
            if any(protection.protected(candidate / suffix, roots, files)
                   for suffix in ('secret-scan.yml', 'workflows/secret-scan.yml')):
                return 'ancestor of the protected CI scan workflow'
            if not candidate.is_file() and protection.protected(candidate / 'claude/full/settings.json', roots, files):
                return 'ancestor of protected runtime configuration'
    alias_files = files + tuple(control for control in control_paths if not control.is_dir())
    alias_directories = tuple(control.resolve() for control in control_paths if control.is_dir())
    if protection.protected_alias(path, cwd, roots, alias_files, alias_directories):
        return 'hardlink alias to a protected Git or harness control file'
    if not resolved_gitdir and not Path(expanded).is_absolute():
        parts = tuple(part.casefold() for part in Path(os.path.normpath(expanded)).parts)
        if any(part in {'.git', 'hooks', 'info', 'config', 'config.worktree', 'commondir'} for part in parts):
            return 'cannot resolve repository Git internals for relative operand'
    for candidate in paths:
        for directory in control_paths:
            for root in (directory.absolute(), directory.resolve()):
                prefix = protection.folded(root)
                if protection.folded(candidate)[:len(prefix)] == prefix:
                    return 'protected repository Git write destination'
    return None


# Commands that write to their operands: an unresolved operand fails closed. Any other command has only its literal
# operands checked, so a read such as `pdfinfo "$f"` passes; a writer missing here is an accepted residual.
WRITING_COMMANDS = {'rm', 'rmdir', 'mv', 'cp', 'ln', 'link', 'unlink', 'install', 'chmod', 'chown', 'chgrp', 'chflags',
                    'touch', 'truncate', 'mkdir', 'mkfifo', 'tee', 'dd', 'rsync', 'ditto', 'tar', 'bsdtar', 'unzip',
                    'zip', 'gzip', 'gunzip', 'cpio', 'patch', 'shred', 'xattr', 'setfacl', 'curl', 'wget', 'sed',
                    'perl', 'awk', 'gawk', 'git', 'sh', 'bash', 'zsh', 'dash', 'ksh', 'source', '.'}

READ_ONLY = {'cat', 'less', 'head', 'tail', 'grep', 'rg', 'wc', 'ls', 'stat', 'file', 'diff',
             'echo', 'printf', 'ps', 'pgrep', 'tr', 'cmp', 'jq', 'printenv'}


def readonly_sed(words):
    """Only recognize literal, non-executing sed scripts; unknown syntax is not read-only."""
    scripts, positional = [], []
    index = 1
    while index < len(words):
        word = words[index]
        if word in {'-e', '--expression'}:
            index += 1
            if index == len(words):
                return False
            scripts.append(words[index])
        elif word.startswith('--expression='):
            scripts.append(word.split('=', 1)[1])
        elif word.startswith('-e') and len(word) > 2:
            scripts.append(word[2:])
        elif re.fullmatch(r'-[nEr]+', word) or word in {'--quiet', '--silent', '--regexp-extended', '--'}:
            pass
        elif word.startswith('-'):
            return False   # -i, -f and unrecognized options can write or hide commands.
        else:
            positional.append(word)
        index += 1
    if not scripts:
        if not positional:
            return False
        scripts.append(positional[0])
    for script in scripts:
        # Accept simple addressed print/delete/quit commands and plain substitutions only.
        for command in script.split(';'):
            command = re.sub(r'^\s*(?:[0-9$]+(?:,[0-9$]+)?)?\s*', '', command)
            if re.fullmatch(r'[pdqnNhHgGx=]\s*', command):
                continue
            match = re.fullmatch(r's([^A-Za-z0-9\s\\])(.*?)\1(.*?)\1([gIp0-9]*)\s*', command)
            if not match or '\\' in match.group(2) + match.group(3):
                return False
    return True


def readonly_command(words):
    if not words:
        return True
    name = Path(words[0]).name.casefold()
    if name in READ_ONLY:
        # These commands have options that execute helpers or write output files.
        unsafe = {'less': ('-o', '-O', '--log-file', '--LOG-FILE'),
                  'rg': ('--pre', '--hostname-bin'),
                  'file': ('-C', '--compile'),
                  'diff': ('--output',)}
        return not any(word == option or word.startswith(option + '=')
                       or (len(option) == 2 and word.startswith('-') and not word.startswith('--')
                           and option[1] in word[1:])
                       for word in words[1:] for option in unsafe.get(name, ()))
    if words == ['xargs', '-I{}', 'echo', '{}']:
        return True
    if name == 'sed':
        return readonly_sed(words)
    if name == 'find':
        return not any(word in FIND_MUTATORS for word in find_expression_tokens(words))
    if name == 'git':
        index = git_invocation(words, Path.cwd())[0]
        if index == len(words):
            return False
        action, args = words[index], words[index + 1:]
        if action == 'config':
            return config_request(args)[0]
        if action in {'show', 'log', 'diff', 'status', 'ls-files', 'ls-tree', 'rev-parse'}:
            return not any(word == '--output' or word.startswith('--output=') for word in args)
        if action == 'submodule':
            # Global submodule flags precede the action; other actions can write.
            subcommand = next((i for i, arg in enumerate(args) if arg not in {'--quiet', '-q'}), len(args))
            return subcommand < len(args) and args[subcommand] in {'status', 'summary'}
        if action == 'remote':
            return bool(args) and all(arg in {'-v', '--verbose'} for arg in args)
        if action == 'branch':
            # --list can be combined with write flags, so recognize only listing options.
            flags = {'--list', '-a', '--all', '-r', '--remotes', '-v', '-vv', '--verbose',
                     '--no-color', '--color', '--no-column', '--ignore-case', '--omit-empty'}
            valued = ('--format=', '--sort=', '--color=', '--column=')
            return '--list' in args and all(not arg.startswith('-') or arg in flags
                                            or arg.startswith(valued) for arg in args)
        return False
    return False


REMOTE_REPOSITORY = re.compile(r'(?:[A-Za-z][A-Za-z0-9+.-]*://|[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:)[^\s]+')
CLONE_PATH_OPTIONS = {'--separate-git-dir', '--template', '--reference', '--reference-if-able'}
# The plugin source, and the per-harness copies bin/build renders, which installed sessions run.
HANDOFF_LAUNCHERS = tuple(Path('catalog/plugins/spells') / launcher for launcher in (
    'plugins/spell/skills/handoff/scripts/continue.sh',
    'build/claude/spell/skills/handoff/scripts/continue.sh',
    'build/codex/spell/skills/spell-handoff/scripts/continue.sh'))


def runs_handoff_launcher(words):
    """`bash <absolute path to an installed handoff continue.sh> ...`: bash only reads that script."""
    if len(words) < 2 or words[0] != 'bash':
        return False
    raw = re.sub(r'\$\{HOME\}|\$HOME(?![A-Za-z_0-9])', lambda _: str(Path.home()), words[1])
    if any(char in raw for char in ('$', '`', '*', '?', '[', '{')):
        return False
    script = Path(raw).expanduser()
    if not script.is_absolute():
        return False
    folded = write_protection().folded
    return any(folded(script.resolve()) == folded((root / launcher).resolve())
               for root in (Path(__file__).resolve().parents[3], Path.home() / '.spellbook')
               for launcher in HANDOFF_LAUNCHERS)


# Orca's default plugin folder, the same location engine/spellbook_lib/path_shim.py uses for Orca homes.
ORCA_PLUGINS = ('Library', 'Application Support', 'orca', 'plugins')
ENSEMBLE_SUBCOMMANDS = {'status', 'role', 'delegate', 'brief', 'kickoff', 'tasks', 'broadcast', 'send', 'wait',
                        'board', 'close', 'help'}


def runs_agent_team(words):
    """`<Orca ensemble plugin>/bin/agent-team <subcommand> ['<json>']`: the argument is JSON data, not a path.

    Narrow on purpose: the resolved binary must be named agent-team, sit in a bin directory under the
    Orca plugins folder of this user, and the first argument must be a known subcommand."""
    if len(words) < 2 or Path(words[0]).name != 'agent-team' or words[1] not in ENSEMBLE_SUBCOMMANDS:
        return False
    raw = re.sub(r'\$\{HOME\}|\$HOME(?![A-Za-z_0-9])', lambda _: str(Path.home()), words[0])
    if any(char in raw for char in ('$', '`', '*', '?', '[', '{')):
        return False
    binary = Path(raw).expanduser()
    if not binary.is_absolute():
        return False
    resolved = binary.resolve()
    plugins = Path.home().joinpath(*ORCA_PLUGINS).resolve()
    return resolved.name == 'agent-team' and resolved.parent.name == 'bin' and plugins in resolved.parents


PLACING_COMMANDS = {'cp', 'mv', 'install', 'ln'}


def target_directory(args):
    for index, arg in enumerate(args):
        if arg == '-t':
            return args[index + 1] if index + 1 < len(args) else None
        if arg.startswith('--') and arg != '--' and '--target-directory'.startswith(arg.split('=', 1)[0]):
            if '=' in arg:
                return arg.split('=', 1)[1]
            return args[index + 1] if index + 1 < len(args) else None
        if arg.startswith('-t') and len(arg) > 2:
            return arg[2:]
    return None


def placed_paths(args):
    """Copying, moving or linking into a directory writes <directory>/<source name> for each source."""
    directory = target_directory(args)
    plain = [arg for arg in args if not arg.startswith('-') and arg != directory]
    if directory is None:
        directory, plain = (plain[-1], plain[:-1]) if len(plain) > 1 else (None, [])
    names = [Path(source.rstrip('/')).name for source in plain]
    # A source name held in a variable is accepted variable indirection (guards threat model).
    return [os.path.join(directory, name) for name in names if directory and name and not unresolved_path(name)]


def command_path_operands(words):
    """Conservatively treat arguments, option values and attached short values as paths."""
    if not words or readonly_command(words) or runs_agent_team(words):
        return []
    name = Path(words[0]).name.casefold()
    args = words[1:]
    if runs_handoff_launcher(words):
        args = words[2:]   # The launcher's own arguments keep the generic check below.
    if name == 'find':
        return find_path_operands(words)
    if name == 'rsync':
        paths, option_paths, index = [], [], 0
        while index < len(args):
            arg = args[index]
            key = arg.split('=', 1)[0]
            short_temp = re.fullmatch(r'-[A-Za-z]*T(.*)', arg)   # -T DIR, also inside a short cluster.
            if key in RSYNC_PATH_OPTIONS or short_temp:
                if key in RSYNC_PATH_OPTIONS and '=' in arg:
                    value = arg.split('=', 1)[1]
                elif short_temp and short_temp.group(1):
                    value = short_temp.group(1)
                else:
                    index += 1
                    if index == len(args):
                        raise ValueError('missing rsync path option value')
                    value = args[index]
                option_paths.append(('-T' if short_temp else key, value))
            elif not arg.startswith('-'):
                paths.append(arg)
            index += 1
        destination = paths[-1] if paths else None
        resolved = []   # Logs, batches, backup/temp dirs and file lists are all checked.
        for key, value in option_paths:
            if key not in RSYNC_DESTINATION_RELATIVE or value.startswith(('/', '~', '$HOME', '${HOME}')):
                resolved.append(value)
            elif destination is None:
                raise ValueError('cannot resolve rsync destination-relative directory')
            elif not re.match(r'^[^/]*:', destination):   # A remote destination keeps these dirs remote.
                resolved.append(os.path.join(destination, value))   # Relative dirs live under the destination.
        removes = any(arg in {'--remove-source-files', '--remove-sent-files'} for arg in args)
        return resolved + (paths if removes else paths[-1:])
    if name == 'git':
        index = 1
        while index < len(words) and words[index].startswith('-'):
            index += 2 if words[index] in {'-C', '-c', '--git-dir', '--work-tree', '--namespace', '--config-env'} else 1
        if index < len(words) and (words[index] in {'checkout', 'restore', 'checkout-index'}
                                  or (words[index] == 'reset' and '--hard' in words[index + 1:])):
            return []   # Revision replacement is checked against the protected workflow separately.
        if index < len(words) and words[index] == 'clone':
            # The remote repository is read; a value of a path option stays checked.
            args = [word for position, word in enumerate(args)
                    if not (REMOTE_REPOSITORY.match(word)
                            and (position == 0 or args[position - 1] not in CLONE_PATH_OPTIONS))]
        if index < len(words) and words[index] in {'commit', 'notes', 'tag'}:
            # Message, author and input-file option values are data, not write operands.
            kept, skip = [], False
            for word in args:
                if skip:
                    skip = False
                    continue
                if word.split('=', 1)[0] in LONG_VALUE_OPTIONS:
                    skip = '=' not in word
                    continue
                if word.startswith('-') and not word.startswith('--'):
                    letters = word[1:]
                    value = next((i for i, letter in enumerate(letters) if letter in VALUE_OPTIONS), None)
                    if value is not None:
                        skip = value == len(letters) - 1
                        continue
                kept.append(word)
            args = kept
    if name == 'dd':
        return [arg[3:] for arg in args if arg.startswith('of=')]
    # Normal copies only read sources; linking copies expose writable aliases.
    if name == 'cp' and not any((arg.startswith('--') and arg != '--'
                                and any(option.startswith(arg.split('=', 1)[0])
                                        for option in ('--link', '--symbolic-link'))) or
                               (arg.startswith('-') and not arg.startswith('--') and set(arg[1:]) & {'l', 's'})
                               for arg in args):
        directory = target_directory(args)
        return ([directory] if directory else [arg for arg in args if not arg.startswith('-')][-1:]) + placed_paths(args)
    result = [] if name not in PLACING_COMMANDS else placed_paths(args)
    for arg in args:
        if '=' in arg:
            result.append(arg.split('=', 1)[1])
        elif arg.startswith('--') or arg == '-':
            continue
        elif arg.startswith('-'):
            if len(arg) > 2:
                result.append(arg[2:])
        else:
            result.append(arg)
    if name == 'sed':
        for arg in args:
            if not arg.startswith('-'):
                result.extend(shlex.split(arg))
    if name not in WRITING_COMMANDS:
        result = [operand for operand in result if not unresolved_path(operand)]
    return result


# Trace variables that are settings, not output destinations.
TRACE_SETTINGS = re.compile(r'GIT_TRACE2?_(?:BARE|REDACT|CURL_NO_DATA|BRIEF|EVENT_NESTING|EVENT_BRIEF|PERF_BRIEF|'
                            r'ENV_VARS|CONFIG_PARAMS|MAX_FILES|DST_DEBUG)')
WRAPPED_UNINSPECTED = {'sh', 'bash', 'zsh', 'dash', 'ksh', 'eval', 'xargs', 'find', 'rsync'}


def wrapped_git_words(words):
    """An unfamiliar wrapper can still run a later git word: return it so the Git policies see it."""
    if not words or Path(words[0]).name.casefold() == 'git' or readonly_command(words):
        return []
    for index in range(1, len(words)):
        name = Path(words[index]).name.casefold()
        if name == 'git':
            return words[index:]
        if name in WRAPPED_UNINSPECTED and index + 1 < len(words):
            raise ValueError(f'{name} behind an unfamiliar wrapper cannot be inspected; run it directly')
    return []


def trace_targets(assignments, git_words):
    """GIT_TRACE* and trace2.*target values that name files are write destinations."""
    values = [value for key, separator, value in (word.partition('=') for word in assignments)
              if separator and key.startswith('GIT_TRACE') and not TRACE_SETTINGS.fullmatch(key)]
    for words in git_words:
        if Path(words[0]).name.casefold() != 'git':
            continue
        for key, value, option in git_invocation(words, Path.cwd())[2]:
            if re.fullmatch(r'trace2\..*target', key, re.I):
                if option == '--config-env':
                    raise ValueError('cannot resolve trace2 target from --config-env')
                values.append(value)
    return [re.sub(r'^af_unix:(?:stream:|dgram:)?', '', value) for value in values
            if value.casefold() not in {'', '0', '1', 'true', 'false', 'yes', 'no', 'on', 'off'}
            and not re.fullmatch(r'[2-9]|10', value)]   # Booleans and file descriptors are not paths.


def env_chdir_destination(prefix):
    """Return (requested, directory) for env -C/--chdir in a wrapper prefix.

    directory is None when a chdir was requested but the value is missing or not a
    usable literal. requested is False when env did not chdir.
    """
    requested, destination = False, None
    index = 0
    while index < len(prefix):
        word = prefix[index]
        if re.match(r'^[A-Za-z_][A-Za-z_0-9]*=', word):
            index += 1
            continue
        if Path(word).name.casefold() != 'env':
            index += 1
            continue
        index += 1
        flags = {'-i', '--ignore-environment', '-0', '--null', '-v', '--debug'}
        valued = {'-u', '--unset', '-C', '--chdir', '-S', '--split-string'}
        while index < len(prefix):
            option = prefix[index]
            if re.match(r'^[A-Za-z_][A-Za-z_0-9]*=', option):
                index += 1
                continue
            if option == '--' or not option.startswith('-') or option == '-':
                break
            index += 1
            key, equal, attached = option.partition('=')
            cluster = (re.fullmatch(r'-[A-Za-z]{2,}', option)
                       and all(f'-{letter}' in flags for letter in option[1:]))
            if option in flags or cluster:
                continue
            short = next((flag for flag in valued if len(flag) == 2 and option.startswith(flag)
                          and len(option) > 2 and not option.startswith('--')), None)
            if key in valued and not equal:
                if index == len(prefix):
                    return True, None
                value = prefix[index]
                index += 1
            elif key in valued:
                value = attached
            elif short:
                key, value = short, option[2:]
            else:
                break
            if key in {'-C', '--chdir'}:
                requested, destination = True, value
    return requested, destination


def reason(command: str):
    commands = command_segments(command)
    altered = any(changed for _, _, _, changed, _ in commands)
    if altered and any(words and words[0] in ORCA_CLI for words, *_ in commands):
        return 'Orca CLI command lookup changed; cannot treat its arguments as literal data'
    git_present = any(words and Path(words[0]).name == 'git' for words, *_ in commands)
    # The commit check reads the index before anything runs, so it cannot see an index replaced earlier in this call.
    actions = {words[index] for words, *_ in commands if words and Path(words[0]).name.casefold() == 'git'
               for index in [git_invocation(words, Path.cwd())[0]] if index < len(words)}
    if actions & RECORDING_ACTIONS and actions & INDEX_REPLACING_ACTIONS:
        return 'index replacement and a recorded commit in one call cannot be checked; run them as separate calls'
    # Keep possible directories across branches and nested commands; never execute shell code.
    working_dirs = {Path(guard_common.command_cwd or os.getcwd()).resolve()}
    unknown_directory = False
    # Any editor assignment in the command, exported or prefixed, counts for every Git segment.
    editor_override = any(word.partition('=')[0] in EDITOR_ENV and '=' in word
                          for words, context, *_ in commands
                          for word in context[:len(context) - len(words)] + (
                              words[1:] if words and words[0] in {'export', 'declare', 'typeset', 'readonly', 'local'} else []))
    # A leading $PWD is the directory the segment runs in, so it resolves like a relative path. Only when the
    # command never names PWD otherwise: an assignment, export, read or ${PWD:-...} leaves it unresolved.
    pwd_resolves = command.count('PWD') == len(PWD_REFERENCE.findall(command))
    # In a 'cd DIR && ...' chain, each command runs only in DIR, as with git -C DIR.
    chained_dirs = None
    for words, context, redirect, _, and_then in commands:
        segment_dirs = chained_dirs or working_dirs
        chained_dirs = chained_dirs if and_then else None
        prefix = context[:len(context) - len(words)] if words else context
        name = Path(words[0]).name.casefold() if words else ''
        assignments = prefix + (words[1:] if name in {'export', 'readonly', 'declare', 'typeset', 'local'} else [])
        if any(re.match(r'^CDPATH=', word) for word in assignments):
            unknown_directory = True
        unknown_chdir = False
        chdir_requested, chdir_destination = env_chdir_destination(prefix)
        if chdir_requested:
            if chdir_destination is None:
                unknown_directory = unknown_chdir = True
            else:
                destination = re.sub(r'\$\{HOME\}|\$HOME(?![A-Za-z_0-9])',
                                     lambda _: str(Path.home()), chdir_destination)
                if (destination.startswith(('-', '+'))
                        or any(char in destination for char in ('$', '`', '*', '?', '[', '{'))):
                    unknown_directory = unknown_chdir = True
                else:
                    # env -C only affects this command, not a later && segment.
                    segment_dirs = {(cwd / Path(destination).expanduser()).resolve()
                                    for cwd in segment_dirs}
        elif (any(word in {'--chdir', '-D'} or word.startswith('--chdir=') for word in context)
              or (any(Path(word).name == 'env' for word in prefix) and '-C' in prefix)):
            unknown_directory = unknown_chdir = True
        name = Path(words[0]).name.casefold() if words else ''
        navigation = name in {'cd', 'pushd', 'popd'}
        if navigation:
            chained_dirs = None
            unknown_directory |= bool(os.environ.get('CDPATH'))
            args = [arg for arg in words[1:] if arg not in {'--', '-L', '-P', '-e'}]
            destination = args[0] if args else '~'
            destination = re.sub(r'\$\{HOME\}|\$HOME(?![A-Za-z_0-9])', lambda _: str(Path.home()), destination)
            if (name == 'popd' or (name == 'pushd' and not args) or len(args) > 1
                    or destination.startswith(('-', '+'))
                    or any(char in destination for char in ('$', '`', '*', '?', '[', '{'))):
                unknown_directory = True
            else:
                path = Path(destination).expanduser()
                targets = {(cwd / path).resolve() for cwd in segment_dirs}
                working_dirs.update(targets)
                if and_then and not unknown_directory:
                    chained_dirs = targets
                if len(working_dirs) > 32:
                    unknown_directory = True
        literal_orca = bool(words and words[0] in ORCA_CLI and not altered)
        operands = [] if navigation or literal_orca else command_path_operands(words)
        found = environment_command_reason(words, context, git_present)
        if found:
            return found
        found = command_reason(shlex.join(context), words, literal_orca, redirect)
        if found:
            return found
        if name == 'xargs':
            xargs_mutations(words, [])   # No literal pipeline expansion: stdin/file input is unresolved.
        git_words = [candidate for candidate in (words, wrapped_git_words(words)) if candidate]
        if git_words and unknown_chdir:
            return 'cannot resolve working directory for Git policy checks'
        for candidate in git_words:
            found = git_editor_message_reason(candidate, editor_override)
            if found:
                return found
            for cwd in segment_dirs:
                for policy in (git_policy_reason, git_worktree_revision_reason, git_message_file_reason,
                               git_commit_workflow_reason, git_update_index_reason):
                    found = policy(candidate, cwd)
                    if found:
                        return found
        traces = trace_targets(assignments, git_words)
        for target in redirect + operands + traces:
            if pwd_resolves:
                target = LEADING_PWD.sub('.', target)
            expanded = re.sub(r'\$\{HOME\}|\$HOME(?![A-Za-z_0-9])', lambda _: str(Path.home()), target)
            if unknown_directory and not Path(expanded).expanduser().is_absolute():
                return 'cannot resolve working directory for protected shell operand'
            for cwd in segment_dirs:
                found = write_target_reason(target, cwd, destructive_ancestors(words))
                if found:
                    return found
    return None


def command_reason(command: str, words: list[str], literal_orca: bool, redirect: list[str]):
    name = Path(words[0]).name.casefold() if words else ''
    found = command_config(words, shlex.split(command))
    if found:
        return found
    if name == 'gh' and words[1:3] == ['alias', 'set'] and '--shell' in words[3:]:
        return 'shell aliases can hide guarded commands'
    text = normalized(command).casefold()
    if name in ORCA_PROCESS and ORCA_NAME.search(text):
        return "Orca restarts and quits are owner-only: run spellbook orca in your own terminal"
    owner_words = words
    if re.fullmatch(r"python(?:[0-9.]+)?", name):
        owner_words = next((words[i:] for i in range(1, len(words))
                            if not words[i].startswith('-')), [])
    owner_change = (len(owner_words) > 1 and Path(owner_words[0]).name.casefold() == 'spellbook'
                    and owner_words[1].casefold() in OWNER_CHANGE)
    scanner_protected = (not literal_orca and any(term in text for term in SCANNER_TERMS)) or any(
        term in normalized(target).casefold() for target in redirect for term in SCANNER_TERMS)
    if scanner_protected:
        return "the private push scanner is owner-only; it runs automatically from the pre-push hook"
    matched = ({term for term in TRUST_TERMS if term in text}
               if not literal_orca and not readonly_command(words) else set()) | {
        term for target in redirect for term in TRUST_TERMS if term in normalized(target).casefold()}
    if owner_change or matched:
        return "trust changes are owner-only: run spellbook trust in your own terminal"
    if not literal_orca and CODEX_HOME_ASSIGNMENT.search(text):
        return "redirecting CODEX_HOME is owner-only: it starts Codex without the rendered guards"
    if ((NO_VERIFY.search(command) or NO_VERIFY.search(normalized(command)))
            and (not literal_orca or any(NO_VERIFY.match(arg) for arg in words[1:]))):
        return "--no-verify skips the git hooks"
    if commit_skips_hooks(command) or alias_skips_hooks(command):
        return "git commit -n skips the git hooks"
    if changes_hooks_path(command):
        return "changing core.hooksPath or pre-push configuration is owner-only"
    if GIT_CONFIG_ENV.search(command) or GIT_CONFIG_ENV.search(normalized(command)):
        return "GIT_CONFIG_* variables can override protected git configuration"
    switch = SWITCH.search(command)
    if switch:
        return f"{switch.group(1).upper()} switches a harness check off"
    if ci_skip_message_text(command, words):
        return 'the commit or PR text contains a workflow-skip directive; CI scans are required'
    if denied_message_text(command):
        return "the commit or PR text matches local/commit-message-deny (for example an AI co-author or generated-with line)"
    return None


def check(command: str):
    found = reason(command)
    if not found:
        return None
    return (
        f"Blocked by git-hooks-guard: {found} (policy-guards.md, Commits). Fix what the hook reports instead; "
        "if a check is wrong, ask the user to run the command themselves."
    )


def main() -> int:
    return run_guard(check)


if __name__ == "__main__":
    sys.exit(main())
