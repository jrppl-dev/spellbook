import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class CoreRules(unittest.TestCase):
    def test_core_rule_files_are_present_and_nonempty(self):
        core = ROOT / "catalog" / "rules" / "core"
        for name in ("session-core.md", "policy-guards.md", "output-style.md"):
            with self.subTest(name=name):
                path = core / name
                self.assertTrue(path.is_file(), f"Missing core rule: {name}")
        files = sorted(core.glob("*.md"))
        total_bytes = 0
        for path in files:
            with self.subTest(file=path.name):
                content = path.read_text(encoding="utf-8")
                self.assertTrue(content.strip(), f"Empty core rule: {path.name}")
                total_bytes += len(content.encode("utf-8"))
        print(f"Core rules: {len(files)} files, {total_bytes} bytes, "
              f"~{(total_bytes + 3) // 4} tokens (bytes / 4, rounded up; estimate)")
