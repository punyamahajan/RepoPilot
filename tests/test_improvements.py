import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codeimpact import remote, vault
from codeimpact.engine import ai_review
from codeimpact.repository import chunks_for_file, snapshot
from dashboard.app import app


class FakeKeyring:
    """Stands in for the OS credential store (Windows Credential Manager, macOS Keychain)."""

    def __init__(self):
        self.store = {}

    def get_password(self, service, account):
        return self.store.get((service, account))

    def set_password(self, service, account, value):
        self.store[(service, account)] = value

    def delete_password(self, service, account):
        self.store.pop((service, account), None)


class VaultTests(unittest.TestCase):
    def test_os_credential_store_holds_the_unlock_key_and_forget_removes_it(self):
        keyring = FakeKeyring()
        with tempfile.TemporaryDirectory() as tmp, patch('codeimpact.vault._keyring', return_value=keyring):
            box = vault.Vault(Path(tmp) / 'credentials.enc', key_dir=Path(tmp) / 'keys')
            box.save({'provider': 'openai', 'api_key': 'sk-keyring-secret-1'})
            self.assertEqual(box.location, 'key in system credential store')
            self.assertFalse((Path(tmp) / 'keys' / 'master.key').exists())  # no key file next to the data
            self.assertNotIn(b'sk-keyring', (Path(tmp) / 'credentials.enc').read_bytes())
            self.assertEqual(vault.Vault(Path(tmp) / 'credentials.enc').load()['api_key'], 'sk-keyring-secret-1')
            box.clear()
            self.assertEqual(keyring.store, {})
            self.assertFalse((Path(tmp) / 'credentials.enc').exists())

    def test_corrupted_or_foreign_data_is_ignored_not_crashing(self):
        with tempfile.TemporaryDirectory() as tmp:
            box = vault.Vault(Path(tmp) / 'credentials.enc', key_dir=Path(tmp) / 'keys', use_keyring=False)
            box.save({'provider': 'openai', 'api_key': 'sk-x-1234567890'})
            (Path(tmp) / 'credentials.enc').write_bytes(b'not a fernet token')
            self.assertIsNone(box.load())


class SnapshotCacheTests(unittest.TestCase):
    def test_edits_are_seen_even_though_unchanged_files_are_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'calc.py'
            target.write_text('def rate():\n    return 1\n')
            self.assertIn('return 1', snapshot(tmp)['files']['calc.py'])
            first = target.stat()
            target.write_text('def rate():\n    return 2\n')  # same size: only the timestamp differs
            os.utime(target, ns=(first.st_atime_ns, first.st_mtime_ns + 1_000_000))
            self.assertIn('return 2', snapshot(tmp)['files']['calc.py'])

    def test_cached_chunks_cannot_be_changed_by_a_caller(self):
        chunks = chunks_for_file('a.py', 'def f():\n    return 1\n')
        chunks[0]['text'] = 'tampered'
        self.assertNotEqual(chunks_for_file('a.py', 'def f():\n    return 1\n')[0]['text'], 'tampered')


class DiscardedFindingTests(unittest.TestCase):
    def test_each_discarded_finding_says_why(self):
        evidence = [{'id': 'a' * 64, 'file': 'core.py', 'start': 1, 'end': 1, 'text': 'def fee(): return 3'}]
        reply = json.dumps({'findings': [
            {'file': 'core.py', 'risk': 'High', 'reasoning': 'Changing fee', 'suggestion': 's', 'evidence_ids': ['E7']},
            {'file': 'core.py', 'risk': 'High', 'reasoning': 'Changing fee', 'suggestion': 's', 'evidence_ids': ['E1'],
             'evidence_quote': 'completely different code here'}]})
        with patch('codeimpact.llm.generate', return_value={'text': reply}):
            review = ai_review('Change fee', evidence)
        reasons = [d['reason'] for d in review['discarded']]
        self.assertEqual(review['rejected_findings'], 2)
        self.assertIn('It cited evidence that was not given to the model.', reasons)
        self.assertTrue(any('could not be found' in r for r in reasons))


class CloneLimitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.base = Path(self.tmp) / 'repos'

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fake_git(self, size=10):
        def run(args, cwd=None, token='', host='github.com', timeout=600):
            if args[0] == 'clone':
                target = Path(args[-1])
                (target / '.git').mkdir(parents=True)
                (target / 'big.bin').write_bytes(b'x' * size)
                return ''
            return {'rev-parse': 'abc123', 'log': 'subject'}.get(args[0], 'main')
        return run

    def test_oversized_clone_is_removed(self):
        with patch('codeimpact.remote._git', self.fake_git(size=3_000_000)), patch('codeimpact.remote.MAX_CLONE_MB', 1):
            with self.assertRaisesRegex(ValueError, 'above the 1 MB limit'):
                remote.sync('https://github.com/a/b', self.base, self.tmp)
        self.assertFalse((self.base / 'github__a__b').exists())

    def test_clone_count_is_limited_and_clones_can_be_removed(self):
        with patch('codeimpact.remote._git', self.fake_git()), patch('codeimpact.remote.MAX_CLONES', 1):
            first = remote.sync('https://github.com/a/b', self.base, self.tmp)
            with self.assertRaisesRegex(ValueError, 'already cloned'):
                remote.sync('https://github.com/a/c', self.base, self.tmp)
        os.chmod(self.base / 'github__a__b' / 'big.bin', 0o444)  # read-only, like Git pack files
        self.assertEqual(remote.remove(first['repository'], self.base, self.tmp), {'removed': first['repository']})
        self.assertFalse((self.base / 'github__a__b').exists())

    def test_only_cloned_repositories_can_be_removed(self):
        (Path(self.tmp) / 'project' / '.git').mkdir(parents=True)
        self.base.mkdir()
        for value in ('project', '.', '..', 'repos', 'repos/../project', '/etc'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                remote.remove(value, self.base, self.tmp)
        self.assertTrue((Path(self.tmp) / 'project').exists())

    def test_dashboard_refuses_to_remove_the_project(self):
        from dashboard.app import service
        with patch.dict(service.jobs, {}, clear=True):
            response = app.test_client().delete('/api/repositories/remote', json={'repository': '.'})
        self.assertEqual(response.status_code, 400)
        self.assertTrue(Path('tests').is_dir())


class AskRetrievalTests(unittest.TestCase):
    def test_semantic_hits_are_used_only_for_unchanged_current_code(self):
        from dashboard import app as dashboard

        class Index:
            def __init__(self, *args):
                pass

            def search(self, query, k):
                return [{'id': 'stale-chunk-id', 'file': 'old.py', 'start': 1, 'end': 2, 'text': 'old', 'score': 0.9,
                         'retrieval': 'semantic'}]

        with patch('codeimpact.retrieval.SemanticIndex', Index):
            chunks, matches = dashboard.retrieve_repository_chunks('data/codeimpact_demo', 'How is the payment fee calculated?')
        self.assertTrue(matches)
        self.assertNotIn('old.py', {m['file'] for m in matches})
        self.assertLessEqual(len(matches), 6)


class PageTests(unittest.TestCase):
    def setUp(self):
        self.page = app.test_client().get('/').get_data(as_text=True)

    def test_report_is_one_page_with_sections_history_and_watch(self):
        for element in ('id="reportHistory"', 'id="impactWatch"', 'id="impactStatus"', 'id="impactMapBlock"',
                        'id="impactTestsBlock"', 'id="impactAiBlock"', 'id="impactEvidenceBlock"', 'id="impactMeta"'):
            self.assertIn(element, self.page)
        self.assertNotIn('id="impactTabs"', self.page)
        self.assertNotIn('alert(', self.page)
        for model in ('codellama', 'starcoder2', 'qwen2.5-coder'):
            self.assertIn(f'<option value="{model}">', self.page)

    def test_secret_fields_are_not_offered_to_password_managers(self):
        self.assertIn('type="password" id="llmApiKey" class="ci-field" placeholder="Paste key" autocomplete="new-password"', self.page)
        self.assertIn('id="remoteRepoToken" class="ci-field" placeholder="not stored" autocomplete="new-password"', self.page)

    def test_every_element_the_script_uses_exists(self):
        ids = set(re.findall(r'id="([^"]+)"', self.page))
        used = set(re.findall(r"getElementById\('([^']+)'\)", self.page)) | set(re.findall(r"llmEl\('([^']+)'\)", self.page))
        self.assertEqual(used - ids, set())

    @unittest.skipUnless(shutil.which('node'), 'Node.js is not installed')
    def test_model_answers_are_rendered_without_running_their_html(self):
        start = self.page.index('function escapeHtml')
        escape = self.page[start:self.page.index('\n', start)]
        render = self.page[self.page.index('function renderAnswer'):self.page.index('function sourceChips')]
        program = escape + '\n' + render + '''
const out = renderAnswer("Use **fee()**:\\n\\n```py\\nreturn <b>1</b>\\n```\\n\\n- one `<img src=x onerror=alert(1)>`\\n- two\\n\\n<script>alert(1)</script>");
console.log(JSON.stringify(out));'''
        result = subprocess.run(['node', '-e', program], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        html = json.loads(result.stdout)
        self.assertIn('<strong>fee()</strong>', html)
        self.assertIn('<div class="md-code">return &lt;b&gt;1&lt;/b&gt;</div>', html)
        self.assertIn('<li>one <code>&lt;img src=x onerror=alert(1)&gt;</code></li>', html)
        self.assertNotIn('<script>', html)
        self.assertNotIn('<img', html)


if __name__ == '__main__':
    unittest.main()
