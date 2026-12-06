import contextlib
import io
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'engine'))
from spellbook_lib import vendor
from spellbook_lib.tree_sha import digest_of


class VendorSeed(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'new'
        self.manifests = self.root / 'engine/vendors'
        self.manifests.mkdir(parents=True)
        self.source = Path(self.temp.name) / 'old-skills'
        self.skill = self.source / 'shared/demo'
        self.skill.mkdir(parents=True)
        (self.skill / 'SKILL.md').write_text('already patched skill\n')
        self.pin = digest_of(self.skill)
        # The pristine pin differs: seed must select the final pin.
        (self.manifests / 'skills-cli.skills').write_text(f'fake/repo\tdemo\t{"0" * 64}\t{self.pin}\n')
        self.dest = self.root / 'catalog/skills/demo'

    def seed(self, source=None):
        self.messages = io.StringIO()
        with patch.object(vendor, 'confirm_owner_change'), patch.object(vendor, 'run', side_effect=AssertionError('must not execute')), patch.object(vendor, 'package', side_effect=AssertionError('must not fetch')), patch.object(vendor.subprocess, 'run', side_effect=AssertionError('must not execute')), contextlib.redirect_stderr(self.messages):
            return vendor.seed(self.root, source or self.source)

    def test_installs_final_pin_and_hashes_only_staged_copy(self):
        real = vendor.digest_of
        checked = []
        def staged_only(path):
            self.assertTrue(Path(path).is_relative_to(self.root / 'catalog'))
            self.assertNotEqual(Path(path), self.dest)
            checked.append(path)
            return real(path)
        with patch.object(vendor, 'digest_of', side_effect=staged_only):
            self.assertEqual(self.seed(), 0)
        self.assertEqual(len(checked), 2)
        self.assertEqual(digest_of(self.dest), self.pin)

    def test_mismatch_skips_preserves_old_and_continues(self):
        shutil.copytree(self.skill, self.dest)
        (self.skill / 'SKILL.md').write_text('modified source')
        good = self.source / 'shared/other'
        shutil.copytree(self.dest, good)
        with (self.manifests / 'skills-cli.skills').open('a') as stream:
            stream.write(f'fake/repo\tother\t{self.pin}\n')
        self.assertEqual(self.seed(), 1)
        self.assertEqual(digest_of(self.dest), self.pin)
        self.assertEqual(digest_of(self.root / 'catalog/skills/other'), self.pin)
        self.assertIn('skipped demo', self.messages.getvalue())
        self.assertIn('digest mismatch', self.messages.getvalue())

    def test_find_skills_extra_file_rejected_by_full_tree_pin(self):
        find = self.source / 'shared/find-skills'
        shutil.copytree(self.skill, find)
        (self.manifests / 'installed.trees').write_text(f'find-skills\t{self.pin}\n')
        (find / 'extra').write_text('not reviewed')
        self.assertEqual(self.seed(), 1)
        self.assertFalse((self.root / 'catalog/skills/find-skills').exists())
        self.assertIn('skipped find-skills', self.messages.getvalue())

    def test_catalog_source_refused_after_canonical_resolution(self):
        catalog = self.root / 'catalog'
        catalog.mkdir()
        alias = self.source.parent / 'alias'
        alias.symlink_to(catalog)
        for source in (catalog, alias):
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, 'inside.*catalog'):
                self.seed(source)

    def test_escape_and_special_file_skipped(self):
        (self.skill / 'escape').symlink_to('../outside')
        self.assertEqual(self.seed(), 1)
        self.assertIn('symlink', self.messages.getvalue())
        (self.skill / 'escape').unlink()
        os.mkfifo(self.skill / 'pipe')
        self.assertEqual(self.seed(), 1)
        self.assertIn('special file', self.messages.getvalue())
        self.assertFalse(self.dest.exists())

    def test_provider_variants_and_catalog_shaped_source(self):
        for tool in ('claude', 'codex'):
            shutil.copytree(self.skill, self.source / tool / 'impeccable')
        (self.manifests / 'installed.trees').write_text(''.join(f'impeccable/{tool}\t{self.pin}\n' for tool in ('claude', 'codex')))
        self.assertEqual(self.seed(), 0)
        # A separate catalog-shaped store is also supported.
        other_store = self.source.parent / 'other-catalog'
        shutil.copytree(self.root / 'catalog/skills', other_store)
        self.assertEqual(self.seed(other_store), 0)
        for tool in ('claude', 'codex'):
            self.assertEqual(digest_of(self.root / 'catalog/skills/impeccable' / tool), self.pin)

    def test_owner_gate_runs_before_reading_source(self):
        with patch.object(vendor, 'confirm_owner_change', side_effect=ValueError('owner-only')) as gate:
            with self.assertRaisesRegex(ValueError, 'owner-only'):
                vendor.seed(self.root, self.source / 'missing')
            gate.assert_called_once_with(self.root)

    def test_cli_forwards_source_and_nonzero_status(self):
        import runpy
        main = runpy.run_path(str(ROOT / 'engine/spellbook'))['main']
        with patch.object(vendor, 'seed', return_value=1) as seed:
            self.assertEqual(main(['vendor', 'seed', '--from', str(self.source)]), 1)
            seed.assert_called_once_with(ROOT, self.source)

    def test_maintained_skills_not_replaced(self):
        (self.manifests / 'installed.trees').write_text('caveman\t' + '0' * 64 + '\nspeak\t' + '0' * 64 + '\n')
        own = self.root / 'catalog/skills/caveman'
        own.mkdir(parents=True)
        (own / 'SKILL.md').write_text('maintained skill')
        self.assertEqual(self.seed(), 0)
        self.assertEqual((own / 'SKILL.md').read_text(), 'maintained skill')

    def test_seed_summary_and_unchanged(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(self.seed(), 0)
            self.assertEqual(self.seed(), 0)
        self.assertEqual(output.getvalue().splitlines(), ['installed 1, unchanged 0, skipped 0',
                                                         'installed 0, unchanged 1, skipped 0'])
