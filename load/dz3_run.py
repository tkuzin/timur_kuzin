"""Reproduce the assignment from WSL. Run from the repository root."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid

from load import cadvisor_run as monitor


BASELINE = 'd669ab30dd28bdcd53ca2c5c4fba8fa93d8ad5a0'
OLD_IMAGE = 'timur-kuzin-dz3-before:local'
NEW_IMAGE = 'timur-kuzin-dz3-final:local'
OUT = Path('artifacts/stage3')
BASE = Path('.local/dz3-baseline')
STATE = Path('.local/dz3-demo.json')
monitor.COMPOSE += ['-f', 'load/dz3.compose.yml']
monitor.METRICS = 'http://127.0.0.1:28380/metrics'
compose = monitor.compose
output = monitor.output
sql = monitor.sql


def env(database, image=NEW_IMAGE, mode='queue', log=False):
    return dict(monitor.env_for(database), DZ3_IMAGE=image, TICKET_NOTIFICATION_MODE=mode,
                DZ3_LOG_SQL='1' if log else '0',
                TICKET_QUEUE=f'timur_kuzin.{database}')


def write(name, result):
    (OUT / name).write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf8')


def build():
    BASE.mkdir(parents=True, exist_ok=True)
    archive_path = BASE / 'source.tar'
    with archive_path.open('wb') as archive:
        subprocess.run(['git', 'archive', BASELINE], stdout=archive, check=True)
    subprocess.run(['tar', '-xf', str(archive_path), '-C', str(BASE)], check=True)
    subprocess.run(['docker', 'build', '-t', OLD_IMAGE, '-f',
                    str(BASE / 'load/cadvisor.Dockerfile'), str(BASE)], check=True)
    subprocess.run(['docker', 'build', '-t', NEW_IMAGE, '-f', 'load/dz3.Dockerfile', '.'], check=True)


def initialize(database, seed=True):
    sql(f'CREATE DATABASE {database}')
    args = ('run', '--rm', '--no-deps', 'api', 'python', '-m')
    options = env(database)
    compose(*args, 'scripts.init_db', env=options)
    if seed:
        compose(*args, 'scripts.seed', 'work', env=options)


def probe(mode, options):
    result = output('run', '--rm', '--no-deps', '-v',
                    f'{Path("load/dz3_probe.py").resolve()}:/probe.py:ro',
                    'api', 'python', '/probe.py', mode, env=options)
    return json.loads(result.splitlines()[-1])


def contract(database, phase, image, mode):
    options = env(database, image, mode)
    folder = (BASE / 'tests' if image == OLD_IMAGE else Path('tests')).resolve()
    with (OUT / f'{phase}-pytest.log').open('w', encoding='utf8') as log:
        compose('run', '--rm', '--no-deps', '-v', f'{folder}:/srv/tests:ro',
                'api', 'python', '-m', 'pytest', '-q', env=options, stdout=log, stderr=subprocess.STDOUT)


def measure_sql(database):
    snapshots = {}
    for phase, image in [('before', OLD_IMAGE), ('sql', NEW_IMAGE)]:
        options = env(database, image, 'off', True)
        monitor.start_api(options)
        snapshots[phase] = probe('summary', options)
        log = output('logs', '--no-color', 'api', env=options)
        lines = log.splitlines()
        finish = next(i for i, line in enumerate(lines) if 'GET /api/summary HTTP/1.1' in line)
        start = max(i for i, line in enumerate(lines[:finish]) if 'POST /api/login HTTP/1.1' in line)
        statements = []
        request_lines = lines[start + 1:finish]
        for i, line in enumerate(request_lines):
            if 'Engine:' not in line:
                continue
            statement = line.split('Engine:', 1)[1].strip()
            if not statement and i + 1 < len(request_lines):
                statement = request_lines[i + 1].split(' | ', 1)[-1].strip()
            if re.match(r'(SELECT|WITH)\b', statement):
                statements.append(statement)
        if len(statements) != snapshots[phase]['queries']:
            raise RuntimeError(f'SQL log and response disagree for {phase}: {statements!r}')
        header = f'timur_kuzin | GET /api/summary | SQL queries: {snapshots[phase]["queries"]}'
        (OUT / f'{phase}-sql.log').write_text(header + '\n' + '\n'.join(statements) + '\n', encoding='utf8')
        (OUT / f'{phase}-sql-full.log').write_text('\n'.join(lines[start + 1:finish + 1]), encoding='utf8')
    original = dict(snapshots['before']['result'])
    updated = dict(snapshots['sql']['result'])
    original.pop('as_of')
    updated.pop('as_of')
    assert original == updated, 'summary result changed'
    write('summary-probe.json', snapshots)
    original_query = ('SELECT id, user_id, category_id, title, body, status, created_at '
                      'FROM timur_kuzin.tickets')
    options = env(database, NEW_IMAGE, 'off')
    updated_query = output('exec', '-T', 'api', 'python', '-c',
                           'from app.summary_sql import SUMMARY_QUERY; print(SUMMARY_QUERY)', env=options)
    stamp = snapshots['sql']['result']['as_of']
    updated_query = updated_query.replace(':as_of', "'" + stamp + "'")
    for phase, query in [('before', original_query), ('sql', updated_query)]:
        plan = sql('EXPLAIN (ANALYZE, BUFFERS) ' + query, database)
        (OUT / f'{phase}-explain.txt').write_text('timur_kuzin | GET /api/summary\n' + plan + '\n', encoding='utf8')
    compose('stop', 'api')


def benchmark(database, phase, image, queue=False):
    previous = {key: os.environ.get(key) for key in ('DZ3_IMAGE', 'TICKET_NOTIFICATION_MODE')}
    os.environ.update(DZ3_IMAGE=image, TICKET_NOTIFICATION_MODE='queue' if queue else 'off')
    try:
        for mode, rates in [('mixed', (1, 2, 4, 8, 16)), ('heavy', (1, 2, 4))]:
            last = None
            all_passed = True
            for rate in rates:
                monitor.idle()
                last = monitor.collect_step(OUT / phase, database, mode, rate,
                                            background=('relay', 'worker') if queue else ())
                all_passed &= last['passed']
            if queue and all_passed:
                for rate in ((32, 64, 128) if mode == 'mixed' else (8, 16, 32, 64, 128)):
                    monitor.idle()
                    result = monitor.collect_step(OUT / phase, database, mode, rate,
                                                  background=('relay', 'worker'))
                    if not result['passed']:
                        break
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def compare_notification(database):
    results = {}
    for mode in ('sync', 'queue'):
        trial = f'{database}_{mode}'
        sql(f'CREATE DATABASE {trial} TEMPLATE {database}')
        options = env(trial, NEW_IMAGE, mode)
        try:
            monitor.start_api(options)
            if mode == 'queue':
                compose('up', '-d', '--no-deps', '--force-recreate', 'relay', 'worker', env=options)
            results[mode] = probe('ticket', options)
        finally:
            compose('stop', 'api', 'relay', 'worker', env=options)
            sql(f'DROP DATABASE {trial} WITH (FORCE)')
    write('notification-time.json', results)


def experiment(build_images, after_only=False):
    if build_images:
        build()
    compose('up', '-d', '--wait', 'db', 'cadvisor')
    before = 'dz3_before_' + uuid.uuid4().hex[:8]
    after = before.replace('before', 'after')
    timing = before.replace('before', 'time')
    if after_only:
        expected = ['summary-probe.json', 'before-pytest.log', 'before-explain.txt', 'sql-explain.txt']
        expected.extend(f'before/{mode}-{rate}-1.json'
                        for mode, rates in [('mixed', (1, 2, 4, 8, 16)), ('heavy', (1, 2, 4))]
                        for rate in rates)
        if missing := [name for name in expected if not (OUT / name).is_file()]:
            raise RuntimeError(f'Cannot resume without the baseline files: {missing}')
    databases = (after, timing) if after_only else (before, after, timing)
    try:
        for database in databases:
            initialize(database)
        if not after_only:
            contract(before, 'before', OLD_IMAGE, 'off')
            measure_sql(before)
            benchmark(before, 'before', OLD_IMAGE)
        compose('up', '-d', '--wait', 'broker')
        contract(after, 'after', NEW_IMAGE, 'queue')
        compare_notification(timing)
        benchmark(after, 'after', NEW_IMAGE, queue=True)
        write('complete.json', {'baseline': BASELINE, 'stage_seconds': 30,
                               'cpu_count': os.cpu_count(),
                               'memory': Path('/proc/meminfo').read_text().splitlines()[0],
                               'kernel': os.uname().release,
                               'postgres': sql('SHOW server_version')})
        print('ДЗ 3: результаты записаны в artifacts/stage3')
    finally:
        compose('stop', 'api', 'relay', 'worker', check=False)
        for database in databases:
            sql(f'DROP DATABASE IF EXISTS {database} WITH (FORCE)')


def demo(resume):
    if resume:
        saved = json.loads(STATE.read_text(encoding='utf8'))
        database, ticket = saved['database'], int(saved['ticket_id'])
        if not database.startswith('dz3_demo_') or not database.removeprefix('dz3_demo_').isalnum():
            raise ValueError('Unexpected demo database name')
        options = env(database)
        compose('up', '-d', '--wait', 'db', 'broker', env=options)
        monitor.start_api(options)
        compose('up', '-d', '--no-deps', 'relay', 'worker', env=options)
        queue = options['TICKET_QUEUE']
        for _ in range(60):
            count = sql(f'SELECT count(*) FROM timur_kuzin.ticket_notifications WHERE ticket_id={ticket}', database)
            if count == '1':
                break
            time.sleep(.25)
        else:
            raise RuntimeError('The worker left the initial notification pending')
        original_time = sql(f'SELECT created_at FROM timur_kuzin.ticket_notifications WHERE ticket_id={ticket}', database)
        compose('exec', '-T', 'worker', 'python', '-m', 'app.notification_worker', 'replay', str(ticket), env=options)
        for _ in range(60):
            queues = output('exec', '-T', '--user', 'rabbitmq', 'broker', 'rabbitmqctl', '-q', 'list_queues',
                            'name', 'messages', 'messages_unacknowledged', env=options)
            row = next((line.split() for line in queues.splitlines() if line.startswith(queue + '\t')), [])
            if row[1:] == ['0', '0']:
                break
            time.sleep(.25)
        else:
            raise RuntimeError('The replay did not drain from the queue')
        assert sql(f'SELECT created_at FROM timur_kuzin.ticket_notifications WHERE ticket_id={ticket}', database) == original_time
        write('demo-queue.json', dict(saved, ready_after=0, notifications_after_replay=1, replay_preserved_original=True))
        print(f'Повтор обработан, уведомление одно: http://localhost:28382/tickets/{ticket}')
        return
    compose('up', '-d', '--wait', 'db', 'broker')
    database = 'dz3_demo_' + uuid.uuid4().hex[:8]
    initialize(database)
    options = env(database)
    compose('stop', 'worker', env=options)
    monitor.start_api(options)
    compose('up', '-d', '--no-deps', '--force-recreate', 'relay', env=options)
    ticket = probe('paused', options)['ticket']['id']
    queue = options['TICKET_QUEUE']
    ready = False
    for _ in range(60):
        queues = output('exec', '-T', '--user', 'rabbitmq', 'broker', 'rabbitmqctl', '-q', 'list_queues',
                        'name', 'messages_ready', 'consumers', env=options)
        row = next((line.split() for line in queues.splitlines() if line.startswith(queue + '\t')), [])
        if row[1:] == ['1', '0']:
            ready = True
            break
        time.sleep(.25)
    if not ready:
        raise RuntimeError('Expected exactly one ready message and no consumers')
    state = dict(database=database, ticket_id=ticket, queue=queue, ready_before=1, consumers_before=0)
    STATE.write_text(json.dumps(state), encoding='utf8')
    print(f'Заявка {ticket}, очередь {queue}, сообщений Ready: 1. Панель: http://localhost:28372/')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['experiment', 'after-only', 'demo', 'resume'])
    parser.add_argument('--skip-build', action='store_true')
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    monitor.WORK.mkdir(parents=True, exist_ok=True)
    os.environ.update(RUN_UID=str(os.getuid()), RUN_GID=str(os.getgid()))
    if args.action in ('experiment', 'after-only'):
        experiment(args.action == 'experiment' and not args.skip_build, args.action == 'after-only')
    else:
        demo(args.action == 'resume')
