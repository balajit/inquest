"""Shipment model. Fixture input for mapping extraction."""

from django.db import models


class Shipment(models.Model):
    """One outbound shipment."""

    tracking_id = models.CharField(max_length=64)

    class Meta:
        db_table = "shipments"
