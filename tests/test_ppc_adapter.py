"""Tests for the PPC adapter's built-in vs library data paths."""

from datetime import UTC, datetime
from decimal import Decimal
import logging
from unittest.mock import AsyncMock, MagicMock, patch

from obis_parser import OBIS
from py_ppc_smgw.types import FirmwareVersion, Meter, Reading as LibReading
import pytest

from custom_components.ppc_smgw.gateways.ppc.const import (
    DEFAULT_MODEL,
    MANUFACTURER,
    MAX_METERS_PER_POLL,
    METER_READ_TIME_BUDGET,
)
from custom_components.ppc_smgw.gateways.ppc.ppc_smgw import PPC_SMGW
from custom_components.ppc_smgw.gateways.reading import Information, Reading

_ADAPTER = "custom_components.ppc_smgw.gateways.ppc.ppc_smgw"


def _make_adapter() -> PPC_SMGW:
    """Build a real PPC_SMGW adapter with a stub websession/logger."""
    return PPC_SMGW(
        host="https://192.168.1.200/cgi-bin/hanservice.cgi",
        username="testuser",
        password="testpass",
        websession=MagicMock(),
        logger=logging.getLogger("test.ppc_adapter"),
    )


def _library_client_mock(meters=None, readings=None, firmware=None) -> MagicMock:
    """Return a MagicMock that behaves as the PPCSMGWClient async context manager."""
    client = MagicMock()
    client.get_meters = AsyncMock(return_value=meters or [])
    client.get_meter_reading = AsyncMock(return_value=readings or {})
    client.get_firmware_versions = AsyncMock(return_value=firmware or [])
    client.reboot = AsyncMock()

    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=client)
    cm.__aexit__ = AsyncMock(return_value=None)
    factory = MagicMock(return_value=cm)
    factory.client = client  # convenience handle for assertions
    return factory


