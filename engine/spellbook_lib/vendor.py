"""Owner-only, isolated vendor installation; reviewed tree pins are authoritative."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import subprocess
import tarfile
import tempfile

from .owner import confirm_owner_change
from .profile import NAME
from .tree_sha import digest_of


def rows(path):
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip() and not line.lstrip().startswith('#'):
                yield line.split('\t')


def config(path):
    return dict(line.strip().split('=', 1) for line in path.read_text().splitlines()
                if line.strip() and not line.lstrip().startswith('#'))


def run(args, home, **kwargs):
    env = dict(os.environ, HOME=str(home), DISABLE_TELEMETRY='1', DO_NOT_TRACK='1',
               XDG_CONFIG_HOME=str(home / '.config'), XDG_DATA_HOME=str(home / '.local/share'),
               CLAUDE_CONFIG_DIR=str(home / '.claude'), CODEX_HOME=str(home / '.codex'),
               npm_config_ignore_scripts='true', NPM_CONFIG_IGNORE_SCRIPTS='true')
    try:
        return subprocess.run(args, cwd=home, env=env, check=True, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
    except subprocess.CalledProcessError as error:
        raise ValueError(f'vendor command failed: {args[0]} (exit {error.returncode})') from error


def package(name, version, integrity, home):
    """Fetch without lifecycle scripts; verify the actual archive before executing."""
    home.mkdir(parents=True, exist_ok=True)
    result = run(['npm', 'pack', '--ignore-scripts', '--json', f'{name}@{version}'], home)
    archive = home / json.loads(result.stdout)[0]['filename']
    data = archive.read_bytes()
    if integrity.startswith('sha512-'):
        actual = 'sha512-' + base64.b64encode(hashlib.sha512(data).digest()).decode()
    else:
        actual = hashlib.sha256(data).hexdigest()
    if actual != integrity:
        raise ValueError(f'{name}: package integrity mismatch')
    return archive


def execute_package(archive, binary, args, home):
    """Execute only dependency-free archives, without npm dependency resolution.

    Deliberately fail closed for bundled/shrinkwrapped dependencies until a
    recursive integrity verifier exists. Optional and peer dependencies count.
    """
    with tarfile.open(archive) as tar:
        manifest = json.load(tar.extractfile('package/package.json'))
        if any(manifest.get(field) for field in
               ('dependencies', 'optionalDependencies', 'peerDependencies')):
            raise ValueError(f'{binary}: unbundled or unpinned dependencies; vendor execution disabled '
                             '(requires a reviewed dependency-free archive or a committed integrity lock)')
        with tempfile.TemporaryDirectory(prefix='verified-package-', dir=home) as temp:
            tar.extractall(temp, filter='data')
            root = Path(temp) / 'package'
            entry = manifest.get('bin', {})
            entry = entry.get(binary) if isinstance(entry, dict) else entry
            if not isinstance(entry, str) or not (root / entry).resolve().is_relative_to(root.resolve()):
                raise ValueError(f'{binary}: invalid package binary')
            return run(['node', str(root / entry), *args], home)


def fetch_skill(repo, name, home, manifests):
    cfg = config(manifests / 'skills-cli.conf')
    archive = home / 'cli.tgz'
    if not archive.exists():
        fetched = package('skills', cfg['SKILLS_CLI_VERSION'], cfg['SKILLS_CLI_INTEGRITY'], home)
        fetched.rename(archive)
    target = home / '.agents/skills' / name
    remove(target)
    execute_package(archive, 'skills', ['add', repo, '--skill', name, '-g', '-a',
                                      'codex', '-y', '--copy'], home)
    return target


def remove(path):
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def validate_links(root):
    boundary = root.resolve()
    for current, directories, files in os.walk(root, followlinks=False):
        for name in directories + files:
            path = Path(current) / name
            if path.is_symlink():
                try:
                    inside = path.resolve().is_relative_to(boundary)
                except (OSError, RuntimeError):
                    inside = False
                if not inside:
                    raise ValueError(f'{name}: symlink points outside skill')


def copy_regular(source, dest):
    if not stat.S_ISREG(os.lstat(source).st_mode):
        raise ValueError(f'{Path(source).name}: special file refused')
    # Refuse a file swapped for a link or FIFO between inspection and opening.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(source, flags), 'rb') as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError(f'{Path(source).name}: special file refused')
        with open(dest, 'wb') as output:
            shutil.copyfileobj(stream, output)
    os.chmod(dest, stat.S_IMODE(metadata.st_mode))
    os.utime(dest, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
    return dest


def install_tree(source, dest, upstream, final, patch=None, file_pin=None):
    """Verify privately beside the destination; publish by rename with rollback."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.vendor-stage-', dir=dest.parent) as temp:
        workspace = Path(temp)
        staged = workspace / dest.name
        shutil.copytree(source, staged, symlinks=True, copy_function=copy_regular,
                        ignore=shutil.ignore_patterns(".DS_Store"))
        validate_links(staged)
        actual = (hashlib.sha256((staged / 'SKILL.md').read_bytes()).hexdigest()
                  if file_pin else digest_of(staged))
        if actual != upstream:
            raise ValueError(f'{dest.name}: upstream digest mismatch; previous install preserved')
        if patch:
            result = subprocess.run(['patch', '--batch', '--fuzz=0', '-p1', '-d', str(workspace), '-i', str(patch)],
                                    stdin=subprocess.DEVNULL, capture_output=True)
            if result.returncode:
                raise ValueError(f'{dest.name}: patch failed; previous install preserved')
        validate_links(staged)
        if digest_of(staged) != final:
            raise ValueError(f'{dest.name}: final digest mismatch; previous install preserved')
        if dest.is_dir() and not dest.is_symlink() and digest_of(dest) == final:
            return False
        previous = workspace / '.previous'
        had_previous = dest.exists() or dest.is_symlink()
        if had_previous:
            os.replace(dest, previous)
        try:
            os.replace(staged, dest)
        except Exception:
            if had_previous:
                os.replace(previous, dest)
            raise

    return True

