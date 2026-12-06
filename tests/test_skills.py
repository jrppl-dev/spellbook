import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'engine'))
from spellbook_lib.profile import load_profile
from spellbook_lib.skills import link_skills


class SkillStore(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Path(self.temp.name).resolve()
        for name in ('tdd', 'grilling', 'research', 'caveman', 'impeccable/claude', 'impeccable/codex', 'context-budget/claude'):
            skill = self.store / name
            skill.mkdir(parents=True)
            (skill / 'SKILL.md').write_text('---\nname: x\n---\n\nabcdefgh')

    def test_profiles_link_only_selected_skills_and_reconcile(self):
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory) / 'skills'
            for name, expected in [('full', {'tdd', 'grilling', 'research', 'caveman'}),
                                   ('partial', {'tdd', 'research'}), ('vanilla', set())]:
                with self.subTest(profile=name):
                    profile = load_profile(ROOT / 'profiles' / f'{name}.toml')
                    selected = {skill: self.store / skill for skill in profile.skills}
                    link_skills(selected, dest, 'claude')
                    self.assertEqual({p.name for p in dest.iterdir()}, expected)
                    for skill in expected:
                        self.assertTrue((dest / skill).is_symlink())
                        self.assertTrue((dest / skill / 'SKILL.md').is_file())
                    before = {p.name: p.lstat().st_mtime_ns for p in dest.iterdir()}
                    link_skills(selected, dest, 'claude')
                    self.assertEqual(before, {p.name: p.lstat().st_mtime_ns for p in dest.iterdir()})

    def test_tool_variants_and_missing_variant(self):
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory) / 'skills'
            for tool in ('claude', 'codex'):
                link_skills({'impeccable': self.store / 'impeccable'}, dest, tool)
                self.assertEqual((dest / 'impeccable').resolve(), self.store / 'impeccable' / tool)
            from spellbook_lib.skills import SkillError
            with self.assertRaisesRegex(SkillError, 'context-budget.*codex'):
                link_skills({'context-budget': self.store / 'context-budget'}, dest, 'codex')

    def test_preserves_regular_entries_and_refuses_conflicts_before_mutation(self):
        from spellbook_lib.skills import SkillError
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory)
            (dest / 'notes').write_text('keep')
            (dest / 'stale').symlink_to(dest / 'missing')
            (dest / 'tdd').mkdir()
            with self.assertRaisesRegex(SkillError, 'tdd.*non-link'):
                link_skills({'tdd': self.store / 'tdd'}, dest, 'claude')
            self.assertTrue((dest / 'stale').is_symlink())
            link_skills({}, dest, 'claude')
            self.assertEqual((dest / 'notes').read_text(), 'keep')
            self.assertTrue((dest / 'tdd').is_dir())
            self.assertFalse((dest / 'stale').is_symlink())

    def test_refuses_symlink_destination(self):
        from spellbook_lib.skills import SkillError
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'foreign').mkdir()
            (root / 'skills').symlink_to(root / 'foreign', target_is_directory=True)
            with self.assertRaisesRegex(SkillError, 'skills.*symlink'):
                link_skills({}, root / 'skills', 'claude')

    def test_costs_split_frontmatter_from_body_and_count_bytes(self):
        from spellbook_lib.skills import SkillCost, skill_costs, SkillError
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # Frontmatter (including delimiters) is 16 bytes; body is 8 UTF-8 bytes.
            (root / 'SKILL.md').write_bytes(b'---\nname: x\n---\n\n' + 'éééé'.encode())
            self.assertEqual(skill_costs({'x': root}, 'claude'), [SkillCost('x', 4, 2)])
            (root / 'SKILL.md').write_bytes(b'abcdefgh')
            self.assertEqual(skill_costs({'x': root}, 'claude'), [SkillCost('x', 0, 2)])
            (root / 'SKILL.md').write_bytes(b'---\nname: x\n')
            with self.assertRaisesRegex(SkillError, 'SKILL.md.*frontmatter'):
                skill_costs({'x': root}, 'claude')
            self.assertEqual(skill_costs({}, 'claude'), [])

    def test_profile_selections_costs_with_local_fixtures(self):
        from spellbook_lib.skills import skill_costs
        for name, expected in [('full', (16, 8)), ('partial', (8, 4)), ('vanilla', (0, 0))]:
            with self.subTest(profile=name):
                profile = load_profile(ROOT / 'profiles' / f'{name}.toml')
                costs = skill_costs({skill: self.store / skill for skill in profile.skills}, 'claude')
                self.assertEqual((sum(c.meta_tokens for c in costs), sum(c.body_tokens for c in costs)), expected)

    def test_spells_source_is_portable(self):
        import tomllib
        descriptor = tomllib.loads((ROOT / 'catalog/plugins/spells.toml').read_text())
        self.assertEqual(descriptor, {'name': 'spells', 'source': {'path': 'spells'},
                                      'marketplace': 'spell', 'plugins': ['spell'],
                                      'prepare': ['bin/skills-sync', '--claude-if-stale']})

    def test_invalid_selection_leaves_existing_links_intact(self):
        from spellbook_lib.skills import SkillError
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory)
            (dest / 'stale').symlink_to(dest / 'missing')
            for name in ('missing', '../outside'):
                with self.subTest(name=name), self.assertRaisesRegex(SkillError, name):
                    link_skills({name: self.store / 'missing'}, dest, 'claude')
                self.assertTrue((dest / 'stale').is_symlink())

    def test_costs_choose_the_tool_variant_before_shared_content(self):
        from spellbook_lib.skills import SkillCost, skill_costs
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'variant-only'
            for tool, body in [('claude', b'abcdefgh'), ('codex', b'abcdefghijkl')]:
                (source / tool).mkdir(parents=True)
                (source / tool / 'SKILL.md').write_bytes(body)
            for shared in (False, True):
                if shared:
                    (source / 'SKILL.md').write_bytes(b'abcd')
                for tool, expected in [('claude', 2), ('codex', 3)]:
                    with self.subTest(tool=tool, shared=shared):
                        self.assertEqual(skill_costs({'variant-only': source}, tool),
                                         [SkillCost('variant-only', 0, expected)])
            self.assertEqual(skill_costs({'shared': self.store / 'tdd'}, 'codex')[0].name, 'shared')

    def test_costs_reject_unavailable_tool_variant(self):
        from spellbook_lib.skills import SkillError, skill_costs
        with self.assertRaisesRegex(SkillError, 'context-budget.*codex'):
            skill_costs({'context-budget': self.store / 'context-budget'}, 'codex')

    def test_tracked_skill_boundary(self):
        import subprocess
        paths = subprocess.check_output(['git', '-C', str(ROOT), 'ls-files', '--', 'catalog/skills'], text=True).splitlines()
        self.assertEqual({Path(path).parts[2] for path in paths}, {'caveman', 'speak', 'README.md', '.gitignore'})
        # The allowlist must agree with the tracked first-party directories.
        for name in ('caveman', 'speak'):
            result = subprocess.run(['git', '-C', str(ROOT), 'check-ignore', '--no-index', f'catalog/skills/{name}/new-file'], capture_output=True)
            self.assertEqual(result.returncode, 1)