@pytest.mark.asyncio
class TestPPCAdapterDataPath:
    """Tests for PPC adapter data retrieval and mapping."""

    async def test_dynamic_obis_discovery_activated(self):
        """PPC adapter enables dynamic OBIS discovery by default."""
        adapter = _make_adapter()

        assert adapter.dynamic_obis_discovery_enabled is True

    async def test_adapter_maps_canonical_readings_and_firmware(self):
        """Adapter maps library readings to canonical Information data."""
        adapter = _make_adapter()

        naive = datetime(2024, 12, 20, 16, 0, 1)  # tz-naive on purpose
        older = datetime(2024, 12, 20, 15, 0, 0)
        readings = {
            OBIS(1, 0, 1, 8, 0): LibReading(
                value="724.9204", timestamp=naive, obis=OBIS(1, 0, 1, 8, 0)
            ),
            OBIS(1, 0, 2, 8, 0): LibReading(
                value="3.0557", timestamp=older, obis=OBIS(1, 0, 2, 8, 0)
            ),
        }
        firmware = [
            FirmwareVersion(component="smgw-bootstream", version="33918", checksum="x"),
            FirmwareVersion(component="smgw-services", version="34868", checksum="y"),
        ]
        factory = _library_client_mock(
            meters=[Meter(mid="mid", name="n")],
            readings=readings,
            firmware=firmware,
        )

        with patch(f"{_ADAPTER}.PPCSMGWClient", factory):
            result = await adapter.get_data()

        assert isinstance(result, Information)
        assert result.model == DEFAULT_MODEL
        assert result.manufacturer == MANUFACTURER
        assert result.firmware_version == "33918-34868"
        # Readings mapped to the integration's own Reading type, tz-aware.
        assert isinstance(result.readings[OBIS(1, 0, 1, 8, 0)], Reading)
        assert isinstance(result.readings[OBIS(1, 0, 1, 8, 0)].value, Decimal)
        assert result.readings[OBIS(1, 0, 1, 8, 0)].value == Decimal("724.9204")
        assert result.readings[OBIS(1, 0, 1, 8, 0)].timestamp.tzinfo is not None
        assert result.readings[OBIS(1, 0, 1, 8, 0)].obis == OBIS(1, 0, 1, 8, 0)
        assert isinstance(result.readings[OBIS(1, 0, 2, 8, 0)].value, Decimal)
        assert result.readings[OBIS(1, 0, 2, 8, 0)].value == Decimal("3.0557")
        assert result.readings[OBIS(1, 0, 2, 8, 0)].obis == OBIS(1, 0, 2, 8, 0)
        assert all(isinstance(k, OBIS) for k in result.readings)
        # last_update is the newest reading timestamp.
        assert result.last_update == adapter._as_aware(naive)
        # The single meter is read exactly once.
        factory.client.get_meter_reading.assert_awaited_once()

    async def test_adapter_reads_all_meters(self):
        """Import and export on separate meters are both returned."""
        adapter = _make_adapter()

        ts = datetime(2024, 12, 20, 16, 0, 1)
        import_readings = {
            OBIS(1, 0, 1, 8, 0): LibReading(
                value="724.9204", timestamp=ts, obis=OBIS(1, 0, 1, 8, 0)
            ),
        }
        export_readings = {
            OBIS(1, 0, 2, 8, 0): LibReading(
                value="3.0557", timestamp=ts, obis=OBIS(1, 0, 2, 8, 0)
            ),
        }
        factory = _library_client_mock(
            meters=[Meter(mid="m1", name="import"), Meter(mid="m2", name="export")],
            firmware=[],
        )
        factory.client.get_meter_reading = AsyncMock(
            side_effect=[import_readings, export_readings]
        )

        with patch(f"{_ADAPTER}.PPCSMGWClient", factory):
            result = await adapter.get_data()

        assert result.readings[OBIS(1, 0, 1, 8, 0)].value == 724.9204
        assert result.readings[OBIS(1, 0, 2, 8, 0)].value == 3.0557
        assert factory.client.get_meter_reading.await_count == 2

    async def test_adapter_duplicate_obis_keeps_first(self):
        """The same OBIS on two meters keeps the first value."""
        adapter = _make_adapter()

        ts = datetime(2024, 12, 20, 16, 0, 1)
        first = {
            OBIS(1, 0, 1, 8, 0): LibReading(
                value="1.0", timestamp=ts, obis=OBIS(1, 0, 1, 8, 0)
            ),
        }
        second = {
            OBIS(1, 0, 1, 8, 0): LibReading(
                value="2.0", timestamp=ts, obis=OBIS(1, 0, 1, 8, 0)
            ),
        }
        factory = _library_client_mock(
            meters=[Meter(mid="m1", name="a"), Meter(mid="m2", name="b")],
            firmware=[],
        )
        factory.client.get_meter_reading = AsyncMock(side_effect=[first, second])

        with patch(f"{_ADAPTER}.PPCSMGWClient", factory):
            result = await adapter.get_data()

        assert result.readings[OBIS(1, 0, 1, 8, 0)].value == 1.0

    async def test_adapter_failed_meter_keeps_other_readings(self):
        """A failing meter is skipped; readings of the others are returned."""
        adapter = _make_adapter()

        ts = datetime(2024, 12, 20, 16, 0, 1)
        ok = {
            OBIS(1, 0, 1, 8, 0): LibReading(
                value="724.9204", timestamp=ts, obis=OBIS(1, 0, 1, 8, 0)
            ),
        }
        factory = _library_client_mock(
            meters=[Meter(mid="m1", name="a"), Meter(mid="m2", name="b")],
            firmware=[],
        )
        factory.client.get_meter_reading = AsyncMock(
            side_effect=[ok, RuntimeError("boom")]
        )

        with patch(f"{_ADAPTER}.PPCSMGWClient", factory):
            result = await adapter.get_data()

        assert result.readings[OBIS(1, 0, 1, 8, 0)].value == 724.9204
        assert OBIS(1, 0, 2, 8, 0) not in result.readings

    async def test_adapter_all_meters_failing_raises(self):
        """If every meter fails, the error is propagated to the coordinator."""
        adapter = _make_adapter()
        factory = _library_client_mock(
            meters=[Meter(mid="m1", name="a"), Meter(mid="m2", name="b")],
            firmware=[],
        )
        factory.client.get_meter_reading = AsyncMock(
            side_effect=[RuntimeError("one"), RuntimeError("two")]
        )

        with (
            patch(f"{_ADAPTER}.PPCSMGWClient", factory),
            pytest.raises(RuntimeError, match="two"),
        ):
            await adapter.get_data()

    async def test_adapter_caps_number_of_meters(self):
        """No more than MAX_METERS_PER_POLL meters are read per poll."""
        adapter = _make_adapter()
        meters = [
            Meter(mid=f"m{i}", name=str(i)) for i in range(MAX_METERS_PER_POLL + 3)
        ]
        factory = _library_client_mock(meters=meters, firmware=[])

        with patch(f"{_ADAPTER}.PPCSMGWClient", factory):
            await adapter.get_data()

        assert factory.client.get_meter_reading.await_count == MAX_METERS_PER_POLL

    async def test_adapter_stops_after_time_budget(self):
        """Remaining meters are skipped once the time budget is used up."""
        adapter = _make_adapter()
        factory = _library_client_mock(
            meters=[Meter(mid="m1", name="a"), Meter(mid="m2", name="b")],
            firmware=[],
        )
        # start, check before meter 1, check before meter 2 (past deadline)
        clock = iter([0.0, 0.0, METER_READ_TIME_BUDGET + 1.0])

        with (
            patch(f"{_ADAPTER}.PPCSMGWClient", factory),
            patch(f"{_ADAPTER}.time.monotonic", side_effect=lambda: next(clock)),
        ):
            await adapter.get_data()

        assert factory.client.get_meter_reading.await_count == 1

    async def test_adapter_duplicate_obis_still_updates_last_update(self):
        """A skipped duplicate with a newer timestamp still advances last_update."""
        adapter = _make_adapter()

        older = datetime(2024, 12, 20, 15, 0, 0)
        newer = datetime(2024, 12, 20, 16, 0, 0)
        first = {
            OBIS(1, 0, 1, 8, 0): LibReading(
                value="1.0", timestamp=older, obis=OBIS(1, 0, 1, 8, 0)
            ),
        }
        second = {
            OBIS(1, 0, 1, 8, 0): LibReading(
                value="2.0", timestamp=newer, obis=OBIS(1, 0, 1, 8, 0)
            ),
        }
        factory = _library_client_mock(
            meters=[Meter(mid="m1", name="a"), Meter(mid="m2", name="b")],
            firmware=[],
        )
        factory.client.get_meter_reading = AsyncMock(side_effect=[first, second])

        with patch(f"{_ADAPTER}.PPCSMGWClient", factory):
            result = await adapter.get_data()

        assert result.readings[OBIS(1, 0, 1, 8, 0)].value == 1.0
        assert result.last_update == adapter._as_aware(newer)

    async def test_adapter_no_meters_gives_empty_readings(self):
        """No meters → empty readings and a tz-aware now() fallback."""
        adapter = _make_adapter()
        factory = _library_client_mock(meters=[], firmware=[])

        with patch(f"{_ADAPTER}.PPCSMGWClient", factory):
            result = await adapter.get_data()

        assert result.readings == {}
        assert result.last_update.tzinfo is not None
        assert result.firmware_version == "-"
        factory.client.get_meter_reading.assert_not_awaited()


