from django.contrib.auth.models import AbstractUser
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q

COLUMNS = "ABCDE"
ROWS = "12345"
TRANSFER_POINT = "A1"
ALL_LOCATIONS = [c + r for r in ROWS for c in COLUMNS]  # row-major: A1, B1, ... E5
STORAGE_LOCATIONS = [loc for loc in ALL_LOCATIONS if loc != TRANSFER_POINT]


class User(AbstractUser):
    class Role(models.TextChoices):
        ADMIN = "admin"
        AUDITOR = "auditor"
        TECHNICIAN = "technician"

    role = models.CharField(max_length=16, choices=Role.choices, default=Role.AUDITOR)


class Pallet(models.Model):
    """A pallet that has been loaded into storage.

    The row is kept after unload (unloaded_at set) so it doubles as the movement
    log: the occupancy at any instant t is the number of pallets with
    loaded_at <= t and (unloaded_at is null or unloaded_at > t).
    """

    pallet_number = models.CharField(max_length=32)
    barcode = models.CharField(max_length=64)
    product = models.CharField(max_length=120)
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1), MaxValueValidator(100_000)])
    location = models.CharField(max_length=2, choices=[(l, l) for l in STORAGE_LOCATIONS])
    loaded_at = models.DateTimeField()
    loaded_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    unloaded_at = models.DateTimeField(null=True, blank=True)
    unloaded_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["location"]
        constraints = [
            # One pallet per storage location, and pallet number / barcode unique
            # among pallets currently in stock. Enforced by the DB so concurrent
            # loads cannot both succeed.
            models.UniqueConstraint(fields=["location"], condition=Q(unloaded_at__isnull=True), name="one_pallet_per_location"),
            models.UniqueConstraint(fields=["pallet_number"], condition=Q(unloaded_at__isnull=True), name="unique_pallet_number_in_stock"),
            models.UniqueConstraint(fields=["barcode"], condition=Q(unloaded_at__isnull=True), name="unique_barcode_in_stock"),
            models.CheckConstraint(condition=~Q(location=TRANSFER_POINT), name="not_stored_at_transfer_point"),
        ]
        indexes = [models.Index(fields=["loaded_at"]), models.Index(fields=["unloaded_at"])]


class Shuttle(models.Model):
    class Status(models.TextChoices):
        IDLE = "idle"
        BUSY = "busy"
        CHARGING = "charging"
        FAULT = "fault"

    identifier = models.CharField(max_length=32, unique=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.IDLE)
    battery_percent = models.PositiveSmallIntegerField(validators=[MaxValueValidator(100)])
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(battery_percent__lte=100), name="battery_0_100")]


class AuthToken(models.Model):
    """Per-session API token (DRF's built-in Token allows only one per user,
    so logging out one browser would log out every other)."""

    key = models.CharField(max_length=40, primary_key=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="auth_tokens")
    created = models.DateTimeField(auto_now_add=True)
