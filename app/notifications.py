from datetime import datetime, timezone

from sqlalchemy.dialects.postgresql import insert

from .models import TicketNotification


def acknowledge_ticket(db, ticket_id):
    statement = insert(TicketNotification).values(
        ticket_id=ticket_id,
        message=f'Заявка № {ticket_id} принята',
        created_at=datetime.now(timezone.utc),
    )
    db.execute(statement.on_conflict_do_nothing(index_elements=['ticket_id']))
