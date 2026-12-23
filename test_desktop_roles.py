import unittest

from fastapi import HTTPException
from pydantic import ValidationError

from backend.desktop_roles import Assignment, Role, Team


class TeamTests(unittest.TestCase):
    def setUp(self):
        self.team = Team()

    def role(self, **changes):
        data = dict(name='Менеджер', schedule=True, names=False, slots=False,
                    corrections=False, refunds=True, discount=30, revision=self.team.revision)
        return Role(**(data | changes))

    def test_strict_settings(self):
        for changes in [dict(discount=x) for x in (-1, 101, True, '10', 1.5)] + [
            dict(schedule=False, names=True), dict(schedule=False, slots=True),
            dict(name='   '), dict(owner=True), dict(refunds=1)
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                self.role(**changes)

    def test_names_and_revision(self):
        for name in ('  администратор ', 'ВЛАДЕЛЕЦ', 'Super   Admin'):
            with self.assertRaises(HTTPException) as error:
                self.team.save(self.role(name=name))
            self.assertEqual(error.exception.status_code, 409)
        before = self.team.revision
        saved = self.team.save(self.role())
        with self.assertRaises(HTTPException) as error:
            self.team.assign(1, Assignment(role=3, revision=before))
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(self.team.snapshot(), saved)

    def test_personal_limit(self):
        t = self.team
        t.save(self.role())
        with self.assertRaises(HTTPException):
            t.assign(1, Assignment(role=3, discount=31, revision=t.revision))
        for member, cap in [(1, 10), (2, None)]:
            t.assign(member, Assignment(role=3, discount=cap, revision=t.revision))
        for maximum, personal in [(30, 10), (5, 5), (100, 5), (0, 0)]:
            t.save(self.role(discount=maximum), 3)
            self.assertEqual(t.permissions(1)['discount'], personal)
            self.assertEqual(t.permissions(2)['discount'], maximum)
            self.assertFalse(t.permissions(1)['owner'])
        t.assign(1, Assignment(role=None, revision=t.revision))
        with self.assertRaises(HTTPException):
            t.permissions(1)

    def test_no_schedule(self):
        self.team.save(self.role(schedule=False), 1)
        for key in ('schedule', 'names', 'slots', 'corrections'):
            self.assertFalse(self.team.permissions(1)[key])
        self.assertTrue(self.team.permissions(1)['refunds'])

    def test_saved_role_is_independent_and_revalidated(self):
        role = self.role()
        before = self.team.save(role)
        role.discount = 500
        self.assertEqual(self.team.snapshot(), before)
        role.revision = self.team.revision
        with self.assertRaises(ValidationError):
            self.team.save(role, 3)
        self.assertEqual(self.team.snapshot(), before)

    def test_normalized_names(self):
        for name in ('\u200b', '\ufeff', '\u2060', 'a\x00'):
            with self.assertRaises(ValidationError):
                self.role(name=name)
        self.team.save(self.role(name='Старший'))
        for name in ('Старшии\u0306', 'Админ\u200bистратор', 'Владе\u2060лец'):
            with self.assertRaises(HTTPException) as error:
                self.team.save(self.role(name=name))
            self.assertEqual(error.exception.status_code, 409)

    def test_numeric_aliases_denied(self):
        t = self.team
        before = t.snapshot()
        for value in (False, True, 0.0, 1.0, '0'):
            with self.assertRaises(HTTPException):
                t.permissions(value)
            with self.assertRaises(HTTPException):
                t.save(self.role(), value)
            with self.assertRaises(HTTPException):
                t.assign(value, Assignment(role=None, revision=t.revision))
        self.assertEqual(t.snapshot(), before)

    def test_switch_preserves_cap_until_explicit_reset(self):
        t = self.team
        t.save(self.role())
        t.assign(1, Assignment(role=3, discount=15, revision=t.revision))
        for key in (1, 3):
            t.assign(1, Assignment(role=key, revision=t.revision))
            self.assertEqual(t.permissions(1)['discount'], 10)
        t.assign(1, Assignment(role=3, discount=None, revision=t.revision))
        self.assertEqual(t.permissions(1)['discount'], 30)
