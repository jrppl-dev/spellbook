import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'engine'))
from spellbook_lib.trust import read_trusted, set_trusted


class ReadTrusted(unittest.TestCase):
    def test_missing_file_is_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(read_trusted(Path(directory)), frozenset())

    def test_comments_relative_paths_and_canonical_absolute_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'local').mkdir()
            project = root / 'project#name'
            project.mkdir()
            alias = root / 'alias'
            alias.symlink_to(project, target_is_directory=True)
            (root / 'local/trusted-folders').write_text(
                f'  # comment\n\nrelative/path\n~/relative\n  {project}  \n{alias}\n{root}/missing/../other\n')
            self.assertEqual(read_trusted(root), frozenset((project.resolve(), (root / 'other').resolve())))

    def test_inline_hash_is_part_of_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'local').mkdir()
            path = root / 'project # literal hash'
            (root / 'local/trusted-folders').write_text(str(path) + '\n')
            self.assertEqual(read_trusted(root), frozenset((path.resolve(),)))


class UpdateTrusted(unittest.TestCase):
    def setUp(self):
        hook = patch("spellbook_lib.trust.confirm_owner_change")
        hook.start()
        self.addCleanup(hook.stop)

    def test_owner_mutators_do_not_accept_confirmation_override(self):
        import inspect
        from spellbook_lib.folder_profiles import use_profile
        from spellbook_lib.draft import save
        for operation in (set_trusted, use_profile, save):
            with self.subTest(operation=operation.__name__):
                self.assertNotIn('confirm', inspect.signature(operation).parameters)

    def test_updates_preserve_comments_order_blank_lines_and_unrelated_entries(self):
        with tempfile.TemporaryDirectory(prefix='.trust-', dir=ROOT) as directory:
            root = Path(directory).resolve()
            (root / 'local').mkdir()
            existing = root / 'z-project'
            added = root / 'a-project'
            existing.mkdir()
            added.mkdir()
            alias = root / 'alias'
            alias.symlink_to(existing, target_is_directory=True)
            original = f'# owner notes\n{existing}\n\n  # keep this comment\n{alias}\nrelative/path\n'
            path = root / 'local/trusted-folders'
            path.write_text(original)
            set_trusted(root, added, True)
            self.assertEqual(path.read_text(), original + str(added) + '\n')
            set_trusted(root, added, True)
            self.assertEqual(path.read_text(), original + str(added) + '\n')
            set_trusted(root, existing, False)
            self.assertEqual(path.read_text(), f'# owner notes\n\n  # keep this comment\nrelative/path\n{added}\n')
            self.assertEqual(read_trusted(root), frozenset((added,)))

    def test_append_preserves_unterminated_last_line(self):
        with tempfile.TemporaryDirectory(prefix='.trust-', dir=ROOT) as directory:
            root = Path(directory).resolve()
            (root / 'local').mkdir()
            project = root / 'project'
            project.mkdir()
            path = root / 'local/trusted-folders'
            path.write_text('# keep without newline')
            set_trusted(root, project, True)
            self.assertEqual(path.read_text(), f'# keep without newline\n{project}\n')
