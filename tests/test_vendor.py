import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'engine'))
from spellbook_lib import vendor
from spellbook_lib.tree_sha import digest_of


class VendorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'engine/vendors').mkdir(parents=True)
        self.source = self.root / 'fake'
        self.source.mkdir()
        (self.source / 'SKILL.md').write_text('reviewed fake skill\n')
        self.pin = digest_of(self.source)

    def install(self, pin=None, final=None):
        manifest = self.root / 'engine/vendors/skills-cli.skills'
        manifest.write_text('fake/repo\tdemo\t' + (pin or self.pin) +
                            ('\t' + final if final else '') + '\n')
        with patch.object(vendor, 'confirm_owner_change'), patch.object(vendor, 'fetch_skill', return_value=self.source):
            vendor.install(self.root)
        return self.root / 'catalog/skills/demo'

    def test_local_source_and_idempotence(self):
        dest = self.install()
        self.assertEqual(digest_of(dest), self.pin)
        self.assertEqual(digest_of(self.install()), self.pin)

    def test_mismatch_preserves_old_install(self):
        dest = self.install()
        with self.assertRaisesRegex(ValueError, 'digest'):
            self.install('0' * 64)
        self.assertEqual(digest_of(dest), self.pin)
        self.assertTrue(self.source.exists())

    def test_patch_and_final_digest(self):
        patches = self.root / 'engine/patches/skills-cli'
        patches.mkdir(parents=True)
        (patches / 'demo.patch').write_text('--- a/demo/SKILL.md\n+++ b/demo/SKILL.md\n@@ -1 +1 @@\n-reviewed fake skill\n+patched fake skill\n')
        (self.source / 'SKILL.md').write_text('patched fake skill\n')
        final = digest_of(self.source)
        (self.source / 'SKILL.md').write_text('reviewed fake skill\n')
        self.assertEqual(digest_of(self.install(final=final)), final)
        with self.assertRaisesRegex(ValueError, 'digest'):
            self.install(final='0' * 64)
        self.assertEqual(digest_of(self.root / 'catalog/skills/demo'), final)

    def test_owner_gate_precedes_fetch(self):
        with patch.object(vendor, 'confirm_owner_change', side_effect=ValueError('owner-only')), patch.object(vendor, 'fetch_skill') as fetch:
            with self.assertRaisesRegex(ValueError, 'owner-only'):
                vendor.install(self.root)
            fetch.assert_not_called()

    def test_failed_fetch_preserves_existing_tree(self):
        dest = self.install()
        with patch.object(vendor, 'confirm_owner_change'), patch.object(vendor, 'fetch_skill', side_effect=ValueError('offline')):
            with self.assertRaisesRegex(ValueError, 'offline'):
                vendor.install(self.root)
        self.assertEqual(digest_of(dest), self.pin)

    def test_digest_covers_symlinks_and_executable_bits(self):
        file = self.source / 'SKILL.md'
        file.chmod(0o755)
        executable = digest_of(self.source)
        self.assertNotEqual(executable, self.pin)
        link = self.source / 'link'
        link.symlink_to('SKILL.md')
        linked = digest_of(self.source)
        self.assertNotEqual(linked, executable)
        link.unlink()
        link.symlink_to('elsewhere')
        self.assertNotEqual(digest_of(self.source), linked)

    def test_tool_bucket_and_failed_patch_cleanup(self):
        (self.root / 'engine/vendors/skills.buckets').write_text('demo\tclaude\treason\n')
        self.install()
        dest = self.root / 'catalog/skills/demo/claude'
        self.assertEqual(digest_of(dest), self.pin)
        patches = self.root / 'engine/patches/skills-cli'
        patches.mkdir(parents=True)
        (patches / 'demo.patch').write_text('invalid patch\n')
        with self.assertRaisesRegex(ValueError, 'patch failed'):
            self.install(final=self.pin)
        self.assertEqual(digest_of(dest), self.pin)

    def test_package_bytes_verified_before_use(self):
        import hashlib
        import json
        import subprocess
        archive = self.root / 'fake.tgz'
        archive.write_bytes(b'local archive fixture')
        result = subprocess.CompletedProcess([], 0, json.dumps([{'filename': archive.name}]).encode())
        with patch.object(vendor, 'run', return_value=result):
            pin = hashlib.sha256(archive.read_bytes()).hexdigest()
            self.assertEqual(vendor.package('fake', '1', pin, self.root), archive)
            with self.assertRaisesRegex(ValueError, 'integrity mismatch'):
                vendor.package('fake', '1', '0' * 64, self.root)

    def test_ecc_and_impeccable_local_packages(self):
        import shutil
        import tarfile
        import io
        import json
        manifests = self.root / 'engine/vendors'
        (manifests / 'ecc.conf').write_text('ECC_VERSION=1\nECC_SHA256=fake\n')
        (manifests / 'ecc.allow').write_text('skill\tdemo\tclaude,codex\nagent\tignored\tclaude\n')
        (manifests / 'skills.buckets').write_text('impeccable\tclaude\treason\nimpeccable\tcodex\treason\n')
        (manifests / 'impeccable.conf').write_text('IMPECCABLE_VERSION=1\nIMPECCABLE_INTEGRITY=fake\n')
        (manifests / 'installed.trees').write_text(f'demo\t{self.pin}\nimpeccable/claude\t{self.pin}\nimpeccable/codex\t{self.pin}\n')
        archive = self.root / 'ecc.tgz'
        with tarfile.open(archive, 'w:gz') as tar:
            tar.add(self.source, arcname='package/skills/demo')
            for name, data in [('package/package.json', json.dumps({'name': 'fake-impeccable', 'bin': {'impeccable': 'cli.js'}}).encode()), ('package/cli.js', b'// fake binary')]:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        def fake_run(args, home):
            self.assertEqual(args[0], 'node')
            self.assertTrue(Path(args[1]).is_file())
            for tool in ('.claude', '.agents'):
                dest = home / tool / 'skills/impeccable'
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(self.source, dest)
        with patch.object(vendor, 'confirm_owner_change'), patch.object(vendor, 'package', return_value=archive), patch.object(vendor, 'run', side_effect=fake_run):
            vendor.install(self.root)
        for name in ('demo', 'impeccable/claude', 'impeccable/codex'):
            self.assertEqual(digest_of(self.root / 'catalog/skills' / name), self.pin)

    def test_installer_environment_uses_temporary_tool_homes(self):
        import os
        import subprocess
        with patch.dict(os.environ, {'CODEX_HOME': '/live', 'CLAUDE_CONFIG_DIR': '/live'}), patch.object(subprocess, 'run') as execute:
            vendor.run(['fake'], self.root)
        env = execute.call_args.kwargs['env']
        self.assertEqual(env['CODEX_HOME'], str(self.root / '.codex'))
        self.assertEqual(env['CLAUDE_CONFIG_DIR'], str(self.root / '.claude'))
        self.assertEqual(env['npm_config_ignore_scripts'], 'true')
        self.assertEqual(env['NPM_CONFIG_IGNORE_SCRIPTS'], 'true')

    def test_escaping_symlink_rejected_without_replacing_old_tree(self):
        dest = self.install()
        (self.source / 'escape').symlink_to('../outside')
        pin = digest_of(self.source)
        with self.assertRaisesRegex(ValueError, 'symlink.*outside'):
            self.install(pin)
        self.assertEqual(digest_of(dest), self.pin)

    def test_unpinned_dependencies_fail_before_execution(self):
        import io
        import json
        import tarfile
        archive = self.root / 'installer.tgz'
        for field in ('dependencies', 'optionalDependencies', 'peerDependencies'):
            with tarfile.open(archive, 'w:gz') as tar:
                data = json.dumps({'name': 'fixture', 'version': '1', field: {'unsafe': '^1'}, 'bin': {'fixture': 'cli.js'}}).encode()
                info = tarfile.TarInfo('package/package.json')
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            with patch.object(vendor, 'run') as execute:
                with self.assertRaisesRegex(ValueError, 'unbundled or unpinned dependencies'):
                    vendor.execute_package(archive, 'fixture', [], self.root)
                execute.assert_not_called()

    def test_atomic_swap_rolls_back_on_publish_error(self):
        import os
        dest = self.install()
        (self.source / 'SKILL.md').write_text('new verified skill')
        new_pin = digest_of(self.source)
        replace = os.replace
        def fail_publish(source, target):
            if Path(target) == dest and Path(source).name == 'demo':
                raise OSError('publish failed')
            return replace(source, target)
        with patch.object(vendor.os, 'replace', side_effect=fail_publish):
            with self.assertRaisesRegex(OSError, 'publish failed'):
                self.install(new_pin)
        self.assertEqual(digest_of(dest), self.pin)

    def test_staging_excludes_unpinned_finder_metadata(self):
        (self.source / '.DS_Store').write_bytes(b'finder metadata')
        nested = self.source / 'nested'
        nested.mkdir()
        (nested / '.DS_Store').write_bytes(b'more finder metadata')
        pin = digest_of(self.source)
        dest = self.install(pin)
        self.assertEqual(digest_of(dest), pin)
        self.assertTrue((dest / 'nested').is_dir())
        self.assertEqual(list(dest.rglob('.DS_Store')), [])
        self.assertTrue((self.source / '.DS_Store').exists())

    def test_install_summary(self):
        import contextlib
        import io
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.install()
            self.install()
        self.assertEqual(output.getvalue().splitlines(), ['installed 1, unchanged 0, skipped 0',
                                                         'installed 0, unchanged 1, skipped 0'])
