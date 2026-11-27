"""Idempotent demo setup. Safe to re-run: it upserts the three demo accounts and the
shuttle, and only generates sample stock/history when the pallet table is empty.
It never deletes anything."""
import os
import random
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from warehouse.models import STORAGE_LOCATIONS, Pallet, Shuttle, User

DEMO_ACCOUNTS = [
    ("ADMIN", "demo_admin", User.Role.ADMIN),
    ("AUDITOR", "demo_auditor", User.Role.AUDITOR),
    ("TECHNICIAN", "demo_technician", User.Role.TECHNICIAN),
]
PRODUCTS = ["Copper wire 2.5mm", "M8 hex bolts", "Hydraulic fluid 20L", "Cardboard cartons", "LED panels",
            "Safety gloves", "Steel brackets", "PVC pipe 40mm", "Bearing 6204", "Shrink wrap rolls"]
SEED = 2026


class Command(BaseCommand):
    help = "Create/update demo accounts (from EVAL_* env vars), the shuttle, and sample history."

    def handle(self, *args, **opts):
        with transaction.atomic():
            users = self.seed_users()
            Shuttle.objects.get_or_create(identifier="SHUTTLE-01", defaults={"status": "idle", "battery_percent": 87})
            if Pallet.objects.exists():
                self.stdout.write("Pallets already present; sample history not regenerated.")
            else:
                n = self.seed_history(users.get(User.Role.TECHNICIAN))
                self.stdout.write(f"Generated {n} sample pallets over the past 7 days.")

    def seed_users(self):
        users = {}
        for key, default_name, role in DEMO_ACCOUNTS:
            username = os.environ.get(f"EVAL_{key}_USERNAME") or default_name
            password = os.environ.get(f"EVAL_{key}_PASSWORD")
            user = User.objects.filter(username=username).first()
            if user is None and not password:
                self.stderr.write(f"EVAL_{key}_PASSWORD not set; skipping creation of {username}.")
                continue
            user = user or User(username=username)
            user.role, user.is_active = role, True
            if password:
                user.set_password(password)
            user.save()
            users[role] = user
            self.stdout.write(f"Demo account ready: {username} ({role})")
        return users

    def seed_history(self, technician):
        """Deterministic (fixed RNG seed) replay of ~30 loads/unloads spread over the
        last 7 days, ending in the current stock. History is derived from these rows,
        so the chart's last point always equals the live map."""
        rng = random.Random(SEED)
        now = timezone.now().replace(microsecond=0)
        free, stock, count = list(STORAGE_LOCATIONS), [], 0

        def load(at):
            nonlocal count
            count += 1
            loc = free.pop(rng.randrange(len(free)))
            stock.append(Pallet.objects.create(
                pallet_number=f"PLT-{count:04d}", barcode=f"{rng.randrange(10**11, 10**12)}",
                product=rng.choice(PRODUCTS), quantity=rng.randint(5, 400), location=loc,
                loaded_at=at, loaded_by=technician))

        for i in range(9):  # opening stock, before the 7-day window
            load(now - timedelta(days=8, hours=i))
        t = now - timedelta(days=7)
        while True:
            t += timedelta(hours=rng.randint(3, 8), minutes=rng.randint(0, 59))
            if t >= now - timedelta(minutes=30):
                break
            if len(stock) > 4 and (not free or rng.random() < 0.5):
                p = stock.pop(rng.randrange(len(stock)))
                p.unloaded_at, p.unloaded_by = t, technician
                p.save(update_fields=["unloaded_at", "unloaded_by"])
                free.append(p.location)
            else:
                load(t)
        return count
