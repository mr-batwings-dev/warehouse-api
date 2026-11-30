import secrets
from datetime import datetime, time, timedelta, timezone as dt_tz

from django.contrib.auth import authenticate
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle

from .auth import CanAudit, CanOperateStock, IsAdmin
from .models import ALL_LOCATIONS, STORAGE_LOCATIONS, TRANSFER_POINT, AuthToken, Pallet, Shuttle, User
from .serializers import (LoadSerializer, PalletSerializer, PasswordSerializer, ShuttleSerializer,
                          UserSerializer, UserUpdateSerializer)

HISTORY_DAYS = 7


def health(request):
    with connection.cursor() as c:
        c.execute("SELECT 1")
    return JsonResponse({"status": "ok"})


# ---- auth -------------------------------------------------------------------

def me_payload(user):
    return {"id": user.id, "username": user.username, "role": user.role}


class LoginThrottle(AnonRateThrottle):
    scope = "login"  # per-IP brute-force brake


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([LoginThrottle])
def login(request):
    user = authenticate(username=str(request.data.get("username", "")).strip(),
                        password=str(request.data.get("password", "")))
    if user is None:  # also covers deactivated users
        return Response({"detail": "Invalid username or password."}, status=status.HTTP_401_UNAUTHORIZED)
    token = AuthToken.objects.create(key=secrets.token_hex(20), user=user)
    User.objects.filter(pk=user.pk).update(last_login=timezone.now())
    return Response({"token": token.key, "user": me_payload(user)})


@api_view(["POST"])
def logout(request):
    request.auth.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)


@api_view(["GET"])
def me(request):
    return Response(me_payload(request.user))


# ---- warehouse ----------------------------------------------------------------

def in_stock():
    return Pallet.objects.filter(unloaded_at__isnull=True).select_related("loaded_by")


def summary(occupied):
    capacity = len(STORAGE_LOCATIONS)
    return {"capacity": capacity, "occupied": occupied, "free": capacity - occupied}


@api_view(["GET"])
def warehouse(request):
    by_loc = {p.location: PalletSerializer(p).data for p in in_stock()}
    locations = [
        {"code": code, "kind": "transfer" if code == TRANSFER_POINT else "storage", "pallet": by_loc.get(code)}
        for code in ALL_LOCATIONS
    ]
    return Response({"locations": locations, "summary": summary(len(by_loc)), "generated_at": timezone.now()})


@api_view(["POST"])
@permission_classes([CanOperateStock])
def load(request):
    """Palletize at A1 and transfer to the destination in one step."""
    s = LoadSerializer(data=request.data)
    s.is_valid(raise_exception=True)
    try:
        with transaction.atomic():
            pallet = Pallet.objects.create(**s.validated_data, loaded_at=timezone.now(), loaded_by=request.user)
    except IntegrityError:
        # Lost a race with another session between validation and insert.
        return Response({"detail": "The location, pallet number or barcode was just taken by another "
                                   "operation. Refresh and try again."}, status=status.HTTP_409_CONFLICT)
    return Response(PalletSerializer(pallet).data, status=status.HTTP_201_CREATED)


@api_view(["POST"])
@permission_classes([CanOperateStock])
def unload(request, pk):
    """Return the pallet to A1; it leaves stock. Keyed by pallet id (not location) so a
    stale screen cannot unload a different pallet that has since been put at that spot."""
    updated = Pallet.objects.filter(pk=pk, unloaded_at__isnull=True).update(
        unloaded_at=timezone.now(), unloaded_by=request.user)
    pallet = get_object_or_404(Pallet.objects.select_related("loaded_by", "unloaded_by"), pk=pk)
    if not updated:
        return Response({"detail": f"Pallet {pallet.pallet_number} was already unloaded."},
                        status=status.HTTP_409_CONFLICT)
    return Response(PalletSerializer(pallet).data)


@api_view(["GET"])
def shuttle(request):
    obj = Shuttle.objects.order_by("id").first()
    if obj is None:
        return Response({"detail": "No shuttle configured. Run `python manage.py seed_demo`."}, status=404)
    # Last transfer is derived from pallet timestamps (single shuttle, so every move was its move).
    last_load = Pallet.objects.order_by("-loaded_at").first()
    last_unload = Pallet.objects.filter(unloaded_at__isnull=False).order_by("-unloaded_at").first()
    moves = [(p.loaded_at, "load", "A1", p.location, p) for p in [last_load] if p]
    moves += [(p.unloaded_at, "unload", p.location, "A1", p) for p in [last_unload] if p]
    last = max(moves, key=lambda m: m[0], default=None)
    return Response({**ShuttleSerializer(obj).data, "last_movement": last and {
        "at": last[0], "kind": last[1], "from": last[2], "to": last[3], "pallet_number": last[4].pallet_number}})


