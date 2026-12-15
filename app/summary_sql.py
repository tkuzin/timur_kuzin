from sqlalchemy import text

from .db import SCHEMA


SUMMARY_QUERY = f"""
WITH first_replies AS (
    SELECT c.ticket_id, min(c.created_at) AS replied_at
    FROM {SCHEMA}.comments AS c
    JOIN {SCHEMA}.users AS u ON u.id = c.user_id AND u.is_staff
    GROUP BY c.ticket_id
)
SELECT c.id AS category_id, c.name, c.sla_minutes,
       count(t.id) AS total,
       count(t.id) FILTER (WHERE t.status <> 'closed') AS open,
       count(t.id) FILTER (
           WHERE coalesce(f.replied_at, CAST(:as_of AS timestamptz)) - t.created_at
                 > make_interval(mins => c.sla_minutes)
       ) AS breached
FROM {SCHEMA}.categories AS c
LEFT JOIN {SCHEMA}.tickets AS t ON t.category_id = c.id
LEFT JOIN first_replies AS f ON f.ticket_id = t.id
GROUP BY c.id, c.name, c.sla_minutes
ORDER BY c.id
"""


def summary_rows(db, now):
    rows = [dict(row) for row in db.execute(text(SUMMARY_QUERY), {"as_of": now}).mappings()]
    for row in rows:
        row["breached_share"] = row["breached"] / row["total"] if row["total"] else 0
    return rows
