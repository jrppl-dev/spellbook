"""Static scan tree extraction must keep submodule content out of the scan."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class SubmoduleScan(unittest.TestCase):
    def test_spells_submodule_url_is_relative(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            ['git', 'config', '--file', str(root / '.gitmodules'),
             '--get', 'submodule.catalog/plugins/spells.url'],
            check=True, capture_output=True, text=True)
        self.assertEqual(result.stdout.strip(), '../spells')

    def test_pointer_bump_extraction_omits_submodule_content(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            def git(*args, **kwargs):
                return subprocess.run(['git', '-C', temp, *args], check=True,
                                      capture_output=True, **kwargs)
            git('init', '-q')
            git('config', 'user.name', 'Fixture')
            git('config', 'user.email', 'fixture@example.com')
            (root / 'safe.py').write_text('pass\n')
            git('add', 'safe.py')
            for sha in ('1' * 40, '2' * 40):
                git('update-index', '--add', '--cacheinfo',
                    '160000,' + sha + ',catalog/plugins/spells')
                git('commit', '-qm', 'pointer')
            source = root / 'catalog/plugins/spells'
            source.mkdir(parents=True)
            (source / 'private.py').write_text('not a superproject file\n')
            # Same private-index extraction as the real static pre-push stage.
            env = {**os.environ, 'GIT_INDEX_FILE': str(root / 'scan-index')}
            git('read-tree', 'HEAD', env=env)
            tree = root / 'scan'
            git('checkout-index', '-a', '--prefix=' + str(tree) + '/', env=env)
            self.assertTrue((tree / 'safe.py').is_file())
            self.assertFalse((tree / 'catalog/plugins/spells/private.py').exists())
