from datetime import timedelta
from unittest import mock

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Pallet, Shuttle, User
from .serializers import LoadSerializer

PW = "Correct-Horse-Battery-9"


class ApiTests(TestCase):
    def setUp(self):
        for role in User.Role.values:
            User.objects.create_user(username=role, password=PW, role=role)
        Shuttle.objects.create(identifier="SHUTTLE-01", battery_percent=80)

    def client_for(self, username):
        c = APIClient()
        r = c.post("/api/auth/login/", {"username": username, "password": PW}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        c.credentials(HTTP_AUTHORIZATION=f"Token {r.data['token']}")
        return c

    def load(self, c, **over):
        data = {"pallet_number": "p-1", "barcode": "1234567", "product": " Bolts ", "quantity": 5, "location": "b2"}
        return c.post("/api/pallets/", {**data, **over}, format="json")

    def test_health_is_public(self):
        self.assertEqual(self.client.get("/health/").status_code, 200)

    def test_requires_login(self):
        self.assertEqual(APIClient().get("/api/warehouse/").status_code, 401)

    def test_bad_login(self):
        r = APIClient().post("/api/auth/login/", {"username": "admin", "password": "nope"}, format="json")
        self.assertEqual(r.status_code, 401)

    def test_role_matrix(self):
        expected = {  # (load, dashboard, users)
            "admin": (201, 200, 200), "technician": (201, 403, 403), "auditor": (403, 200, 403)}
        for i, (role, codes) in enumerate(expected.items()):
            c = self.client_for(role)
            got = (self.load(c, pallet_number=f"P{i}", barcode=f"BC{i}000", location=f"C{i + 1}").status_code,
                   c.get("/api/dashboard/").status_code, c.get("/api/users/").status_code)
            self.assertEqual(got, codes, role)
            self.assertEqual(c.get("/api/warehouse/").status_code, 200)
            self.assertEqual(c.get("/api/shuttle/").status_code, 200)

    def test_load_normalizes_and_validates(self):
        c = self.client_for("technician")
        r = self.load(c)
        self.assertEqual(r.status_code, 201)
        self.assertEqual((r.data["pallet_number"], r.data["location"], r.data["product"]), ("P-1", "B2", "Bolts"))
        self.assertIn("location", self.load(c, pallet_number="P-2", barcode="7654321").data)  # occupied
        self.assertIn("pallet_number", self.load(c, location="B3", barcode="7654321").data)  # dup in stock
        self.assertIn("location", self.load(c, pallet_number="P-3", barcode="111111", location="A1").data)
        self.assertIn("location", self.load(c, pallet_number="P-3", barcode="111111", location="F9").data)
        self.assertIn("quantity", self.load(c, pallet_number="P-3", barcode="111111", location="B3", quantity=0).data)

    def test_unload_frees_location_and_is_not_repeatable(self):
        c = self.client_for("technician")
        pid = self.load(c).data["id"]
        self.assertEqual(c.post(f"/api/pallets/{pid}/unload/").status_code, 200)
        self.assertEqual(c.post(f"/api/pallets/{pid}/unload/").status_code, 409)
        b2 = next(l for l in c.get("/api/warehouse/").data["locations"] if l["code"] == "B2")
        self.assertIsNone(b2["pallet"])
        self.assertEqual(self.load(c).status_code, 201)  # same number/location can be reused

    def test_history_last_point_matches_live_state(self):
        now = timezone.now()
        Pallet.objects.create(pallet_number="OLD", barcode="0000", product="x", quantity=1, location="E5",
                              loaded_at=now - timedelta(days=3), unloaded_at=now - timedelta(days=1))
        c = self.client_for("auditor")
        self.load(self.client_for("technician"))
        d = c.get("/api/dashboard/").data
        self.assertEqual(len(d["history"]), 7)
        self.assertEqual(d["history"][-1]["occupied"], d["summary"]["occupied"])
        self.assertEqual(d["history"][-1]["occupied"], 1)
        self.assertEqual(d["history"][-3]["occupied"], 1)  # OLD was in stock at end of that day

    def test_admin_user_lifecycle(self):
        a = self.client_for("admin")
        r = a.post("/api/users/", {"username": "newtech", "password": "short", "role": "technician"}, format="json")
        self.assertIn("password", r.data)
        r = a.post("/api/users/", {"username": "newtech", "password": PW, "role": "technician"}, format="json")
        self.assertEqual(r.status_code, 201)
        uid = r.data["id"]
        t = self.client_for("newtech")
        self.assertEqual(a.patch(f"/api/users/{uid}/", {"is_active": False}, format="json").status_code, 200)
        self.assertEqual(t.get("/api/auth/me/").status_code, 401)  # session revoked
        self.assertEqual(APIClient().post("/api/auth/login/", {"username": "newtech", "password": PW}).status_code, 401)
        me = User.objects.get(username="admin").id
        self.assertEqual(a.patch(f"/api/users/{me}/", {"role": "auditor"}, format="json").status_code, 400)

    def test_db_rejects_two_pallets_in_one_location(self):
        now = timezone.now()
        Pallet.objects.create(pallet_number="A", barcode="1111", product="x", quantity=1, location="B2", loaded_at=now)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Pallet.objects.create(pallet_number="B", barcode="2222", product="x", quantity=1, location="B2", loaded_at=now)

    def test_lost_race_returns_409(self):
        c = self.client_for("technician")
        self.assertEqual(self.load(c).status_code, 201)
        # Simulate a second request that validated before the first one committed.
        with mock.patch.object(LoadSerializer, "validate_location", lambda self, v: v.upper()):
            r = self.load(c, pallet_number="P-2", barcode="7654321")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(Pallet.objects.filter(unloaded_at__isnull=True).count(), 1)

    def test_pallet_search_includes_unloaded_and_is_auditor_only(self):
        t = self.client_for("technician")
        pid = self.load(t).data["id"]
        t.post(f"/api/pallets/{pid}/unload/")
        self.assertEqual(t.get("/api/pallets/search/?q=P-1").status_code, 403)
        a = self.client_for("auditor")
        self.assertEqual(a.get("/api/pallets/search/?q=P").status_code, 400)
        hits = a.get("/api/pallets/search/?q=bolt").data
        self.assertEqual([h["pallet_number"] for h in hits], ["P-1"])
        self.assertIsNotNone(hits[0]["unloaded_at"])

    def test_shuttle_reports_last_movement(self):
        t = self.client_for("technician")
        self.assertIsNone(t.get("/api/shuttle/").data["last_movement"])
        pid = self.load(t).data["id"]
        m = t.get("/api/shuttle/").data["last_movement"]
        self.assertEqual((m["kind"], m["to"]), ("load", "B2"))
        t.post(f"/api/pallets/{pid}/unload/")
        m = t.get("/api/shuttle/").data["last_movement"]
        self.assertEqual((m["kind"], m["from"], m["to"], m["pallet_number"]), ("unload", "B2", "A1", "P-1"))
