from unittest.mock import Mock, patch

from codeimpact.engine import ai_review, analyze, check_finding
from codeimpact.llm import LLMError


def test_model_output_requires_real_file_and_evidence_ids():
    response = Mock(status_code=200)
    response.json.return_value = {'response': '{"findings":[{"file":"invented.py","risk":"High","reasoning":"x","suggestion":"y","evidence_ids":["unknown"]},{"file":"core.py","risk":"Medium","reasoning":"Changing the fee could affect consumers","suggestion":"Test changed contract","evidence_ids":["e1"],"evidence_quote":"def fee(): return 3"}]}', 'eval_count':42}
    with patch('codeimpact.llm.requests.post', return_value=response):
        review = ai_review('Change fee', [{'id':'e1','file':'core.py','start':1,'end':1,'text':'def fee(): return 3'}])
    assert review['rejected_findings'] == 1
    assert review['findings'][0]['file'] == 'core.py'
    assert review['completion_tokens'] == 42


def test_malformed_model_output_is_not_accepted():
    response = Mock(status_code=200)
    response.json.return_value = {'response': 'I cannot help with that.'}
    with patch('codeimpact.llm.requests.post', return_value=response):
        try:
            ai_review('change', [])
        except ValueError:
            pass
        else:
            raise AssertionError('Expected invalid structured output to be rejected')


EVIDENCE = [{'id': 'a' * 64, 'file': 'core.py', 'start': 1, 'end': 2, 'text': 'def fee():\n    return 3'}]


def review_with(*replies):
    responses = []
    for text in replies:
        response = Mock(status_code=200)
        response.json.return_value = {'response': text}
        responses.append(response)
    with patch('codeimpact.llm.requests.post', side_effect=responses) as post:
        return ai_review('Change fee', EVIDENCE), post


def test_local_model_output_variants_are_normalized():
    finding = ('{"File": "./core.py", "Risk": "medium", "Reasoning": "Callers of fee get a new value.", '
               '"Suggestion": "Update tests", "evidence_id": "e1", "evidence_quote": "def fee():   return 3"}')
    for reply in (f'[{finding}]', f'{{"Findings": [{finding}]}}', finding, f'{{"results": {{"1": {finding}}}}}',
                  f'Here you go:\n```json\n{{"findings": [{finding}]}}\n```'):
        review, _ = review_with(reply)
        assert review['status'] == 'completed', reply
        assert review['rejected_findings'] == 0, reply
        found = review['findings'][0]
        assert found['file'] == 'core.py' and found['risk'] == 'Medium'
        assert found['evidence_ids'] == ['a' * 64]
        assert found['reasoning'].startswith('If this change')


def test_unusable_structure_is_retried_once():
    good = ('{"findings": [{"file": "core.py", "risk": "Low", "reasoning": "Changing fee alters totals", '
            '"suggestion": "Re-run billing tests", "evidence_ids": ["E1"], "evidence_quote": "def fee():"}]}')
    review, post = review_with('{"answer": 42}', good)
    assert post.call_count == 2
    assert len(review['findings']) == 1


def test_empty_findings_are_a_valid_answer():
    review, post = review_with('{"findings": []}')
    assert post.call_count == 1
    assert review['findings'] == [] and review['status'] == 'completed'


def test_ungrounded_findings_are_still_rejected():
    bad = ('{"findings": [{"file": "core.py", "risk": "High", "reasoning": "Changing fee breaks things", '
           '"suggestion": "x", "evidence_ids": ["E1"], "evidence_quote": "return 42 # invented"}, '
           '{"file": "core.py", "risk": "High", "reasoning": "If fee changes the code lacks validation", '
           '"suggestion": "x", "evidence_ids": ["E1"], "evidence_quote": "return 3"}, '
           '{"file": "other.py", "risk": "High", "reasoning": "If fee changes", '
           '"suggestion": "x", "evidence_ids": ["E9"], "evidence_quote": "def fee():"}]}')
    review, _ = review_with(bad)
    assert review['rejected_findings'] == 2
    # A grounded claim about the existing code is kept, but flagged for a human check.
    [kept] = review['findings']
    assert kept['needs_verification'] and kept['evidence_quote'] == 'return 3'


SOURCE = [{'id': 'b' * 64, 'file': 'billing.py', 'start': 10, 'end': 13,
           'text': 'def total(order):\n    subtotal = sum(i.price for i in order.items)\n    return subtotal + fee(subtotal)\n'}]


def finding(**extra):
    return {'file': 'billing.py', 'risk': 'Medium', 'reasoning': 'Changing fee changes every order total.',
            'suggestion': 'Re-run billing tests', 'evidence_ids': ['E1'], **extra}


def check(**extra):
    return check_finding(finding(**extra), {'E1': SOURCE[0]})


