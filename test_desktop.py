"""Use fresh processes because the MVP reads database settings at import."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class DesktopPreviewTests(unittest.TestCase):
    def check_preview(self, enabled):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, BOOKING_DB=str(Path(tmp) / 'desktop.sqlite3'),
                       BOOKING_DESKTOP_PREVIEW=str(int(enabled)),
                       BOOKING_DESKTOP_OWNER_ID='1', BOOKING_DESKTOP_CODE='x'*40)
            subprocess.run([sys.executable, __file__, 'probe'], env=env, check=True,
                           cwd=Path(__file__).parent, timeout=30)

    def test_disabled(self):
        self.check_preview(False)

    def test_owner_session(self):
        self.check_preview(True)


def probe():
    from fastapi.testclient import TestClient
    from backend.main import app
    from backend.models import Owner, SessionLocal, Slot
    from datetime import date, time

    test = unittest.TestCase()
    api = '/desktop/api/'
    with TestClient(app, base_url='http://localhost') as c:
        if os.environ['BOOKING_DESKTOP_PREVIEW'] == '0':
            test.assertEqual(c.get('/desktop/').status_code, 404)
            return
        with SessionLocal() as db:
            db.add_all([Owner(id=i, name=str(i), max_user_id=i) for i in (1, 2)])
            db.flush()
            db.add(Slot(owner_id=2, date=date(2030, 1, 1), time=time(11)))
            db.commit()
        test.assertEqual(c.get('/desktop/').status_code, 200)
        test.assertEqual(c.get('/desktop/app.webmanifest').json()['scope'], './')
        url = api + 'schedule?start=2030-01-01&end=2030-01-07'
        test.assertEqual(c.get(url).status_code, 403)
        c.headers['X-Booking-Desktop'] = '1'
        test.assertEqual(c.get(url).status_code, 401)
        test.assertEqual(c.post(api+'login',json={'code':'bad'}).status_code, 401)
        login = c.post(api+'login', json={'code':os.environ['BOOKING_DESKTOP_CODE']})
        test.assertIn('HttpOnly', login.headers['set-cookie'])
        test.assertEqual(c.get(url+'&owner_id=2').json()['rows'], [])
        test.assertEqual(c.get(url.replace('01-07','06-07')).status_code, 422)
        slot = api + 'slots?day=2030-01-01&at=10:15'
        test.assertEqual(c.post(slot, headers={'Origin':'https://example.org'}).status_code, 403)
        test.assertEqual(c.post(slot).json()['created'], 1)
        test.assertEqual(c.post(slot).json()['created'], 0)
        data = c.get(url)
        test.assertEqual(data.headers['cache-control'], 'no-store')
        test.assertEqual([x['time'] for x in data.json()['rows']], ['10:15'])
        with TestClient(app, base_url='http://localhost') as second:
            second.headers['X-Booking-Desktop'] = '1'
            test.assertEqual(second.get(api+'sessions').status_code, 401)
            code = c.post(api+'sessions/invite').json()['code']
            body = {'code': code, 'label': 'Другой браузер'}
            test.assertEqual(second.post(api+'login', json=body).status_code, 200)
            test.assertEqual(second.post(api+'login', json=body).status_code, 401)
            test.assertEqual(second.get(url).json(), data.json())
            devices = c.get(api+'sessions')
            test.assertNotIn(second.cookies['booking_desktop'], devices.text)
            test.assertNotIn(code, devices.text)
            test.assertEqual(second.get(api+'sessions').json()['profile'], devices.json()['profile'])
            target = next(x for x in devices.json()['sessions'] if not x['current'])
            test.assertEqual(target['label'], body['label'])
            test.assertEqual(c.post(api+'sessions/revoke', params={'target':target['id']}).status_code, 200)
            test.assertEqual(second.get(url).status_code, 401)
            test.assertEqual(second.post(slot).status_code, 401)
            test.assertEqual(c.get(url).status_code, 200)
        token = c.cookies['booking_desktop']
        c.post(api+'logout')
        test.assertEqual(c.get(url, headers={'Cookie':'booking_desktop='+token}).status_code, 401)


if __name__ == '__main__':
    if sys.argv[1:] == ['probe']:
        probe()
    else:
        unittest.main()
