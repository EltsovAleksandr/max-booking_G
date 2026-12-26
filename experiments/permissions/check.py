"""Run only on a fresh, private PostgreSQL 17 cluster. No external DSN."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time

import psycopg

ROOT = Path(__file__).resolve().parent
SCHEMA, AUDIT, OPS, TESTS, LOG_TESTS = [(ROOT / (name + '.sql')).read_text(encoding='utf8')
                      for name in ('schema', 'audit', 'operations', 'tests', 'audit_tests')]


@contextmanager
def cluster():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        data = root / 'data'
        password = secrets.token_hex(24)
        pw = root / 'pw'
        pw.write_text(password)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        subprocess.run(['initdb', '-D', data, '-U', 'audit', '-A', 'scram-sha-256',
                        '--pwfile', pw, '--encoding=UTF8', '--locale=C.UTF-8'],
                       check=True, stdout=subprocess.DEVNULL)
        pw.unlink()
        proc = subprocess.Popen(['postgres', '-D', data, '-h', '127.0.0.1',
                                 '-k', '', '-c', 'log_min_messages=fatal', '-p', str(port)], stdout=subprocess.DEVNULL)
        try:
            def connect():
                return psycopg.connect(host='127.0.0.1', port=port, dbname='postgres',
                                       user='audit', password=password, autocommit=True,
                                       sslmode='disable', connect_timeout=3)
            for _ in range(100):
                if proc.poll() is not None:
                    raise RuntimeError('Local postgres exited')
                try:
                    db = connect()
                    break
                except psycopg.OperationalError:
                    time.sleep(.1)
            else:
                raise RuntimeError('Cluster did not start')
            with db:
                if db.info.server_version // 10000 != 17 or Path(
                        db.execute('SHOW data_directory').fetchone()[0]).resolve() != data.resolve():
                    raise RuntimeError('Need isolated PostgreSQL 17')
                print('PostgreSQL', db.info.server_version)
                yield db, connect
        finally:
            proc.terminate()
            proc.wait(timeout=20)


SEED = """
INSERT INTO tmp_user_profiles(display_name) VALUES ('Owner'),('Worker'),('Deputy');
INSERT INTO tmp_organizations(name) VALUES ('Lab');
INSERT INTO tmp_organization_owners(organization_id,user_profile_id) VALUES (1,1),(1,3);
SELECT org_role_create(1,1,0,'A','own',true,false,false,false,false,30::smallint);
SELECT org_role_create(1,1,1,'B','org',true,true,true,false,false,50::smallint);
SELECT org_member_add(1,1,2,2);
SELECT org_member_assign(1,1,3,2,1,20::smallint);
"""


def update(limit, actor=1):
    return f'org_role_update({actor},1,4,1,\'own\',true,false,false,false,false,{limit}::smallint)'


ADD = "org_role_create(1,1,4,'C','own',true,false,false,false,false,30::smallint)"
SET = 'org_member_set_limit(1,1,4,2,29::smallint)'
DISABLE = 'org_member_disable(1,1,4,2)'
SWITCH = 'org_member_assign(1,1,4,2,2)'
CASES = [
    ('C1', update(10), 'org_member_assign(1,1,4,2,1,20::smallint)', (10, 1, 10)),
    ('C2', DISABLE, SET, (30, None, None)),
    ('C3', 'org_member_assign(1,1,4,2,1,5::smallint)',
     'org_member_assign(3,1,4,2,1,15::smallint)', (30, 1, 5)),
    ('C4', ADD, ADD, (30, 1, 20)),
    ('C5', update(10), update(25, 3), (10, 1, 10)),
    ('C6a', update(25), SET, (25, 1, 20)),
    ('C6b', SET, update(25), (30, 1, 29)),
    ('C7', SWITCH, SET, (30, 2, 20)),
    ('C8', DISABLE, SWITCH, (30, None, None)),
]


def execute(db, operation):
    try:
        db.execute('SELECT ' + operation)
    except psycopg.Error as error:
        return error.sqlstate
    return 'OK'


def race(connect, label, first, second, expected):
    # Each pair shares one new schema inside the throwaway cluster.
    schema = label.lower()
    with connect() as a, connect() as b, ThreadPoolExecutor(1) as pool:
        a.execute('CREATE SCHEMA ' + schema)
        for db in (a, b):
            db.execute("SET statement_timeout='10s'; SET search_path=" + schema)
        a.execute((SCHEMA + AUDIT + OPS).replace('pg_temp.', schema + '.').replace(
            'CREATE TEMP TABLE', 'CREATE TABLE'))
        a.execute(SEED)
        with a.transaction():
            a.execute('SELECT ' + first)
            task = pool.submit(execute, b, second)
            for _ in range(200):
                if a.execute('SELECT pg_backend_pid()=ANY(pg_blocking_pids(%s))',
                             (b.info.backend_pid,)).fetchone()[0]:
                    break
                time.sleep(.01)
            else:
                raise RuntimeError(f'{label}: did not observe lock')
        result = task.result()
        state = a.execute("""
            SELECT discount_limit,role_id,personal_discount_limit
            FROM tmp_org_roles LEFT JOIN tmp_org_assignments ON user_profile_id=2
            WHERE id=1
        """).fetchone()
        if result != '40001' or state != expected:
            raise RuntimeError((label, result, state))
        entries = b.execute('SELECT actor_id FROM tmp_activity WHERE revision=5').fetchall()
        if entries != [(1,)] * (2 if label in ('C1','C5') else 1):
            raise RuntimeError((label, 'wrong author or duplicate activity', entries))
        # Retry with a freshly read revision only in the test.
        if label in ('C1', 'C2', 'C4', 'C6a', 'C6b'):
            retry = execute(b, second.replace(',1,4,', ',1,5,'))
            wanted = {'C2': 'P0002', 'C4': '23505', 'C6b': 'OK'}.get(label, '23514')
            if retry != wanted:
                raise RuntimeError((label, retry))
        if label == 'C6b' and b.execute(
                'SELECT o_discount_limit FROM org_effective_permissions(2,1,2)').fetchone() != (25,):
            raise RuntimeError('Missed automatic reduction')
        print(label, 'PASS')


if __name__ == '__main__':
    with cluster() as (db, connect):
        db.add_notice_handler(lambda d: print(d.message_primary)
                              if d.message_primary.startswith('PASS') else None)
        for _ in range(2):
            for sql in (SCHEMA, AUDIT, OPS, TESTS, LOG_TESTS):
                db.execute(sql)
            if db.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
                raise RuntimeError('Expected rollback')
        for case in CASES:
            race(connect, *case)