def install(root: Path):
    confirm_owner_change(root)
    manifests = root / 'engine/vendors'
    patches = root / 'engine/patches/skills-cli'
    store = root / 'catalog/skills'
    counts = [0, 0, 0]
    def publish(*args, **kwargs):
        changed = install_tree(*args, **kwargs)
        counts[0 if changed else 1] += 1
    buckets = {}
    for name, tool, *_ in rows(manifests / 'skills.buckets'):
        buckets.setdefault(name, []).append(tool)
    final_pins = dict(rows(manifests / 'installed.trees'))

    def destinations(name):
        return [store / name / tool for tool in buckets.get(name, [])] or [store / name]

    with tempfile.TemporaryDirectory(prefix='spellbook-vendor-') as temp:
        home = Path(temp)
        for repo, name, upstream, *patched in rows(manifests / 'skills-cli.skills'):
            # Our maintained fork stays in version control.
            if name in ('caveman', 'speak'):
                print(f'spellbook vendor install: skipped {name}: maintained in version control')
                counts[2] += 1
                continue
            source = fetch_skill(repo, name, home, manifests)
            patch = patches / f'{name}.patch'
            if patch.exists() and not patched:
                raise ValueError(f'{name}: patch requires a final tree pin')
            for dest in destinations(name):
                publish(source, dest, upstream, patched[0] if patched else upstream,
                             patch if patch.exists() else None)
        if (manifests / 'skills-cli.conf').exists():
            name = 'find-skills'
            cfg = config(manifests / 'skills-cli.conf')
            source = fetch_skill('vercel-labs/skills', name, home, manifests)
            publish(source, store / name, cfg['SKILLS_FIND_SHA256'], final_pins[name],
                         patches / 'find-skills.patch', file_pin=True)
        if (manifests / 'ecc.conf').exists():
            names = [name for kind, name, *_ in rows(manifests / 'ecc.allow') if kind == 'skill']
            cfg = config(manifests / 'ecc.conf')
            archive = package('ecc-universal', cfg['ECC_VERSION'], cfg['ECC_SHA256'], home / 'ecc')
            with tarfile.open(archive) as tar:
                tar.extractall(home / 'ecc/source', filter='data')
            for name in names:
                for dest in destinations(name):
                    pin = final_pins[str(dest.relative_to(store))]
                    publish(home / 'ecc/source/package/skills' / name, dest, pin, pin)
        if (manifests / 'impeccable.conf').exists():
            cfg = config(manifests / 'impeccable.conf')
            archive = package('impeccable', cfg['IMPECCABLE_VERSION'], cfg['IMPECCABLE_INTEGRITY'], home / 'impeccable-pkg')
            execute_package(archive, 'impeccable', ['install', '--providers=claude,codex', '--scope=global'], home)
            for tool, tool_home in [('claude', '.claude'), ('codex', '.agents')]:
                pin = final_pins[f'impeccable/{tool}']
                publish(home / tool_home / 'skills/impeccable', store / 'impeccable' / tool, pin, pin)

    print(f'installed {counts[0]}, unchanged {counts[1]}, skipped {counts[2]}')


def seed(root: Path, source: Path) -> int:
    """Adopt installed vendor trees offline, checking only private staged copies."""
    confirm_owner_change(root)
    source = source.resolve(strict=True)
    if source.is_relative_to((root / 'catalog').resolve()):
        raise ValueError('vendor seed source is inside this harness catalog')
    if not source.is_dir():
        raise ValueError('vendor seed source must be a skill-store directory')
    manifests = root / 'engine/vendors'
    buckets = {}
    for name, tool, *_ in rows(manifests / 'skills.buckets'):
        buckets.setdefault(name, []).append(tool)
    pins = {}
    for _, name, upstream, *patched in rows(manifests / 'skills-cli.skills'):
        final = patched[0] if patched else upstream
        for key in ([f'{name}/{tool}' for tool in buckets.get(name, [])] or [name]):
            pins[key] = final
    pins.update(rows(manifests / 'installed.trees'))
    legacy = any((source / bucket).is_dir() for bucket in ('shared', 'claude', 'codex'))
    counts = [0, 0, 0]
    failed = False
    for key, pin in sorted(pins.items()):
        parts = key.split('/')
        if parts[0] in ('caveman', 'speak'):
            print(f'spellbook vendor seed: skipped {key}: maintained in version control')
            counts[2] += 1
            continue  # Maintained skills are never replaced by vendor data.
        try:
            if (len(parts) not in (1, 2) or not NAME.fullmatch(parts[0]) or
                    (len(parts) == 2 and parts[1] not in ('claude', 'codex'))):
                raise ValueError('invalid skill pin path')
            if legacy:
                origin = source / (parts[1] if len(parts) == 2 else 'shared') / parts[0]
            else:
                origin = source / key
            changed = install_tree(origin, root / 'catalog/skills' / key, pin, pin)
            counts[0 if changed else 1] += 1
        except (ValueError, OSError, shutil.Error) as error:
            print(f'spellbook vendor seed: skipped {key}: {error}', file=sys.stderr)
            counts[2] += 1
            failed = True
    print(f'installed {counts[0]}, unchanged {counts[1]}, skipped {counts[2]}')
    return int(failed)
