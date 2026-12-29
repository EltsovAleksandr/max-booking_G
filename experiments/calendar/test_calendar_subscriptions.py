import unittest
from dataclasses import FrozenInstanceError, replace
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor

from .calendar_subscriptions import (Detail, SubscriptionManager, SubscriptionSettings,
                                     SubscriptionStatus)
from .calendar_validation import CalendarValidationError
from .subscription_repository import DisplayField, EventGrant
from .subscription_test_support import BASE_URL, FULL, NOW, SETTINGS, fixture, booking
from .subscription_tokens import (AccessDenied, RevisionConflict, SubscriptionError,
                                  new_token, token_digest)


class SubscriptionTests(unittest.TestCase):
    def setUp(self):
        self.repo, self.clock, self.manager, self.feed = fixture()
        self.issued = self.create()

    def create(self, profile=1, request="create", name="Ноутбук", settings=SETTINGS):
        return self.manager.create(profile, name=name, settings=settings, request_id=request)

    @property
    def sub(self):
        return self.issued.subscription

    @property
    def token(self):
        return self.issued.link.token

    def status(self, status, revision=1, profile=1):
        return self.manager.set_status(profile, self.sub.id, expected_revision=revision, status=status)

    def rotate(self, revision=1, profile=1):
        return self.manager.rotate(profile, self.sub.id, expected_revision=revision)

    def test_create(self):
        self.assertEqual((self.sub.profile_id, self.sub.revision, self.sub.status),
                         (1, 1, SubscriptionStatus.ACTIVE))
        self.assertEqual(self.sub.created_at, NOW)
        self.assertEqual(self.issued.link.url, BASE_URL + "/" + self.token + ".ics")

    def test_default_minimal_and_no_price(self):
        self.assertEqual(self.sub.settings.detail, Detail.MINIMAL)
        self.assertFalse(self.sub.settings.show_price)

    def test_token_entropy_size(self):
        from base64 import urlsafe_b64decode
        self.assertEqual(len(urlsafe_b64decode(self.token+"=")), 32)

    def test_random_default_uses_secrets(self):
        self.assertNotEqual(new_token(), new_token())
        self.assertEqual(len(new_token()), 43)

    def test_random_source_receives_32(self):
        calls = []
        def source(n):
            calls.append(n)
            return bytes(n)
        new_token(source)
        self.assertEqual(calls, [32])

    def test_bad_entropy_len(self):
        with self.assertRaises(SubscriptionError):
            new_token(lambda n: b"x")

    def test_bad_entropy_type(self):
        with self.assertRaises(SubscriptionError):
            new_token(lambda n: bytearray(n))

    def test_token_url_safe(self):
        self.assertRegex(self.token, r"^[A-Za-z0-9_-]{43}$")

    def test_only_digest_stored(self):
        with self.repo.transaction() as tx:
            record = tx.get(self.sub.id)
            self.assertEqual(record.digest, token_digest(self.token))
            self.assertEqual(len(record.digest), 32)
        self.assertNotIn(self.token, repr(vars(self.repo)))
        self.assertNotIn(self.issued.link.url, repr(vars(self.repo)))

    def test_list_no_token_or_hash(self):
        self.assertEqual(self.manager.list(1), (self.sub,))
        self.assertFalse(hasattr(self.sub, "digest"))
        self.assertFalse(hasattr(self.sub, "token"))

    def test_repr_secret_hidden(self):
        for value in (self.issued, self.issued.link, self.manager.list(1)):
            self.assertNotIn(self.token, repr(value))
            self.assertNotIn(self.issued.link.url, repr(value))

    def test_hash_repr_hidden(self):
        with self.repo.transaction() as tx:
            record = tx.get(self.sub.id)
            self.assertNotIn(repr(record.digest), repr(record))

    def test_malformed_token_error_redacted(self):
        raw = "SECRET/INVALID"
        with self.assertRaises(AccessDenied) as caught:
            token_digest(raw)
        self.assertNotIn(raw, str(caught.exception))

    def test_noncanonical_token_rejected(self):
        with self.assertRaises(AccessDenied):
            token_digest(self.token[:-1] + "B")

    def test_bad_url(self):
        with self.assertRaises(CalendarValidationError):
            SubscriptionManager(self.repo, clock=self.clock, base_url="http://example.org/")

    def test_url_query_rejected(self):
        with self.assertRaises(CalendarValidationError):
            SubscriptionManager(self.repo, clock=self.clock, base_url="https://example.org/?secret=x")

    def test_two_devices(self):
        other = self.create(request="phone", name="Телефон", settings=FULL)
        self.assertNotEqual(other.subscription.id, self.sub.id)
        self.assertNotEqual(other.link.token, self.token)
        self.assertEqual(len(self.manager.list(1)), 2)

    def test_other_profile_list(self):
        other = self.create(2)
        self.assertEqual(self.manager.list(2), (other.subscription,))
        self.assertEqual(self.manager.list(1), (self.sub,))

    def test_unknown_profile(self):
        with self.assertRaises(AccessDenied):
            self.create(99)

    def test_other_user_cannot_rotate(self):
        with self.assertRaises(AccessDenied):
            self.rotate(profile=2)

    def test_other_user_cannot_revoke(self):
        with self.assertRaises(AccessDenied):
            self.status(SubscriptionStatus.REVOKED, profile=2)

    def test_other_user_cannot_rename(self):
        with self.assertRaises(AccessDenied):
            self.manager.configure(2, self.sub.id, expected_revision=1, name="Чужое")

    def test_rename(self):
        self.clock.now += timedelta(minutes=1)
        edited = self.manager.configure(1, self.sub.id, expected_revision=1, name="Телефон")
        self.assertEqual((edited.name, edited.revision, edited.updated_at),
                         ("Телефон", 2, self.clock.now))
        self.assertEqual(edited.created_at, self.sub.created_at)

    def test_change_settings(self):
        edited = self.manager.configure(1, self.sub.id, expected_revision=1, settings=FULL)
        self.assertEqual(edited.settings, FULL)
        self.assertEqual(edited.revision, 2)

    def test_noop_configuration(self):
        self.assertEqual(self.manager.configure(1, self.sub.id, expected_revision=1), self.sub)

    def test_stale_configuration(self):
        self.manager.configure(1, self.sub.id, expected_revision=1, name="Новый")
        with self.assertRaises(RevisionConflict):
            self.manager.configure(1, self.sub.id, expected_revision=1, name="Старый")

    def test_duplicate_create_no_second_secret(self):
        again = self.create()
        self.assertEqual(again.subscription, self.sub)
        self.assertIsNone(again.link)
        self.assertEqual(len(self.manager.list(1)), 1)

    def test_creation_conflict(self):
        with self.assertRaises(RevisionConflict):
            self.create(name="Другое")
        self.assertEqual(len(self.manager.list(1)), 1)

    def test_duplicate_create_after_rename(self):
        edited = self.manager.configure(1, self.sub.id, expected_revision=1, name="Новый")
        self.assertEqual(self.create().subscription, edited)
        self.assertIsNone(self.create().link)

    def test_disable_denies_feed(self):
        self.status(SubscriptionStatus.DISABLED)
        self.assertEqual(self.feed.get(self.token).status, 404)

    def test_reenable_same_link(self):
        self.status(SubscriptionStatus.DISABLED)
        self.status(SubscriptionStatus.ACTIVE, 2)
        self.assertEqual(self.feed.get(self.token).status, 200)

    def test_revoke_permanent(self):
        self.status(SubscriptionStatus.REVOKED)
        with self.assertRaises(AccessDenied):
            self.status(SubscriptionStatus.ACTIVE, 2)
        self.assertEqual(self.feed.get(self.token).status, 404)

    def test_revoke_idempotent_with_current_revision(self):
        first = self.status(SubscriptionStatus.REVOKED)
        self.assertEqual(self.status(SubscriptionStatus.REVOKED, 2), first)

    def test_revoked_cannot_rotate(self):
        self.status(SubscriptionStatus.REVOKED)
        with self.assertRaises(AccessDenied):
            self.rotate(2)

    def test_revoked_create_retry_no_reactivation(self):
        self.status(SubscriptionStatus.REVOKED)
        self.assertEqual(self.create().subscription.status, SubscriptionStatus.REVOKED)
        self.assertIsNone(self.create().link)

    def test_rotate_old_link_invalid(self):
        rotated = self.rotate()
        self.assertEqual(self.feed.get(self.token).status, 404)
        self.assertEqual(self.feed.get(rotated.link.token).status, 200)
        self.assertEqual(rotated.subscription.id, self.sub.id)

    def test_rotate_retry_does_not_rotate_again(self):
        rotated = self.rotate()
        with self.assertRaises(RevisionConflict):
            self.rotate()
        self.assertEqual(self.feed.get(rotated.link.token).status, 200)

    def test_rotate_disabled_stays_disabled(self):
        self.status(SubscriptionStatus.DISABLED)
        rotated = self.rotate(2)
        self.assertEqual(self.feed.get(rotated.link.token).status, 404)
        self.status(SubscriptionStatus.ACTIVE, 3)
        self.assertEqual(self.feed.get(rotated.link.token).status, 200)
        self.assertEqual(self.feed.get(self.token).status, 404)

    def test_disable_one_device_only(self):
        other = self.create(request="phone")
        self.status(SubscriptionStatus.DISABLED)
        self.assertEqual(self.feed.get(other.link.token).status, 200)

    def test_collision_retry(self):
        from base64 import urlsafe_b64decode
        values = iter((urlsafe_b64decode(self.token+"="), b"x"*32))
        manager = SubscriptionManager(self.repo, clock=self.clock, base_url=BASE_URL,
                                      random_bytes=lambda n: next(values))
        issued = manager.create(1, name="Второй", settings=SETTINGS, request_id="other")
        self.assertNotEqual(issued.link.token, self.token)

    def test_collision_exhaustion_atomic(self):
        from base64 import urlsafe_b64decode
        manager = SubscriptionManager(self.repo, clock=self.clock, base_url=BASE_URL,
                                      random_bytes=lambda n: urlsafe_b64decode(self.token+"="))
        with self.assertRaises(SubscriptionError):
            manager.rotate(1, self.sub.id, expected_revision=1)
        self.assertEqual(self.manager.list(1), (self.sub,))
        self.assertEqual(self.feed.get(self.token).status, 200)

    def test_old_hash_never_reissued_after_rotation(self):
        from base64 import urlsafe_b64decode
        self.rotate()
        manager = SubscriptionManager(self.repo, clock=self.clock, base_url=BASE_URL,
                                      random_bytes=lambda n: urlsafe_b64decode(self.token+"="))
        with self.assertRaises(SubscriptionError):
            manager.create(2, name="Коллизия", settings=SETTINGS, request_id="new")

    def test_revoked_hash_never_reissued(self):
        from base64 import urlsafe_b64decode
        self.status(SubscriptionStatus.REVOKED)
        manager = SubscriptionManager(self.repo, clock=self.clock, base_url=BASE_URL,
                                      random_bytes=lambda n: urlsafe_b64decode(self.token+"="))
        with self.assertRaises(SubscriptionError):
            manager.create(2, name="Коллизия", settings=SETTINGS, request_id="new")

    def test_concurrent_rotate_one_winner(self):
        def attempt():
            try:
                return self.rotate()
            except RevisionConflict:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: attempt(), range(2)))
        winners = [r for r in results if r is not None]
        self.assertEqual(len(winners), 1)
        self.assertEqual(self.feed.get(winners[0].link.token).status, 200)
        self.assertEqual(self.feed.get(self.token).status, 404)

    def test_concurrent_create_one_secret(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.create(request="same"), range(4)))
        self.assertEqual(len({r.subscription.id for r in results}), 1)
        self.assertEqual(sum(r.link is not None for r in results), 1)

    def test_profile_deletion_revokes_all(self):
        other = self.create(request="phone")
        foreign = self.create(2)
        booking(self.repo)
        self.repo.delete_profile(1, now=NOW)
        for token in (self.token, other.link.token):
            self.assertEqual(self.feed.get(token).status, 404)
        self.assertEqual(self.feed.get(foreign.link.token).status, 200)
        with self.assertRaises(AccessDenied):
            self.manager.list(1)

    def test_deleted_profile_cannot_be_recreated(self):
        self.repo.delete_profile(1, now=NOW)
        with self.assertRaises(AccessDenied):
            self.repo.add_profile(1)

    def test_deleted_profile_cannot_create(self):
        self.repo.delete_profile(1, now=NOW)
        with self.assertRaises(AccessDenied):
            self.create(request="new")

    def test_profile_deletion_repeat(self):
        self.repo.delete_profile(1, now=NOW)
        self.repo.delete_profile(1, now=NOW)
        with self.repo.transaction() as tx:
            self.assertIsNone(tx.get(self.sub.id))
            self.assertIsNone(tx.creation(1, "create"))
            self.assertTrue(tx.digest_used(token_digest(self.token)))

    def test_immutable_subscription(self):
        with self.assertRaises(FrozenInstanceError):
            self.sub.name = "changed"

    def test_immutable_settings(self):
        with self.assertRaises(FrozenInstanceError):
            SETTINGS.show_phone = True

    def test_invalid_timezone(self):
        with self.assertRaises(CalendarValidationError):
            replace(SETTINGS, timezone="Mars/Unknown")

    def test_invalid_window(self):
        for value in (-1, True, 2.5, 3652059):
            with self.subTest(value=value), self.assertRaises(SubscriptionError):
                replace(SETTINGS, past_days=value)

    def test_invalid_visibility(self):
        with self.assertRaises(SubscriptionError):
            replace(SETTINGS, show_price=1)

    def test_invalid_detail(self):
        with self.assertRaises(SubscriptionError):
            replace(SETTINGS, detail="selected")

    def test_invalid_name(self):
        for value in ("", "  ", "foo\nbar", "a"*201):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.create(request="bad", name=value)

    def test_invalid_operation_id(self):
        with self.assertRaises(SubscriptionError):
            self.create(request="invalid id")

    def test_invalid_profile_id_bool(self):
        with self.assertRaises(SubscriptionError):
            self.create(profile=True)

    def test_clock_rollback(self):
        self.clock.now -= timedelta(seconds=1)
        with self.assertRaises(SubscriptionError):
            self.rotate()
        self.assertEqual(self.manager.list(1), (self.sub,))

    def test_grant_invalid_price(self):
        with self.assertRaises(SubscriptionError):
            EventGrant(price_kopecks=-1)

    def test_grant_invalid_fields(self):
        with self.assertRaises(SubscriptionError):
            EventGrant(fields={"phone"})

    def test_grant_is_immutable(self):
        grant = EventGrant(fields=frozenset({DisplayField.PHONE}))
        with self.assertRaises(FrozenInstanceError):
            grant.phone_permission = True


if __name__ == "__main__":
    unittest.main()
