import re

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from .models import STORAGE_LOCATIONS, TRANSFER_POINT, Pallet, Shuttle, User

CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]*$")


class PalletSerializer(serializers.ModelSerializer):
    loaded_by = serializers.SlugRelatedField(slug_field="username", read_only=True)
    unloaded_by = serializers.SlugRelatedField(slug_field="username", read_only=True)

    class Meta:
        model = Pallet
        fields = ["id", "pallet_number", "barcode", "product", "quantity", "location",
                  "loaded_at", "loaded_by", "unloaded_at", "unloaded_by"]
        read_only_fields = fields


class LoadSerializer(serializers.Serializer):
    pallet_number = serializers.CharField(max_length=32)
    barcode = serializers.CharField(min_length=4, max_length=64)
    product = serializers.CharField(max_length=120)
    quantity = serializers.IntegerField(min_value=1, max_value=100_000)
    location = serializers.CharField(max_length=2)

    def _code(self, value, label):
        value = value.strip().upper()
        if not CODE_RE.match(value):
            raise serializers.ValidationError(f"{label} may contain only letters, digits and hyphens.")
        return value

    def validate_pallet_number(self, value):
        value = self._code(value, "Pallet number")
        if Pallet.objects.filter(pallet_number=value, unloaded_at__isnull=True).exists():
            raise serializers.ValidationError(f"Pallet {value} is already in stock.")
        return value

    def validate_barcode(self, value):
        value = self._code(value, "Barcode")
        if Pallet.objects.filter(barcode=value, unloaded_at__isnull=True).exists():
            raise serializers.ValidationError("A pallet with this barcode is already in stock.")
        return value

    def validate_product(self, value):
        value = " ".join(value.split())
        if not value:
            raise serializers.ValidationError("Product name is required.")
        return value

    def validate_location(self, value):
        value = value.strip().upper()
        if value == TRANSFER_POINT:
            raise serializers.ValidationError("A1 is the transfer point and cannot store pallets.")
        if value not in STORAGE_LOCATIONS:
            raise serializers.ValidationError("Choose a storage location from B1 to E5.")
        if Pallet.objects.filter(location=value, unloaded_at__isnull=True).exists():
            raise serializers.ValidationError(f"{value} is already occupied.")
        return value


class ShuttleSerializer(serializers.ModelSerializer):
    class Meta:
        model = Shuttle
        fields = ["identifier", "status", "battery_percent", "updated_at"]


def _check_password(value, user=None):
    try:
        validate_password(value, user)
    except DjangoValidationError as e:
        raise serializers.ValidationError(list(e.messages))
    if any(c.isspace() for c in value):
        raise serializers.ValidationError("Password must not contain whitespace.")
    return value


class UserSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=True, max_length=128)
    username = serializers.RegexField(r"^[A-Za-z0-9_.-]{3,150}$", max_length=150,
                                      error_messages={"invalid": "3-150 letters, digits, '_', '.', '-'."})

    class Meta:
        model = User
        fields = ["id", "username", "role", "is_active", "date_joined", "last_login", "password"]
        read_only_fields = ["id", "date_joined", "last_login"]

    def validate_username(self, value):
        qs = User.objects.filter(username__iexact=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("That username is taken.")
        return value

    def validate_password(self, value):
        return _check_password(value, User(username=self.initial_data.get("username", "")))

    def create(self, data):
        return User.objects.create_user(**data)


class UserUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["role", "is_active"]


class PasswordSerializer(serializers.Serializer):
    password = serializers.CharField(max_length=128)

    def validate_password(self, value):
        return _check_password(value, self.context.get("user"))