def test_line_range_citation_is_accepted_and_shows_the_real_code():
    checked = check(lines='12', evidence_quote='return subtotal plus the fee')
    assert checked['evidence_quote'] == 'return subtotal + fee(subtotal)'
    assert not checked['needs_verification']
    assert check(lines='11-12')['evidence_quote'].startswith('subtotal = sum(')
    # Lines outside the evidence, reversed or very long ranges are not accepted.
    assert check(lines='40') is None and check(lines='12-11') is None and check(lines='10-30') is None


def test_close_quotes_are_matched_to_the_real_source():
    assert check(evidence_quote='12| return subtotal + fee(subtotal)') is not None  # copied line-number prefix
    assert check(evidence_quote='return subtotal + fees(subtotal)')['evidence_quote'] == 'return subtotal + fee(subtotal)'
    assert check(evidence_quote='return discount - tax(order)') is None


def test_focused_prompts_each_get_one_call_and_one_failure_does_not_sink_the_rest():
    good = '{"findings": [{"file": "core.py", "risk": "Low", "reasoning": "Changing fee alters totals", "suggestion": "s", "evidence_ids": ["E1"], "lines": "1"}]}'
    calls = []
    def fake(config, prompt, **kwargs):
        calls.append(prompt)
        if len(calls) == 1:
            raise LLMError('Provider error 500: busy')
        return {'text': good, 'prompt_tokens': 3, 'completion_tokens': 4}
    with patch('codeimpact.llm.generate', side_effect=fake):
        review = ai_review('Change fee', EVIDENCE, groups=[EVIDENCE, EVIDENCE, EVIDENCE])
    assert len(calls) == 3 and review['failed_prompts'] == 1
    assert len(review['findings']) == 1  # the same finding from two prompts is shown once
    assert review['prompt_tokens'] == 6
    with patch('codeimpact.llm.generate', side_effect=LLMError('Provider error 500: down')):
        try:
            ai_review('Change fee', EVIDENCE, groups=[EVIDENCE, EVIDENCE])
        except ValueError as exc:
            assert 'down' in str(exc)
        else:
            raise AssertionError('Expected an error when every prompt fails')


def test_focused_prompt_names_the_consumer_and_reworded_repeats_are_merged():
    consumer = [{'id': 'c' * 64, 'file': 'checkout.py', 'start': 1, 'end': 1, 'text': 'total = fee(amount)'}]
    replies = iter([
        '{"findings": [{"file": "core.py", "risk": "Low", "reasoning": "Changing fee alters every order total.", '
        '"suggestion": "s", "evidence_ids": ["E1"], "lines": "1"}]}',
        '{"findings": [{"file": "core.py", "risk": "Low", "reasoning": "Changing the fee alters all order totals.", '
        '"suggestion": "s", "evidence_ids": ["E1"], "lines": "2"}, {"file": "checkout.py", "risk": "Medium", '
        '"reasoning": "Changing fee changes what checkout charges.", "suggestion": "s", "evidence_ids": ["E2"], '
        '"evidence_quote": "total = fee(amount)"}]}'])
    prompts = []
    def fake(config, prompt, **kwargs):
        prompts.append(prompt)
        return {'text': next(replies)}
    with patch('codeimpact.llm.generate', side_effect=fake):
        review = ai_review('Change fee', EVIDENCE, groups=[EVIDENCE, EVIDENCE + consumer])
    assert 'FOCUS' not in prompts[0] and 'FOCUS: explain how the change reaches checkout.py' in prompts[1]
    assert [f['file'] for f in review['findings']] == ['core.py', 'checkout.py']


def test_changed_lines_are_sent_as_evidence_with_focused_prompts(tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    padding = ''.join(f'def helper_{n}():\n    return {n}\n\n' for n in range(30))
    (repo / 'pricing.py').write_text('import math\n\n' + padding + 'def fee(amount):\n    return amount * 2\n')
    (repo / 'checkout.py').write_text('from pricing import fee\n\ndef pay(amount):\n    return fee(amount)\n')
    fee_line = (repo / 'pricing.py').read_text().splitlines().index('def fee(amount):') + 1
    diff = (f'--- a/pricing.py\n+++ b/pricing.py\n@@ -{fee_line},2 +{fee_line},2 @@\n def fee(amount):\n'
            '-    return amount * 2\n+    return amount * 3\n')
    with patch('codeimpact.engine.ai_review', return_value={'status': 'completed', 'findings': []}) as review, \
         patch('codeimpact.engine.ai_explanation', side_effect=ValueError('skip')):
        report = analyze(repo, tmp_path / 'state', diff=diff, semantic=False, use_llm=True)
    seed = [c for c in report['evidence'] if c['file'] == 'pricing.py']
    assert any(c['start'] <= fee_line <= c['end'] for c in seed)
    groups = review.call_args.kwargs['groups']
    assert len(groups) == 1 and {c['file'] for c in groups[0]} == {'pricing.py', 'checkout.py'}
    assert any(c['start'] <= fee_line <= c['end'] for c in groups[0] if c['file'] == 'pricing.py')
