from concurrent.futures import ThreadPoolExecutor
import unittest

from backend.desktop_sessions import PreviewSessions


class PreviewSessionTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.store = PreviewSessions(1, 'root', clock=lambda: self.now)
        self.token = self.store.login('root', 'Первый')

    def invite(self):
        return self.store.access(self.token, 'invite')['code']

    def test_expiry(self):
        code = self.invite()
        self.now = 120
        self.assertIsNone(self.store.login(code, 'late'))
        self.now = 3590
        self.assertEqual(self.store.access(self.token, 'invite')['seconds'], 10)
        self.now = 3600
        with self.assertRaises(PermissionError):
            self.store.access(self.token)

    def test_simultaneous_redemption(self):
        code = self.invite()
        with ThreadPoolExecutor(4) as pool:
            tokens = list(pool.map(lambda i: self.store.login(code, str(i)), range(8)))
        self.assertEqual(sum(bool(t) for t in tokens), 1)
        self.assertEqual(len(self.store.access(self.token, 'list')['sessions']), 2)

    def test_invalidate_invites(self):
        first, second = self.invite(), self.invite()
        self.assertIsNone(self.store.login(first, 'old'))
        self.store.access(self.token, 'cancel')
        self.assertIsNone(self.store.login(second, 'cancelled'))
        third = self.invite()
        self.store.logout(self.token)
        self.assertIsNone(self.store.login(third, 'orphan'))

    def test_revoke_other_sessions_and_codes(self):
        other = self.store.login(self.invite(), 'second')
        orphan = self.store.access(other, 'invite')['code']
        own = self.invite()
        result = self.store.access(self.token, 'revoke')
        self.assertEqual(len(result['sessions']), 1)
        self.assertTrue(result['sessions'][0]['current'])
        for code in (orphan, own):
            self.assertIsNone(self.store.login(code, 'late'))
        with self.assertRaises(PermissionError):
            self.store.access(other)
