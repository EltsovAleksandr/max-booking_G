"""Use the isolated PostgreSQL 17 test cluster from step 2.8."""
from pathlib import Path
import runpy
from concurrent.futures import ThreadPoolExecutor
import time

root = Path(__file__).resolve().parent
lab = runpy.run_path(str(root.parent / 'permissions' / 'check.py'))
model = lab['SCHEMA'] + lab['AUDIT'] + lab['OPS'] + (root / 'ratings.sql').read_text(encoding='utf8')

def concurrent_checks(connect):
    with connect() as a, connect() as b, ThreadPoolExecutor(1) as pool:
        a.execute('CREATE SCHEMA ratings')
        for session in (a, b):
            session.execute("SET search_path=ratings; SET statement_timeout='5s'")
        a.execute(model.replace('pg_temp.', 'ratings.').replace('CREATE TEMP ', 'CREATE '))
        a.execute("""
            INSERT INTO tmp_user_profiles(id,display_name) SELECT n,'User '||n FROM generate_series(1,10) n;
            INSERT INTO tmp_platform_admins VALUES(1);
            INSERT INTO tmp_organizations(id,name) VALUES(1,'Studio');
            INSERT INTO tmp_client_visits(id,organization_id,client_profile_id,note,attended_at)
              SELECT n,1,n+1,'demo',now() FROM generate_series(1,6) n;
            SELECT write_review(n+1,n,NULL,0,5) FROM generate_series(1,5) n;
        """)
        cases = [
            ("adjust_rating(1,1,NULL,false,0,4,91)", "write_review(7,6,NULL,0,5)", 'OK'),
            ("write_review(7,6,NULL,1,4)", "write_review(7,6,NULL,1,3)", '40001'),
            ("moderate(1,1,1,'hide',92)", "write_review(2,1,NULL,1,4)", '40001'),
        ]
        for first, second, expected in cases:
            with a.transaction():
                a.execute('SELECT ' + first)
                result = pool.submit(lab['execute'], b, second)
                for _ in range(200):
                    if a.execute('SELECT pg_backend_pid()=ANY(pg_blocking_pids(%s))',
                                 (b.info.backend_pid,)).fetchone()[0]:
                        break
                    time.sleep(.01)
                else:
                    raise RuntimeError('No blocking observed')
            if result.result() != expected:
                raise RuntimeError((first, second, result.result()))
            if expected == 'OK' and str(a.execute('SELECT score FROM rating(1,NULL)').fetchone()[0]) != '4.17':
                raise RuntimeError('Unexpected weighted score')
        if a.execute('SELECT votes,score FROM rating(1,NULL)').fetchone() != (5, 4):
            raise RuntimeError('Incorrect score after concurrent changes')
        print('PASS 3 concurrent rating scenarios')


if __name__ == '__main__':
    with lab['cluster']() as (db, connect):
        db.add_notice_handler(lambda d: print(d.message_primary)
                              if d.message_primary.startswith('PASS') else None)
        db.execute(model)
        for _ in range(2):
            db.execute((root / 'tests.sql').read_text(encoding='utf8'))
        concurrent_checks(connect)