@api_view(["GET"])
@permission_classes([CanAudit])
def pallet_search(request):
    """Look up pallets (in stock or already unloaded) by pallet number, barcode or product."""
    q = request.query_params.get("q", "").strip()
    if len(q) < 2:
        return Response({"detail": "Enter at least 2 characters to search."}, status=status.HTTP_400_BAD_REQUEST)
    qs = (Pallet.objects.filter(Q(pallet_number__icontains=q) | Q(barcode__icontains=q) | Q(product__icontains=q))
          .select_related("loaded_by", "unloaded_by").order_by("-loaded_at")[:50])
    return Response(PalletSerializer(qs, many=True).data)


def occupancy_at(t):
    return Pallet.objects.filter(Q(unloaded_at__isnull=True) | Q(unloaded_at__gt=t), loaded_at__lte=t).count()


@api_view(["GET"])
@permission_classes([CanAudit])
def dashboard(request):
    now = timezone.now()
    today = now.date()
    capacity = len(STORAGE_LOCATIONS)
    history = []
    for i in range(HISTORY_DAYS - 1, -1, -1):
        day = today - timedelta(days=i)
        # Daily value = occupancy at the end of the UTC day (today: right now).
        end = min(datetime.combine(day + timedelta(days=1), time.min, tzinfo=dt_tz.utc), now)
        occupied = occupancy_at(end)
        history.append({"date": day.isoformat(), "as_of": end, "occupied": occupied, "free": capacity - occupied})

    stock = list(in_stock())
    since = now - timedelta(days=HISTORY_DAYS)
    loads = Pallet.objects.filter(loaded_at__gte=since).count()
    unloads = Pallet.objects.filter(unloaded_at__gte=since).count()

    recent = Pallet.objects.filter(Q(loaded_at__gte=since) | Q(unloaded_at__gte=since)).select_related(
        "loaded_by", "unloaded_by")
    events = []
    for p in recent:
        if p.loaded_at >= since:
            events.append({"at": p.loaded_at, "kind": "load", "by": getattr(p.loaded_by, "username", None),
                           "pallet_number": p.pallet_number, "location": p.location})
        if p.unloaded_at and p.unloaded_at >= since:
            events.append({"at": p.unloaded_at, "kind": "unload", "by": getattr(p.unloaded_by, "username", None),
                           "pallet_number": p.pallet_number, "location": p.location})
    events.sort(key=lambda e: e["at"], reverse=True)

    return Response({
        "summary": summary(len(stock)),
        "total_quantity": sum(p.quantity for p in stock),
        "moves_last_7_days": {"loads": loads, "unloads": unloads},
        "history": history,
        "pallets": PalletSerializer(stock, many=True).data,
        "recent_movements": events[:30],
        "generated_at": now,
    })


# ---- user administration (admin only) -------------------------------------------

@api_view(["GET", "POST"])
@permission_classes([IsAdmin])
def users(request):
    if request.method == "GET":
        return Response(UserSerializer(User.objects.order_by("username"), many=True).data)
    s = UserSerializer(data=request.data)
    s.is_valid(raise_exception=True)
    return Response(UserSerializer(s.save()).data, status=status.HTTP_201_CREATED)


@api_view(["PATCH"])
@permission_classes([IsAdmin])
def user_detail(request, pk):
    user = get_object_or_404(User, pk=pk)
    s = UserUpdateSerializer(user, data=request.data, partial=True)
    s.is_valid(raise_exception=True)
    if user == request.user and (s.validated_data.get("role", user.role) != User.Role.ADMIN
                                 or s.validated_data.get("is_active") is False):
        return Response({"detail": "You cannot remove your own admin role or access."}, status=400)
    s.save()
    if not user.is_active:
        AuthToken.objects.filter(user=user).delete()  # revoke immediately
    return Response(UserSerializer(user).data)


@api_view(["POST"])
@permission_classes([IsAdmin])
def user_password(request, pk):
    user = get_object_or_404(User, pk=pk)
    s = PasswordSerializer(data=request.data, context={"user": user})
    s.is_valid(raise_exception=True)
    user.set_password(s.validated_data["password"])
    user.save(update_fields=["password"])
    AuthToken.objects.filter(user=user).exclude(pk=getattr(request.auth, "pk", None)).delete()
    return Response(status=status.HTTP_204_NO_CONTENT)
