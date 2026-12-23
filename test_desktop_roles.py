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
