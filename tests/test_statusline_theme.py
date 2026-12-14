from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'engine'))
from spellbook_lib.statusline_theme import active_theme, available_themes, set_theme  # noqa: E402


def create_harness(folder: str) -> Path:
    root = Path(folder)
    for scope, piece, theme in (('catalog', 'default', 'matrix'), ('catalog', 'default', 'fallout'),
                                ('local', 'mine', 'neon')):
        themes = root / scope / 'statusline' / piece / 'themes'
        themes.mkdir(parents=True, exist_ok=True)
        (themes / f'{theme}.sh').write_text('')
    return root


class StatuslineTheme(unittest.TestCase):
    def test_lists_themes_from_catalog_and_local_pieces(self):
        with tempfile.TemporaryDirectory() as folder:
            root = create_harness(folder)
            (root / 'catalog/statusline/default/themes/Bad Name.sh').write_text('')
            self.assertEqual(available_themes(root), ['fallout', 'matrix', 'neon'])

    def test_default_when_nothing_saved(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(active_theme(create_harness(folder)), 'matrix')

    def test_set_saves_the_name(self):
        with tempfile.TemporaryDirectory() as folder:
            root = create_harness(folder)
            set_theme(root, 'fallout')
            self.assertEqual((root / 'state/statusline-theme').read_text(), 'fallout\n')
            self.assertEqual(active_theme(root), 'fallout')

    def test_unknown_or_invalid_name_leaves_choice_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            root = create_harness(folder)
            set_theme(root, 'neon')
            for name in ('missing', '../matrix', 'Matrix', ''):
                with self.assertRaisesRegex(ValueError, 'available: fallout, matrix, neon'):
                    set_theme(root, name)
            self.assertEqual((root / 'state/statusline-theme').read_text(), 'neon\n')

    def test_stale_or_invalid_saved_name_reads_as_default(self):
        with tempfile.TemporaryDirectory() as folder:
            root = create_harness(folder)
            (root / 'state').mkdir()
            for saved in ('gone\n', '../x\n', ''):
                (root / 'state/statusline-theme').write_text(saved)
                self.assertEqual(active_theme(root), 'matrix')

    def test_cli_lists_themes_and_rejects_unknown(self):
        # The CLI works on its own install, so this only reads; switching is covered above on a temporary root.
        result = subprocess.run([sys.executable, str(ROOT / 'engine/spellbook'), 'theme'],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('fallout', result.stdout)
        self.assertRegex(result.stdout, r'(?m)^[* ] matrix$')
        result = subprocess.run([sys.executable, str(ROOT / 'engine/spellbook'), 'theme', 'missing'],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("unknown status line theme 'missing'", result.stderr)
