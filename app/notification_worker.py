"""Publish committed outbox rows and consume RabbitMQ deliveries."""
import argparse
import os
import time

import pika
from sqlalchemy import select

from .db import Session
from .models import Ticket, TicketOutbox
from .notifications import acknowledge_ticket

QUEUE = os.getenv('TICKET_QUEUE', 'timur_kuzin.ticket.created')


def publish(channel, ticket_id):
    channel.basic_publish(
        exchange='', routing_key=QUEUE, body=str(ticket_id).encode('ascii'),
        mandatory=True,
        properties=pika.BasicProperties(delivery_mode=2, message_id=f'ticket.created:{ticket_id}'),
    )


def relay(connection, channel):
    channel.confirm_delivery()
    while True:
        with Session.begin() as db:
            events = db.scalars(
                select(TicketOutbox).order_by(TicketOutbox.ticket_id).limit(20)
                .with_for_update(skip_locked=True)
            ).all()
            for event in events:
                publish(channel, event.ticket_id)
                db.delete(event)
        connection.process_data_events(time_limit=.1 if events else .25)


def consume(channel):
    def handle(ch, method, properties, body):
        try:
            ticket_id = int(body)
            if ticket_id <= 0 or properties.message_id != f'ticket.created:{ticket_id}':
                raise ValueError('Invalid event')
        except ValueError:
            ch.basic_reject(method.delivery_tag, requeue=False)
            return
        # A failed transaction leaves the delivery unacknowledged. Closing the
        # connection requeues it. The unique ticket ID makes delivery idempotent.
        with Session.begin() as db:
            if db.get(Ticket, ticket_id) is not None:
                acknowledge_ticket(db, ticket_id)
        ch.basic_ack(method.delivery_tag)

    channel.basic_qos(prefetch_count=1)
    channel.basic_consume(queue=QUEUE, on_message_callback=handle)
    channel.start_consuming()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('role', choices=['relay', 'worker', 'replay'])
    parser.add_argument('ticket_id', nargs='?', type=int)
    args = parser.parse_args()
    params = pika.URLParameters(os.environ['AMQP_URL'])
    if args.role == 'replay' and (not args.ticket_id or args.ticket_id < 1):
        parser.error('replay requires a positive ticket ID')
    while True:
        try:
            with pika.BlockingConnection(params) as connection:
                channel = connection.channel()
                channel.queue_declare(queue=QUEUE, durable=True)
                if args.role == 'replay':
                    channel.confirm_delivery()
                    publish(channel, args.ticket_id)
                    return
                if args.role == 'relay':
                    relay(connection, channel)
                else:
                    consume(channel)
        except (pika.exceptions.AMQPError, OSError) as exc:
            if args.role == 'replay':
                raise
            print(f'RabbitMQ connection: {exc}', flush=True)
        except Exception as exc:
            if args.role == 'replay':
                raise
            print(f'{args.role}: {exc}', flush=True)
        time.sleep(1)


if __name__ == '__main__':
    main()
