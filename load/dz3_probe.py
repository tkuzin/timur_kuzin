"""HTTP measurements from inside the Docker network."""
import json
import sys
import time

import httpx


def main():
    mode = sys.argv[1]
    with httpx.Client(base_url='http://api:8082', timeout=35) as client:
        login = client.post('/api/login', json={'username': 'operator', 'password': 'timur-demo-2026'})
        login.raise_for_status()
        if mode == 'summary':
            start = time.perf_counter()
            response = client.get('/api/summary')
            elapsed = (time.perf_counter() - start) * 1000
            response.raise_for_status()
            print(json.dumps(dict(prefix='timur_kuzin', input='GET /api/summary',
                                  ms=elapsed, queries=int(response.headers['X-SQL-Queries']),
                                  sql_ms=float(response.headers['X-SQL-Ms']), result=response.json())))
            return
        start = time.perf_counter()
        response = client.post('/api/tickets', json={'title': 'ДЗ 3 — проверка уведомления',
                                                 'body': 'Одинаковое действие для двух способов обработки',
                                                 'category_id': 1})
        elapsed = (time.perf_counter() - start) * 1000
        response.raise_for_status()
        ticket = response.json()
        endpoint = f'/api/tickets/{ticket["id"]}/notification'
        if mode == 'paused':
            assert client.get(endpoint).json()['notification'] is None
            print(json.dumps(dict(ticket=ticket, response_ms=elapsed)))
            return
        while time.perf_counter() - start < 30:
            poll = client.get(endpoint)
            poll.raise_for_status()
            notification = poll.json()['notification']
            if notification is not None:
                assert notification['ticket_id'] == ticket['id']
                print(json.dumps(dict(ticket=ticket, response_ms=elapsed,
                                      visible_ms=(time.perf_counter() - start) * 1000,
                                      notification=notification), ensure_ascii=False))
                return
            time.sleep(.025)
        raise RuntimeError(f'No notification for ticket {ticket["id"]}')


if __name__ == '__main__':
    main()
