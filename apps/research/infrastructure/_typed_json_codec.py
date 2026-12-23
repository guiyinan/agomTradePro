"""Canonical tagged values for Research ledgers with per-codec allowlists."""

from __future__ import annotations

import types
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields, is_dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from typing import cast, get_args, get_origin, get_type_hints


@dataclass(frozen=True)
class _TypedJsonCodec:
    """Keep tag handling independent of the envelope and domain policy."""

    label: str
    error: type[ValueError]
    records: Mapping[str, type[object]]
    enums: Mapping[str, type[Enum]]
    record_label: str = "type"

    def encode(self, value: object) -> object:
        """Encode a tagged value using the local record registry."""

        if isinstance(value, Enum):
            return {"$enum": type(value).__name__, "$value": value.value}
        if isinstance(value, Decimal):
            return {"$decimal": self._decimal_text(value)}
        if isinstance(value, datetime):
            return {"$datetime": self._utc_text(value)}
        if isinstance(value, date):
            return {"$date": value.isoformat()}
        if is_dataclass(value) and not isinstance(value, type):
            type_name = type(value).__name__
            if type_name not in self.records:
                raise self.error(f"unregistered {self.label} {self.record_label}: {type_name}")
            return {
                "$type": type_name,
                "$fields": {
                    item.name: self.encode(getattr(value, item.name)) for item in fields(value)
                },
            }
        if isinstance(value, tuple):
            return {"$tuple": [self.encode(item) for item in value]}
        if value is None or type(value) in {str, int, bool}:
            return value
        raise self.error(f"unsupported {self.label} value: {type(value).__name__}")

    def decode(self, value: object) -> object:
        """Restore tagged values using only the supplied registries."""

        if value is None or type(value) in {str, int, bool}:
            return value
        if not isinstance(value, dict):
            raise self.error(f"tagged {self.label} value must be an object")
        tagged = cast(dict[str, object], value)
        keys = set(tagged)
        if keys == {"$enum", "$value"}:
            enum_name = self._string(tagged["$enum"], "enum name")
            enum_type = self.enums.get(enum_name)
            if enum_type is None:
                raise self.error(f"unknown {self.label} enum type")
            return enum_type(self._string(tagged["$value"], "enum value"))
        if keys == {"$decimal"}:
            text = self._string(tagged["$decimal"], "Decimal")
            try:
                decimal_result = Decimal(text)
            except ArithmeticError as error:
                raise self.error(f"invalid {self.label} Decimal") from error
            if not self._canonical_decimal(decimal_result, text):
                raise self.error(f"noncanonical {self.label} Decimal")
            return decimal_result
        if keys == {"$datetime"}:
            text = self._string(tagged["$datetime"], "datetime")
            try:
                datetime_result = self._parse_datetime(text)
            except ValueError as error:
                raise self.error(f"invalid {self.label} datetime") from error
            if self._utc_text(datetime_result) != text:
                raise self.error(f"noncanonical {self.label} datetime")
            return datetime_result
        if keys == {"$date"}:
            text = self._string(tagged["$date"], "date")
            try:
                date_result = date.fromisoformat(text)
            except ValueError as error:
                raise self.error(f"invalid {self.label} date") from error
            if date_result.isoformat() != text:
                raise self.error(f"noncanonical {self.label} date")
            return date_result
        if keys == {"$tuple"}:
            members = tagged["$tuple"]
            if not isinstance(members, list):
                raise self.error(f"{self.label} tuple members must be a list")
            return tuple(self.decode(item) for item in members)
        if keys == {"$type", "$fields"}:
            return self._decode_dataclass(tagged)
        raise self.error(f"unknown or noncanonical {self.label} tag")

    def _decode_dataclass(self, tagged: dict[str, object]) -> object:
        type_name = self._string(tagged["$type"], "dataclass type")
        target_type = self.records.get(type_name)
        if target_type is None or not is_dataclass(target_type):
            raise self.error(f"unknown {self.label} dataclass type")
        raw_fields = tagged["$fields"]
        if not isinstance(raw_fields, dict) or any(not isinstance(key, str) for key in raw_fields):
            raise self.error(f"{self.label} dataclass fields must be an object")
        field_values = cast(dict[str, object], raw_fields)
        target_fields = fields(target_type)
        expected_names = {item.name for item in target_fields}
        if set(field_values) != expected_names:
            raise self.error(f"{self.label} dataclass fields are missing or extra")
        decoded_fields = {name: self.decode(field_values[name]) for name in expected_names}
        hints = get_type_hints(target_type)
        for field_name, field_value in decoded_fields.items():
            if not _matches_type(field_value, hints[field_name]):
                raise self.error(f"{self.label} field type mismatch: {field_name}")
        return self._construct(
            cast(Callable[..., object], target_type),
            decoded_fields,
            tuple(item.name for item in target_fields if not item.init),
        )

    def _construct(
        self,
        constructor: Callable[..., object],
        values: dict[str, object],
        computed: tuple[str, ...],
    ) -> object:
        # Promotion archives pass every persisted field to the constructor.
        try:
            return constructor(**values)
        except (TypeError, ValueError) as error:
            raise self.error(f"{self.label} dataclass validation failed") from error

    def strict_object(
        self,
        payload: object,
        expected_keys: set[str],
        field_name: str,
    ) -> dict[str, object]:
        """Require a JSON object with exactly the specified keys."""

        if not isinstance(payload, dict) or any(not isinstance(key, str) for key in payload):
            raise self.error(f"{field_name} must be an object")
        result = cast(dict[str, object], payload)
        if set(result) != expected_keys:
            raise self.error(f"{field_name} keys are missing or extra")
        return result

    def _string(self, value: object, field_name: str) -> str:
        if type(value) is not str:
            raise self.error(f"{field_name} must be a string")
        return value

    def _canonical_decimal(self, value: Decimal, text: str) -> bool:
        return self._decimal_text(value) == text

    def _parse_datetime(self, text: str) -> datetime:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))

    def _decimal_text(self, value: Decimal) -> str:
        if not value.is_finite():
            raise self.error(f"{self.label} Decimal must be finite")
        normalized = value.normalize()
        return "0" if normalized == 0 else format(normalized, "f")

    def _utc_text(self, value: datetime) -> str:
        if value.tzinfo is None or value.utcoffset() is None:
            raise self.error(f"{self.label} datetime must be aware")
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


