import json
import unittest
from unittest.mock import patch

from codeimpact import llm, remote
from codeimpact.engine import analyze
from codeimpact.explain import test_cases as extract_test_cases
from dashboard.app import app


DEMO = 'data/codeimpact_demo'


class ExplanationTests(unittest.TestCase):
    def report(self, **kwargs):
        return analyze(DEMO, '/tmp/codeimpact-test-state', changed_files=['auth.py'], semantic=False, **kwargs)

    def test_rule_explanation_covers_every_file_test_and_fix(self):
        report = self.report(use_llm=False)
        explanation = report['explanation']
        self.assertEqual(explanation['source'], 'rules')
        self.assertIn('auth.py', explanation['summary'])
        self.assertEqual({i['file'] for i in explanation['impacts']}, {a['file'] for a in report['affected']})
        direct = next(i for i in explanation['impacts'] if i['file'] == 'reset.py')
        self.assertIn('imports code from auth.py', direct['why'])
        self.assertTrue(all(t['what_it_checks'].startswith('It checks') for t in explanation['tests']))
        self.assertTrue(all(step['action'] and step['why'] for fix in explanation['fixes'] for step in fix['steps']))

    def test_risk_is_not_high_for_every_file(self):
        risks = {a['file']: a['risk'] for a in self.report(use_llm=False)['affected']}
        self.assertEqual(risks['tests/test_auth.py'], 'Low')
        self.assertNotEqual(set(risks.values()), {'High'})

    def test_ai_explanation_is_used_but_unknown_files_are_dropped(self):
        def fake_generate(config, prompt, **kwargs):
            if 'FACTS:' in prompt:
                text = json.dumps({'summary': 'Users are looked up differently now.',
                                   'impacts': [{'file': 'reset.py', 'why': 'Password reset uses the same password rules.',
                                                'what_could_break': 'People may fail to sign in.'},
                                               {'file': 'invented.py', 'why': 'x', 'what_could_break': 'y'}],
                                   'tests': [{'file': 'tests/test_auth.py', 'what_it_checks': 'That valid passwords log in.'}],
                                   'fixes': [{'file': 'invented.py', 'action': 'a', 'why': 'b'}]})
            else:
                text = '{"findings": []}'
            return {'text': text, 'prompt_tokens': 1, 'completion_tokens': 1, 'latency_seconds': 0}
        with patch('codeimpact.llm.generate', side_effect=fake_generate):
            explanation = self.report(use_llm=True)['explanation']
        self.assertEqual(explanation['source'], 'ai')
        self.assertEqual(explanation['summary'], 'Users are looked up differently now.')
        reset = next(i for i in explanation['impacts'] if i['file'] == 'reset.py')
        self.assertEqual(reset['what_could_break'], 'People may fail to sign in.')
        self.assertNotIn('invented.py', {i['file'] for i in explanation['impacts']})
        self.assertNotIn('invented.py', {f['file'] for f in explanation['fixes']})
        self.assertEqual(next(t for t in explanation['tests'] if t['file'] == 'tests/test_auth.py')['what_it_checks'],
                         'That valid passwords log in.')

    def test_ai_failure_falls_back_to_rules(self):
        with patch('codeimpact.llm.generate', side_effect=llm.LLMError('Provider error 500: boom')):
            report = self.report(use_llm=True)
        self.assertEqual(report['explanation']['source'], 'rules')

    def test_test_case_names_are_humanized(self):
        cases = extract_test_cases('tests/test_x.py', 'def test_reset_requires_token():\n    pass\n\ndef helper():\n    pass\n')
        self.assertEqual(cases, [{'name': 'test_reset_requires_token', 'description': 'Reset requires token'}])
        js = extract_test_cases('a.test.ts', "it('renders the login form', () => {})")
        self.assertEqual(js[0]['description'], 'Renders the login form')


class BranchListTests(unittest.TestCase):
    def test_branches_are_parsed_with_default_first(self):
        output = ('ref: refs/heads/main\tHEAD\nabc\tHEAD\nabc\trefs/heads/main\ndef\trefs/heads/dev\n'
                  'ghi\trefs/heads/feature/x\n')
        with patch('codeimpact.remote._git', return_value=output):
            result = remote.branches('https://github.com/o/r')
        self.assertEqual(result, {'default': 'main', 'branches': ['main', 'dev', 'feature/x'], 'selected': 'main'})

    def test_dashboard_lists_branches_and_recommended_models(self):
        client = app.test_client()
        with patch('codeimpact.remote._git', return_value='ref: refs/heads/main\tHEAD\nabc\trefs/heads/main\n'):
            data = client.post('/api/repositories/branches', json={'url': 'https://github.com/o/r'}).get_json()
        self.assertEqual(data['branches'], ['main'])
        providers = {p['id']: p for p in client.get('/api/llm/providers').get_json()['providers']}
        self.assertIn('qwen2.5-coder', [m['id'] for m in providers['ollama']['recommended']])
        self.assertTrue(providers['openai']['recommended'])


if __name__ == '__main__':
    unittest.main()
