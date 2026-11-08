"""Read paths. Fixture input for mapping extraction."""

from django.db import connection


def open_orders():
    """Orders awaiting fulfilment."""
    return Order.objects.raw("SELECT order_id FROM orders WHERE status = 'open'")


def dynamic_orders(fragment):
    """Ad-hoc slice; the table is computed at call time."""
    return Order.objects.raw("SELECT * FROM " + fragment)


def count_shipments():
    """How many shipments exist right now."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM shipments")
        row = cursor.fetchone()
    return row[0] if row else 0