class _MonitoringJsonCodec(_TypedJsonCodec):
    """Monitoring v1 preserves Decimal scale, UTC offsets and computed seals."""

    def _construct(
        self,
        constructor: Callable[..., object],
        values: dict[str, object],
        computed: tuple[str, ...],
    ) -> object:
        # Computed fields must be re-derived, never supplied by the archive.
        arguments = {key: value for key, value in values.items() if key not in computed}
        try:
            restored = constructor(**arguments)
        except (AttributeError, TypeError, ValueError) as error:
            raise self.error(f"{self.label} dataclass validation failed") from error
        if any(getattr(restored, name) != values[name] for name in computed):
            raise self.error(f"{self.label} computed seal validation failed")
        return restored

    def _string(self, value: object, field_name: str) -> str:
        return super()._string(value, f"{self.label} {field_name}")

    def _canonical_decimal(self, value: Decimal, text: str) -> bool:
        return value.is_finite() and self._decimal_text(value) == text

    def _decimal_text(self, value: Decimal) -> str:
        if not value.is_finite():
            raise self.error(f"{self.label} Decimal must be finite")
        return format(value, "f")

    def _parse_datetime(self, text: str) -> datetime:
        return datetime.fromisoformat(text)

    def _utc_text(self, value: datetime) -> str:
        if value.tzinfo is None or value.utcoffset() is None:
            raise self.error(f"{self.label} datetime must be timezone-aware")
        return value.astimezone(UTC).isoformat()


def _matches_type(value: object, expected: object) -> bool:
    origin = get_origin(expected)
    arguments = get_args(expected)
    if origin is types.UnionType:
        return any(_matches_type(value, item) for item in arguments)
    if origin is tuple:
        if not isinstance(value, tuple):
            return False
        if len(arguments) == 2 and arguments[1] is Ellipsis:
            return all(_matches_type(item, arguments[0]) for item in value)
        return len(value) == len(arguments) and all(
            _matches_type(item, item_type) for item, item_type in zip(value, arguments, strict=True)
        )
    if expected is type(None):
        return value is None
    if expected is bool:
        return type(value) is bool
    if expected is int:
        return type(value) is int
    if expected is str:
        return type(value) is str
    if expected is datetime:
        return type(value) is datetime
    if expected is date:
        return type(value) is date
    if expected is Decimal:
        return type(value) is Decimal
    return isinstance(expected, type) and isinstance(value, expected)
