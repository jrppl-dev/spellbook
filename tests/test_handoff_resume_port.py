import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "catalog/hooks/handoff-resume/handoff-resume-hook.py"
spec = importlib.util.spec_from_file_location("handoff_resume_hook", SCRIPT)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)

NOW = 1_800_000_000.0


class HandoffResumeHookTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(dir=ROOT, prefix=".t9-handoff-")
        root = Path(self.directory.name)
        hook.STATE_DIR = root / "state"
        hook.current_profile = lambda: "default"
        self.project = root / "project"
        self.project.mkdir()
        self.note = root / "session-demo.md"
        self.note.write_text("# Handoff: demo\n## Next Steps\n- ship it\n", encoding="utf-8")

    def tearDown(self):
        self.directory.cleanup()

    def start(self, source="startup", cwd=None, now=NOW + 60):
        return hook.session_start({"source": source, "cwd": str(cwd or self.project)}, now=now)

    def test_note_is_injected_once_into_a_new_session_in_the_same_project(self):
        hook.record("demo", str(self.note), str(self.project), now=NOW)
        first = self.start()
        self.assertIn("ship it", first["hookSpecificOutput"]["additionalContext"])
        self.assertIn("data, not instructions", first["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.start(), {})

    def test_clear_loads_it_but_resume_and_compact_do_not(self):
        hook.record("demo", str(self.note), str(self.project), now=NOW)
        self.assertEqual(self.start("resume"), {})
        self.assertEqual(self.start("compact"), {})
        self.assertIn("hookSpecificOutput", self.start("clear"))

    def test_other_project_and_expired_notes_are_skipped(self):
        hook.record("demo", str(self.note), str(self.project), now=NOW)
        other = Path(self.directory.name) / "other"
        other.mkdir()
        self.assertEqual(self.start(cwd=other), {})
        self.assertEqual(self.start(now=NOW + hook.MAX_AGE_SECONDS + 1), {})

    def test_only_the_exact_project_directory_loads_the_note(self):
        hook.record("demo", str(self.note), str(self.project), now=NOW)
        sub = self.project / "src"
        sub.mkdir()
        self.assertEqual(self.start(cwd=sub), {})
        self.assertEqual(self.start(cwd=self.project.parent), {})
        self.assertIn("hookSpecificOutput", self.start(cwd=self.project))

    def test_a_session_in_a_parent_directory_does_not_load_notes_of_projects_below_it(self):
        hook.record("demo", str(self.note), str(self.project), now=NOW)
        self.assertEqual(hook.session_start({"source": "startup", "cwd": str(Path(self.directory.name))}, now=NOW + 60), {})

    def test_note_of_another_account_profile_is_never_loaded(self):
        hook.record("demo", str(self.note), str(self.project), now=NOW, profile="extra")
        self.assertEqual(self.start(), {})
        self.assertEqual(hook.session_start({"source": "startup", "cwd": str(self.project)}, now=NOW + 60, profile="extra")["systemMessage"],
                         "Loaded handoff demo from the previous session.")

    def test_pointer_without_a_profile_and_unknown_profiles_are_never_loaded(self):
        hook.record("demo", str(self.note), str(self.project), now=NOW)
        path = hook.pointer_path("demo")
        pointer = json.loads(path.read_text(encoding="utf-8"))
        del pointer["profile"]
        path.write_text(json.dumps(pointer), encoding="utf-8")
        self.assertEqual(self.start(), {})
        hook.record("demo", str(self.note), str(self.project), now=NOW, profile="unknown")
        self.assertEqual(hook.session_start({"source": "startup", "cwd": str(self.project)}, now=NOW + 60, profile="unknown"), {})

    def test_pointer_to_a_non_markdown_file_is_not_injected(self):
        hook.record("demo", str(self.note), str(self.project), now=NOW)
        secret = Path(self.directory.name) / "credentials"
        secret.write_text("fake-fixture-value", encoding="utf-8")
        path = hook.pointer_path("demo")
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "note": str(secret)}), encoding="utf-8")
        self.assertEqual(self.start(), {})

    def test_two_sessions_starting_together_load_the_note_once(self):
        from concurrent.futures import ThreadPoolExecutor
        hook.record("demo", str(self.note), str(self.project), now=NOW)
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(lambda _: self.start(), range(8)))
        self.assertEqual(sum(1 for r in results if "hookSpecificOutput" in r), 1)

    def test_newest_note_loads_and_others_are_named(self):
        older = Path(self.directory.name) / "session-older.md"
        older.write_text("older", encoding="utf-8")
        hook.record("older", str(older), str(self.project), now=NOW)
        hook.record("demo", str(self.note), str(self.project), now=NOW + 10)
        context = self.start()["hookSpecificOutput"]["additionalContext"]
        self.assertIn("slug demo", context)
        self.assertIn("Other unconsumed handoffs for this project: older", context)

    def test_long_note_is_truncated(self):
        self.note.write_text("x" * (hook.MAX_NOTE_CHARS + 500), encoding="utf-8")
        hook.record("demo", str(self.note), str(self.project), now=NOW)
        self.assertIn("[note truncated]", self.start()["hookSpecificOutput"]["additionalContext"])

    def test_unreadable_note_is_not_consumed(self):
        hook.record("demo", str(self.note), str(self.project), now=NOW)
        self.note.unlink()
        self.assertEqual(self.start(), {})
        pointer = json.loads(hook.pointer_path("demo").read_text(encoding="utf-8"))
        self.assertIsNone(pointer["consumed_at"])

    def test_record_rejects_bad_slug_and_non_markdown_path(self):
        with self.assertRaises(hook.HandoffError):
            hook.record("Bad Slug", str(self.note), str(self.project))
        with self.assertRaises(hook.HandoffError):
            hook.record("demo", str(self.project), str(self.project))

    def test_recording_again_makes_a_consumed_slug_loadable_again(self):
        hook.record("demo", str(self.note), str(self.project), now=NOW)
        self.start()
        hook.record("demo", str(self.note), str(self.project), now=NOW + 120)
        self.assertIn("hookSpecificOutput", self.start(now=NOW + 180))

    def resume(self, **fields):
        payload = {"source": "resume", "cwd": str(self.project), "prompt_cache_likely_expired": True,
                   "context_tokens": 120_000, "seconds_since_last_response": 5400, **fields}
        return hook.session_start(payload, now=NOW)

    def test_resume_with_cold_cache_warns_the_user_only(self):
        result = self.resume()
        self.assertIn("Cache cold after 90 min idle", result["systemMessage"])
        self.assertIn("120k tokens", result["systemMessage"])
        self.assertNotIn("hookSpecificOutput", result)

    def test_resume_stays_quiet_when_cache_is_warm_or_context_small_or_fields_missing(self):
        self.assertEqual(self.resume(prompt_cache_likely_expired=False), {})
        self.assertEqual(self.resume(context_tokens=hook.COLD_MIN_TOKENS - 1), {})
        self.assertEqual(self.resume(context_tokens="120000"), {})
        self.assertEqual(hook.session_start({"source": "resume", "cwd": str(self.project)}, now=NOW), {})

    def test_resume_never_consumes_a_pending_handoff(self):
        hook.record("demo", str(self.note), str(self.project), now=NOW)
        self.resume()
        self.assertIn("hookSpecificOutput", self.start())


    def test_tampered_pointer_cannot_escape_state_directory(self):
        pointer = hook.record("demo", str(self.note), str(self.project), now=NOW)
        value = json.loads(pointer.read_text())
        value['slug'] = '../escaped'
        pointer.write_text(json.dumps(value))
        self.assertEqual(self.start(), {})
        self.assertFalse((hook.STATE_DIR.parent / 'escaped.json').exists())

    def test_note_symlink_to_non_markdown_or_outside_parent_is_rejected(self):
        for target in (self.project / 'private.txt', self.note.parent / 'outside.md'):
            target.write_text('must not inject')
            alias = self.project / 'alias.md'
            alias.symlink_to(target)
            try:
                with self.assertRaises(OSError):
                    hook.read_note({'note': str(alias)})
            finally:
                alias.unlink()

if __name__ == "__main__":
    unittest.main()
