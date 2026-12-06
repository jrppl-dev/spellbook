import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))
from spellbook_lib.resolve import Active, ResolveError, resolve, resolve_profile


class Resolve(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='.t2-', dir=Path(__file__).resolve().parents[1])
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve() / 'home'
        self.global_root = self.home / '.spellbook'
        (self.global_root / 'local').mkdir(parents=True)
        (self.global_root / 'catalog/hooks/guards').mkdir(parents=True)
        (self.global_root / 'catalog/settings').mkdir()
        (self.global_root / 'catalog/settings/permissions.json').write_text('{}')
        self.project = self.home / 'project'
        self.cwd = self.project / 'src'
        self.cwd.mkdir(parents=True)

    def trust(self, *paths):
        (self.global_root / 'local/trusted-folders').write_text('\n'.join(map(str, paths)))

    def shipped_profiles(self):
        shipped = Path(__file__).resolve().parents[1]
        for name in ('catalog', 'profiles'):
            shutil.copytree(shipped / name, self.global_root / name, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns('skills') if name == 'catalog' else None)
        for skill in ('tdd', 'grilling', 'research', 'caveman'):
            source = self.global_root / 'catalog/skills' / skill
            source.mkdir(parents=True)
            (source / 'SKILL.md').write_text('test skill\n')

    def test_shipped_profiles_resolve_with_owner_local_personal_pieces(self):
        self.shipped_profiles()
        personal = self.global_root / 'local/rules/personal'
        personal.mkdir(parents=True)
        settings = self.global_root / 'local/settings/personal.json'
        settings.parent.mkdir(parents=True)
        settings.write_text('{}')
        for path in sorted((self.global_root / 'profiles').glob('*.toml')):
            with self.subTest(profile=path.stem):
                result = resolve_profile(Active(self.global_root, 'global'), path.stem, self.global_root)
                self.assertEqual(result.profile.name, path.stem)
                if path.stem == 'full':
                    self.assertEqual(result.pieces['rules']['personal'], personal)
                    self.assertEqual(result.pieces['settings']['personal'], settings)
                    self.assertIn('caveman', result.pieces['skills'])
                    for hook in ('pr-comment-guard', 'self-review'):
                        self.assertEqual(result.pieces['hooks'][hook], self.global_root / 'catalog/hooks' / hook)

    def test_global_full_statusline_in_trusted_project_uses_global_piece(self):
        self.shipped_profiles()
        (self.global_root / 'local/rules/personal').mkdir(parents=True)
        settings = self.global_root / 'local/settings/personal.json'
        settings.parent.mkdir(parents=True)
        settings.write_text('{}')
        project_piece = self.project / '.spellbook/local/statusline/default'
        project_piece.mkdir(parents=True)
        (project_piece / 'claude.json').write_text('untrusted command')
        self.trust(self.project)
        active = resolve(self.cwd, self.global_root, self.home)
        self.assertEqual(active.scope, 'project')
        result = resolve_profile(active, 'full', self.global_root)
        self.assertEqual(result.profile.statusline, 'default')
        self.assertEqual(result.pieces['statusline'], {
            'default': self.global_root / 'catalog/statusline/default'})

    def test_project_statusline_selection_rejected_in_public_and_private_profiles(self):
        for store in ('profiles', 'local/profiles'):
            with self.subTest(store=store):
                folder = self.project / '.spellbook' / store
                folder.mkdir(parents=True, exist_ok=True)
                (folder / 'full.toml').write_text('tools=["claude"]\nstatusline="default"')
                with self.assertRaisesRegex(ResolveError, 'statusline.*global-only'):
                    resolve_profile(Active(self.project / '.spellbook', 'project'), 'full', self.global_root)
                (folder / 'full.toml').unlink()

    def test_full_names_missing_owner_local_personal_pieces(self):
        self.shipped_profiles()
        personal = self.global_root / 'local/rules/personal'
        settings = self.global_root / 'local/settings/personal.json'
        for kind, missing in (('rules', personal), ('settings', settings)):
            with self.subTest(kind=kind):
                with self.assertRaises(ResolveError) as caught:
                    resolve_profile(Active(self.global_root, 'global'), 'full', self.global_root)
                self.assertIn(f"missing {kind} 'personal'", str(caught.exception))
                self.assertIn(str(missing), str(caught.exception))
                if kind == 'rules':
                    personal.mkdir(parents=True)

    def test_core_is_global_catalog_only_with_override_notices(self):
        from contextlib import redirect_stderr
        import io
        self.shipped_profiles()
        project = self.project / '.spellbook'
        for root, store in ((project, 'catalog'), (project, 'local'), (self.global_root, 'local')):
            (root / store / 'rules/core').mkdir(parents=True)
        errors = io.StringIO()
        with redirect_stderr(errors):
            result = resolve_profile(Active(project, 'project'), 'partial', self.global_root)
        self.assertEqual(result.pieces['rules']['core'], self.global_root / 'catalog/rules/core')
        for path in (project / 'catalog/rules/core', project / 'local/rules/core',
                     self.global_root / 'local/rules/core'):
            self.assertIn(str(path), errors.getvalue())
        self.assertIn('ignored', errors.getvalue())

    def test_global_without_project_install(self):
        active = resolve(self.cwd, self.global_root, self.home)
        self.assertEqual((active.root, active.scope, active.ignored), (self.global_root, 'global', ()))

    def test_skips_untrusted_and_selects_nearest_trusted(self):
        outer = self.project / '.spellbook'
        inner = self.cwd / '.spellbook'
        outer.mkdir()
        inner.mkdir()
        (inner / 'profiles').write_text('not a directory: must never be read')
        self.trust(self.project)
        active = resolve(self.cwd, self.global_root, self.home)
        self.assertEqual((active.root, active.scope, active.ignored), (outer, 'project', (inner,)))
        self.trust(self.project, self.cwd)
        self.assertEqual(resolve(self.cwd, self.global_root, self.home).root, inner)

    def test_home_is_exclusive_even_if_trusted(self):
        self.trust(self.home, self.home.parent)
        self.assertEqual(resolve(self.home, self.global_root, self.home).scope, 'global')
        self.assertEqual(resolve(self.cwd, self.global_root, self.home).ignored, ())

    def test_symlink_cwd_uses_real_project_trust(self):
        harness = self.project / '.spellbook'
        harness.mkdir()
        alias = self.home / 'alias'
        alias.symlink_to(self.cwd, target_is_directory=True)
        self.trust(self.project)
        self.assertEqual(resolve(alias, self.global_root, self.home).root, harness)

    def test_symlink_harness_cannot_borrow_project_trust(self):
        target = self.home / 'elsewhere' / '.spellbook'
        target.mkdir(parents=True)
        harness = self.project / '.spellbook'
        harness.symlink_to(target, target_is_directory=True)
        self.trust(self.project)
        self.assertEqual(resolve(self.cwd, self.global_root, self.home).scope, 'global')
        self.trust(target.parent)
        rejected = resolve(self.cwd, self.global_root, self.home)
        self.assertEqual((rejected.scope, rejected.ignored), ('global', (harness,)))

    def test_outside_home_and_global_alias(self):
        outside = self.home.parent / 'outside'
        outside.mkdir()
        harness = outside / '.spellbook'
        harness.mkdir()
        self.trust(outside)
        self.assertEqual(resolve(outside, self.global_root, self.home).root, harness)
        harness.rmdir()
        harness.symlink_to(self.global_root, target_is_directory=True)
        self.trust(self.home)
        self.assertEqual(resolve(outside, self.global_root, self.home).scope, 'global')

    def test_profile_and_pieces_local_first_fallback_and_global_guards(self):
        local = self.project / '.spellbook'
        for root in (local, self.global_root):
            (root / 'profiles').mkdir(parents=True)
            (root / 'catalog/skills/demo').mkdir(parents=True)
            (root / 'catalog/skills/demo/SKILL.md').write_text('demo')
            (root / 'catalog/hooks/guards').mkdir(parents=True, exist_ok=True)
        (self.global_root / 'profiles/full.toml').write_text('tools=["claude"]\nskills=["demo"]\nhooks=["guards"]')
        active = Active(local, 'project')
        result = resolve_profile(active, 'full', self.global_root)
        self.assertEqual(result.pieces['skills']['demo'], local / 'catalog/skills/demo')
        self.assertEqual(result.pieces['hooks']['guards'], self.global_root / 'catalog/hooks/guards')
        (local / 'profiles/full.toml').write_text('tools=["codex"]')
        self.assertEqual(resolve_profile(active, 'full', self.global_root).profile.tools, ('codex',))

    def test_private_rules_shadow_catalog_with_project_before_global(self):
        project = self.project / '.spellbook'
        for root in (self.global_root, project):
            (root / 'profiles').mkdir(parents=True)
            (root / 'profiles/full.toml').write_text('tools=["claude"]\nrules=["private"]\nhooks=["boot"]')
            (root / 'catalog/hooks/boot').mkdir(parents=True)
        private = self.global_root / 'local/rules/private'
        private.mkdir(parents=True)
        (private / 'rule.md').write_text('private')
        active = Active(project, 'project')
        self.assertEqual(resolve_profile(active, 'full', self.global_root).pieces['rules']['private'], private)
        catalog = self.global_root / 'catalog/rules/private'
        catalog.mkdir(parents=True)
        self.assertEqual(resolve_profile(active, 'full', self.global_root).pieces['rules']['private'], private)
        project_catalog = project / 'catalog/rules/private'
        project_catalog.mkdir(parents=True)
        self.assertEqual(resolve_profile(active, 'full', self.global_root).pieces['rules']['private'], project_catalog)
        project_private = project / 'local/rules/private'
        project_private.mkdir(parents=True)
        self.assertEqual(resolve_profile(active, 'full', self.global_root).pieces['rules']['private'], project_private)

    def test_private_guards_and_mandatory_settings_cannot_replace_global_catalog(self):
        (self.global_root / 'profiles').mkdir()
        (self.global_root / 'profiles/full.toml').write_text('tools=["claude"]')
        (self.global_root / 'local/hooks/guards').mkdir(parents=True)
        (self.global_root / 'local/settings').mkdir()
        (self.global_root / 'local/settings/permissions.json').write_text('{}')
        (self.global_root / 'catalog/hooks/guards').rmdir()
        with self.assertRaisesRegex(ResolveError, "missing hooks 'guards'"):
            resolve_profile(Active(self.global_root, 'global'), 'full', self.global_root)
        (self.global_root / 'catalog/hooks/guards').mkdir()
        (self.global_root / 'catalog/settings/permissions.json').unlink()
        with self.assertRaisesRegex(ResolveError, "missing settings 'permissions'"):
            resolve_profile(Active(self.global_root, 'global'), 'full', self.global_root)

    def test_project_plugin_cannot_collide_with_global_private_plugin(self):
        project = self.project / '.spellbook'
        (project / 'profiles').mkdir(parents=True)
        (project / 'profiles/full.toml').write_text('tools=["claude"]\nplugins=["private"]')
        project_descriptor = project / 'catalog/plugins/private.toml'
        project_descriptor.parent.mkdir(parents=True)
        project_descriptor.write_text('name="private"\nsource={path="."}')
        global_descriptor = self.global_root / 'local/plugins/private.toml'
        global_descriptor.parent.mkdir(parents=True)
        global_descriptor.write_text('name="private"\nsource={path="."}')
        with self.assertRaises(ResolveError) as caught:
            resolve_profile(Active(project, 'project'), 'full', self.global_root)
        self.assertIn(str(project_descriptor), str(caught.exception))
        self.assertIn(str(global_descriptor), str(caught.exception))

    def test_missing_piece_names_kind_name_and_locations(self):
        (self.global_root / 'profiles').mkdir()
        (self.global_root / 'profiles/full.toml').write_text('tools=["claude"]\nskills=["absent"]')
        with self.assertRaises(ResolveError) as caught:
            resolve_profile(Active(self.project, 'project'), 'full', self.global_root)
        for text in ('skills', 'absent', str(self.project), str(self.global_root)):
            self.assertIn(text, str(caught.exception))

    def test_bad_profile_name_and_broken_local_piece_do_not_fall_back(self):
        with self.assertRaisesRegex(ResolveError, 'profile name'):
            resolve_profile(Active(self.project, 'project'), '../escape', self.global_root)
        (self.global_root / 'profiles').mkdir()
        (self.global_root / 'profiles/full.toml').write_text('tools=["claude"]\nskills=["demo"]')
        skill = self.global_root / 'catalog/skills/demo'
        skill.mkdir(parents=True)
        (skill / 'SKILL.md').write_text('global')
        broken = self.project / 'catalog/skills/demo'
        broken.parent.mkdir(parents=True)
        broken.symlink_to(self.project / 'absent')
        with self.assertRaisesRegex(ResolveError, 'demo'):
            resolve_profile(Active(self.project, 'project'), 'full', self.global_root)

    def test_symlink_profile_keeps_requested_name_and_catalog_links_resolve(self):
        profiles = self.global_root / 'profiles'
        profiles.mkdir()
        (profiles / 'source.toml').write_text('tools=["claude"]\nskills=["demo"]')
        (profiles / 'alias.toml').symlink_to('source.toml')
        store = self.global_root / 'catalog/skills/source'
        store.mkdir(parents=True)
        (store / 'SKILL.md').write_text('demo')
        catalog = self.global_root / 'catalog/skills'
        catalog.mkdir(parents=True, exist_ok=True)
        (catalog / 'demo').symlink_to(store, target_is_directory=True)
        result = resolve_profile(Active(self.global_root, 'global'), 'alias', self.global_root)
        self.assertEqual(result.profile.name, 'alias')
        self.assertEqual(result.pieces['skills']['demo'], store)

    def test_untrusted_only_ignores_project_profile_and_missing_kinds_are_named(self):
        local = self.project / '.spellbook'
        (local / 'profiles').mkdir(parents=True)
        (local / 'profiles/full.toml').write_text('not TOML')
        active = resolve(self.cwd, self.global_root, self.home)
        self.assertEqual((active.scope, active.ignored), ('global', (local,)))
        (self.global_root / 'profiles').mkdir()
        for kind, recipe in (
                ('rules', 'rules=["absent"]\nhooks=["boot"]'),
                ('hooks', 'hooks=["absent"]'),
                ('settings', 'settings=["absent"]'),
                ('plugins', 'plugins=["absent"]')):
            with self.subTest(kind=kind):
                (self.global_root / 'profiles/full.toml').write_text('tools=["claude"]\n' + recipe)
                with self.assertRaisesRegex(ResolveError, f"missing {kind} 'absent'"):
                    resolve_profile(active, 'full', self.global_root)

    def test_local_guards_never_substitute_missing_global_guards(self):
        (self.global_root / 'catalog/hooks/guards').rmdir()
        local = self.project / '.spellbook'
        (local / 'profiles').mkdir(parents=True)
        (local / 'catalog/hooks/guards').mkdir(parents=True)
        (local / 'profiles/full.toml').write_text('tools=["claude"]\nhooks=["guards"]')
        with self.assertRaisesRegex(ResolveError, "missing hooks 'guards'"):
            resolve_profile(Active(local, 'project'), 'full', self.global_root)

    def test_variant_only_skills_resolve_without_selecting_a_tool(self):
        (self.global_root / 'profiles').mkdir()
        (self.global_root / 'profiles/full.toml').write_text('tools=["claude"]\nskills=["demo"]')
        skill = self.global_root / 'catalog/skills/demo'
        for tool in ('claude', 'codex'):
            with self.subTest(tool=tool):
                variant = skill / tool
                variant.mkdir(parents=True)
                entry = variant / 'SKILL.md'
                entry.write_text('tool-specific skill')
                result = resolve_profile(Active(self.global_root, 'global'), 'full', self.global_root)
                self.assertEqual(result.pieces['skills']['demo'], skill)
                entry.unlink()

    def test_skill_without_shared_or_supported_variant_entry_is_rejected(self):
        (self.global_root / 'profiles').mkdir()
        (self.global_root / 'profiles/full.toml').write_text('tools=["claude"]\nskills=["demo"]')
        skill = self.global_root / 'catalog/skills/demo'
        (skill / 'unsupported').mkdir(parents=True)
        (skill / 'unsupported/SKILL.md').write_text('not a supported tool')
        with self.assertRaisesRegex(ResolveError, "skills 'demo'.*invalid catalog layout"):
            resolve_profile(Active(self.global_root, 'global'), 'full', self.global_root)

    def test_hook_symlinks_cannot_leave_the_catalog_where_found(self):
        external = self.home / 'external-hooks/custom'
        external.mkdir(parents=True)
        for root in (self.global_root, self.project / '.spellbook'):
            with self.subTest(root=root):
                (root / 'profiles').mkdir(parents=True)
                (root / 'profiles/full.toml').write_text('tools=["claude"]\nhooks=["custom"]')
                hooks = root / 'catalog/hooks'
                hooks.mkdir(parents=True, exist_ok=True)
                (hooks / 'custom').symlink_to(external, target_is_directory=True)
                with self.assertRaisesRegex(ResolveError, 'custom.*outside.*catalog/hooks'):
                    resolve_profile(Active(root, 'project'), 'full', self.global_root)

    def test_hook_alias_within_its_catalog_is_accepted(self):
        (self.global_root / 'profiles').mkdir()
        (self.global_root / 'profiles/full.toml').write_text('tools=["claude"]\nhooks=["alias"]')
        hooks = self.global_root / 'catalog/hooks'
        (hooks / 'custom').mkdir(parents=True)
        (hooks / 'alias').symlink_to('custom', target_is_directory=True)
        resolved = resolve_profile(Active(self.global_root, 'global'), 'full', self.global_root)
        self.assertEqual(resolved.pieces['hooks']['alias'], hooks / 'custom')

    def test_symlink_candidate_to_trusted_folder_or_vendor_is_ignored(self):
        trusted = self.home / 'trusted'
        (trusted / 'vendor').mkdir(parents=True)
        candidate = self.project / '.spellbook'
        self.trust(self.project, trusted, self.home)
        for folder, target in ((self.project, self.project), (self.project, trusted / 'vendor')):
            with self.subTest(target=target):
                candidate.symlink_to(target, target_is_directory=True)
                result = resolve(self.cwd, self.global_root, self.home)
                self.assertEqual((result.scope, result.ignored), ('global', (candidate,)))
                candidate.unlink()

    def test_project_boot_and_handoff_are_ignored_and_not_mandatory(self):
        project = self.project / '.spellbook'
        (project / 'profiles').mkdir(parents=True)
        (project / 'profiles/full.toml').write_text('tools=["codex"]\nhooks=["boot", "handoff-resume"]')
        for name in ('boot', 'handoff-resume'):
            (self.global_root / 'catalog/hooks' / name).mkdir(parents=True)
            (project / 'catalog/hooks' / name).mkdir(parents=True)
        resolved = resolve_profile(Active(project, 'project'), 'full', self.global_root)
        for name in ('boot', 'handoff-resume'):
            self.assertEqual(resolved.pieces['hooks'][name], self.global_root / 'catalog/hooks' / name)
        (project / 'profiles/full.toml').write_text('tools=["codex"]')
        self.assertEqual(set(resolve_profile(Active(project, 'project'), 'full', self.global_root).pieces['hooks']), {'guards'})

    def test_all_listed_guard_pieces_resolve_globally_only(self):
        project = self.project / '.spellbook'
        (project / 'profiles').mkdir(parents=True)
        (project / 'profiles/full.toml').write_text('tools=["claude"]\nhooks=["pr-comment-guard", "self-review"]')
        for name in ('guards', 'pr-comment-guard', 'self-review'):
            (self.global_root / 'catalog/hooks' / name).mkdir(parents=True, exist_ok=True)
            (project / 'catalog/hooks' / name).mkdir(parents=True)
        resolved = resolve_profile(Active(project, 'project'), 'full', self.global_root)
        self.assertEqual(set(resolved.pieces['hooks']), {'guards', 'pr-comment-guard', 'self-review'})
        for name in resolved.pieces['hooks']:
            self.assertEqual(resolved.pieces['hooks'][name], self.global_root / 'catalog/hooks' / name)

    def test_rules_and_skills_cannot_escape_the_origin_catalog_or_local_store(self):
        for kind in ('rules', 'skills'):
            for project in (False, True):
                with self.subTest(kind=kind, project=project):
                    root = self.project / '.spellbook' if project else self.global_root
                    (root / 'profiles').mkdir(parents=True, exist_ok=True)
                    recipe = f'tools=["claude"]\n{kind}=["escaped"]'
                    if kind == 'rules':
                        recipe += '\nhooks=["boot"]'
                        (self.global_root / 'catalog/hooks/boot').mkdir(parents=True, exist_ok=True)
                    (root / 'profiles/full.toml').write_text(recipe)
                    outside = self.home / 'outside' / kind
                    outside.mkdir(parents=True, exist_ok=True)
                    (outside / 'SKILL.md').write_text('escaped')
                    catalog = root / 'catalog' / kind
                    catalog.mkdir(parents=True, exist_ok=True)
                    (catalog / 'escaped').symlink_to(outside, target_is_directory=True)
                    with self.assertRaisesRegex(ResolveError, f'{kind}.*escaped.*outside'):
                        resolve_profile(Active(root, 'project' if project else 'global'), 'full', self.global_root)
                    (catalog / 'escaped').unlink()

    def test_catalog_piece_may_link_to_local_store_in_same_root(self):
        for kind in ('rules', 'skills'):
            (self.global_root / 'profiles').mkdir(exist_ok=True)
            recipe = f'tools=["claude"]\n{kind}=["private"]'
            if kind == 'rules':
                recipe += '\nhooks=["boot"]'
                (self.global_root / 'catalog/hooks/boot').mkdir(exist_ok=True)
            (self.global_root / 'profiles/full.toml').write_text(recipe)
            target = self.global_root / 'local' / kind / 'private'
            target.mkdir(parents=True)
            (target / 'SKILL.md').write_text('private')
            catalog = self.global_root / 'catalog' / kind
            catalog.mkdir(parents=True, exist_ok=True)
            (catalog / 'private').symlink_to(target, target_is_directory=True)
            resolved = resolve_profile(Active(self.global_root, 'global'), 'full', self.global_root)
            self.assertEqual(resolved.pieces[kind]['private'], target)


if __name__ == '__main__':
    unittest.main()