def _fw(*components) -> list[FirmwareVersion]:
    """Build a FirmwareVersion list from (component, version) pairs."""
    return [
        FirmwareVersion(component=c, version=v, checksum="x") for c, v in components
    ]


class TestConstructFirmwareVersion:
    """_construct_firmware_version joins two known components, tolerating gaps.

    The firmware string is cosmetic (PPC exposes no changelog), so a missing
    component must degrade the string rather than raise and break the poll.
    """

    @pytest.mark.parametrize(
        ("firmware", "expected"),
        [
            (
                _fw(("smgw-bootstream", "33918"), ("smgw-services", "34868")),
                "33918-34868",
            ),
            (_fw(("smgw-bootstream", "33918")), "33918-"),  # services missing
            (_fw(("smgw-services", "34868")), "-34868"),  # bootstream missing
            (_fw(), "-"),  # nothing reported
            (_fw(("smgw-other", "1")), "-"),  # only unrelated components
        ],
    )
    def test_joins_and_tolerates_missing_components(self, firmware, expected):
        assert PPC_SMGW._construct_firmware_version(firmware) == expected


class TestCoerceReadingValue:
    """_coerce_reading_value converts finite numeric strings to Decimal."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("724.9204", Decimal("724.9204")),
            ("1LGZ0001", "1LGZ0001"),
            ("NaN", "NaN"),
            ("Infinity", "Infinity"),
        ],
    )
    def test_coerces_finite_numeric_strings(self, raw, expected):
        result = PPC_SMGW._coerce_reading_value(raw)
        assert type(result) is type(expected)
        assert result == expected


class TestAsAware:
    """_as_aware only touches naive datetimes; None and aware pass through."""

    def test_none_passes_through(self):
        assert PPC_SMGW._as_aware(None) is None

    def test_aware_datetime_is_returned_unchanged(self):
        aware = datetime(2024, 12, 20, 16, 0, 1, tzinfo=UTC)
        assert PPC_SMGW._as_aware(aware) is aware

    def test_naive_datetime_becomes_aware(self):
        result = PPC_SMGW._as_aware(datetime(2024, 12, 20, 16, 0, 1))
        assert result.tzinfo is not None


@pytest.mark.asyncio
class TestPPCAdapterReboot:
    async def test_library_reboot_calls_reboot(self):
        adapter = _make_adapter()
        factory = _library_client_mock()

        with patch(f"{_ADAPTER}.PPCSMGWClient", factory):
            await adapter.reboot()

        factory.client.reboot.assert_awaited_once()
