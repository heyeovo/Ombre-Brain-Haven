"""Request-setting evidence uses the existing durable audit, without gateway startup."""
import tempfile
import unittest
from pathlib import Path

from gpt_chat_requests import GPTChatRequests
from gpt_context_audit import validate_snapshot


def snapshot():
    digest = {'hash': 'a' * 64, 'bytes': 2}
    return {'version': 1, 'algorithm': 'sha256-json-sorted-v1', 'model': 'test-model', 'body_hash': 'b' * 64,
            'instructions': digest.copy(), 'parts': {key: digest.copy() for key in
                ('persona', 'window', 'background', 'capability', 'recall', 'current_text', 'current_time')},
            'messages': [{**digest, 'role': 'user', 'source_round_id': None, 'prefix_hash': 'c' * 64}],
            'context': {'estimator': 'utf8-bytes-div-3-v1', 'estimate_safety_ratio': 1.05,
                        'input_tokens_estimated': 10, 'application_input_budget': 120000, 'model_context_limit': None,
                        'included_history_rounds': 0, 'omitted_history_rounds': 0, 'context_revision': 0}}


class GPTRequestSettingsAudit(unittest.TestCase):
    def test_optional_settings_survive_restart_and_preserve_old_records_and_isolation(self):
        value = snapshot()
        value['request_settings'] = {key: {'hash': 'd' * 64, 'bytes': 2}
                                     for key in ('tools', 'reasoning', 'cache', 'other')}
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'state.db')
            registry = GPTChatRequests(path)
            for request, evidence in (('new', value), ('old', snapshot())):
                registry.control('p', {'action': 'claim', 'session_id': request, 'request_id': request,
                                      'fingerprint': 'f' * 64, 'owner': 'd' * 32})
                result = registry.control('p', {'action': 'prepare', 'session_id': request, 'request_id': request,
                                               'owner': 'd' * 32, 'snapshot': evidence})
                self.assertTrue(result['ok'])
            reopened = GPTChatRequests(path)
            self.assertEqual(reopened.audit('p', 'new')['snapshot'], value)
            self.assertIsNone(reopened.audit('other', 'new'))
            self.assertNotIn('request_settings', reopened.audit('p', 'old')['snapshot'])

    def test_settings_only_accept_complete_bounded_digests(self):
        valid = {key: {'hash': 'd' * 64, 'bytes': 2} for key in ('tools', 'reasoning', 'cache', 'other')}
        candidates = [None, [], {}, {**valid, 'raw': 'private body'},
                      {**valid, 'tools': {'hash': 'private body', 'bytes': 2}},
                      {**valid, 'tools': {'hash': 'd' * 64, 'bytes': 2, 'body': 'private body'}},
                      {**valid, 'reasoning': {'hash': 'd' * 64, 'bytes': True}},
                      {**valid, 'cache': {'hash': 'd' * 64, 'bytes': 4 * 1024 * 1024 + 1}}]
        for settings in candidates:
            with self.subTest(settings=settings):
                value = snapshot(); value['request_settings'] = settings
                with self.assertRaises(ValueError):
                    validate_snapshot(value)


if __name__ == '__main__':
    unittest.main()
