"""Station registry and venue/source mapping."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from zoneinfo import ZoneInfo

from polyweather.domain.models import SettlementSource, Unit, Venue


@dataclass(frozen=True, slots=True)
class StationSpec:
    venue: Venue
    station_id: str
    icao: str
    name: str
    city: str
    slug_city: str
    timezone: str
    unit: Unit
    bracket_width: Decimal
    source: SettlementSource
    active: bool = True
    latitude: float | None = None
    longitude: float | None = None


_US = [
    ("KATL", "Hartsfield-Jackson", "Atlanta", "America/New_York"),
    ("KAUS", "Austin-Bergstrom", "Austin", "America/Chicago"),
    ("KORD", "Chicago O'Hare", "Chicago", "America/Chicago"),
    ("KDAL", "Dallas Love Field", "Dallas", "America/Chicago"),
    ("KDEN", "Denver International", "Denver", "America/Denver"),
    ("KBKF", "Buckley Space Force Base", "Denver", "America/Denver"),
    ("KHOU", "Houston Hobby", "Houston", "America/Chicago"),
    ("KLAX", "Los Angeles International", "Los Angeles", "America/Los_Angeles"),
    ("KMIA", "Miami International", "Miami", "America/New_York"),
    ("KLGA", "New York LaGuardia", "New York", "America/New_York"),
    ("KSFO", "San Francisco International", "San Francisco", "America/Los_Angeles"),
    ("KSEA", "Seattle-Tacoma", "Seattle", "America/Los_Angeles"),
]

_INTERNATIONAL = [
    ("EHAM", "Amsterdam Schiphol", "Amsterdam", "Europe/Amsterdam"),
    ("LTAC", "Ankara Esenboga", "Ankara", "Europe/Istanbul"),
    ("ZBAA", "Beijing Capital", "Beijing", "Asia/Shanghai"),
    ("SAEZ", "Buenos Aires Ezeiza", "Buenos Aires", "America/Argentina/Buenos_Aires"),
    ("RKPK", "Busan Gimhae", "Busan", "Asia/Seoul"),
    ("FACT", "Cape Town International", "Cape Town", "Africa/Johannesburg"),
    ("ZUUU", "Chengdu Shuangliu", "Chengdu", "Asia/Shanghai"),
    ("ZUCK", "Chongqing Jiangbei", "Chongqing", "Asia/Shanghai"),
    ("ZGGG", "Guangzhou Baiyun", "Guangzhou", "Asia/Shanghai"),
    ("EFHK", "Helsinki Vantaa", "Helsinki", "Europe/Helsinki"),
    ("LTFM", "Istanbul Airport", "Istanbul", "Europe/Istanbul"),
    ("OEJN", "Jeddah King Abdulaziz", "Jeddah", "Asia/Riyadh"),
    ("OPKC", "Karachi Jinnah", "Karachi", "Asia/Karachi"),
    ("WMKK", "Kuala Lumpur International", "Kuala Lumpur", "Asia/Kuala_Lumpur"),
    ("EGLC", "London City", "London", "Europe/London"),
    ("VILK", "Lucknow Chaudhary Charan Singh", "Lucknow", "Asia/Kolkata"),
    ("LEMD", "Madrid Barajas", "Madrid", "Europe/Madrid"),
    ("RPLL", "Manila NAIA", "Manila", "Asia/Manila"),
    ("MMMX", "Mexico City Benito Juarez", "Mexico City", "America/Mexico_City"),
    ("LIMC", "Milan Malpensa", "Milan", "Europe/Rome"),
    ("UUWW", "Moscow Vnukovo", "Moscow", "Europe/Moscow"),
    ("EDDM", "Munich Franz Josef Strauss", "Munich", "Europe/Berlin"),
    ("MPMG", "Panama City Marcos A. Gelabert", "Panama City", "America/Panama"),
    ("LFPB", "Paris Le Bourget", "Paris", "Europe/Paris"),
    ("ZSQD", "Qingdao Jiaodong", "Qingdao", "Asia/Shanghai"),
    ("SBGR", "Sao Paulo Guarulhos", "Sao Paulo", "America/Sao_Paulo"),
    ("RKSI", "Seoul Incheon", "Seoul", "Asia/Seoul"),
    ("ZSPD", "Shanghai Pudong", "Shanghai", "Asia/Shanghai"),
    ("ZGSZ", "Shenzhen Bao'an", "Shenzhen", "Asia/Shanghai"),
    ("WSSS", "Singapore Changi", "Singapore", "Asia/Singapore"),
    ("RCSS", "Taipei Songshan", "Taipei", "Asia/Taipei"),
    ("LLBG", "Tel Aviv Ben Gurion", "Tel Aviv", "Asia/Jerusalem"),
    ("RJTT", "Tokyo Haneda", "Tokyo", "Asia/Tokyo"),
    ("CYYZ", "Toronto Pearson", "Toronto", "America/Toronto"),
    ("EPWA", "Warsaw Chopin", "Warsaw", "Europe/Warsaw"),
    ("NZWN", "Wellington International", "Wellington", "Pacific/Auckland"),
    ("ZHHH", "Wuhan Tianhe", "Wuhan", "Asia/Shanghai"),
    ("ZHCC", "Zhengzhou Xinzheng", "Zhengzhou", "Asia/Shanghai"),
    ("ZSJN", "Jinan Yaoqiang", "Jinan", "Asia/Shanghai"),
]

_US_VENUE = [
    ("KNYC", "New York Central Park", "New York", "America/New_York"),
    ("KMDW", "Chicago Midway", "Chicago", "America/Chicago"),
    ("KSFO", "San Francisco International", "San Francisco", "America/Los_Angeles"),
    ("KMIA", "Miami International", "Miami", "America/New_York"),
    ("KLAX", "Los Angeles International", "Los Angeles", "America/Los_Angeles"),
]


_SLUG_CITY_OVERRIDES = {"New York": "nyc"}
_INACTIVE_ICAOS = {"ZSJN", "ZHCC"}
_COORDINATES = {
    "KLAX": (33.9425, -118.4081),
    "KHOU": (29.6454, -95.2789),
    "KDEN": (39.8561, -104.6737),
    "KBKF": (39.7017, -104.7513),
    "KSEA": (47.4502, -122.3088),
    "KMIA": (25.7959, -80.2870),
}


def _slug_city(city: str) -> str:
    return _SLUG_CITY_OVERRIDES.get(city, city.lower().replace(" ", "-"))


def _station(
    venue: Venue,
    icao: str,
    name: str,
    city: str,
    timezone: str,
    unit: Unit,
    source: SettlementSource,
    width: Decimal,
    active: bool = True,
) -> StationSpec:
    ZoneInfo(timezone)  # fail fast on an invalid IANA timezone
    coordinates = _COORDINATES.get(icao)
    return StationSpec(
        venue=venue,
        station_id=f"{venue.value}:{icao}",
        icao=icao,
        name=name,
        city=city,
        slug_city=_slug_city(city),
        timezone=timezone,
        unit=unit,
        bracket_width=width,
        source=source,
        active=active,
        latitude=coordinates[0] if coordinates else None,
        longitude=coordinates[1] if coordinates else None,
    )


def _build_registry() -> tuple[dict[tuple[Venue, str], StationSpec], dict[str, StationSpec]]:
    specs: list[StationSpec] = []
    for icao, name, city, tz in _US:
        specs.append(
            _station(
                Venue.POLYMARKET_GLOBAL,
                icao,
                name,
                city,
                tz,
                Unit.F,
                SettlementSource.METAR_ROUTINE,
                Decimal(2),
            )
        )
    for icao, name, city, tz in _INTERNATIONAL:
        specs.append(
            _station(
                Venue.POLYMARKET_GLOBAL,
                icao,
                name,
                city,
                tz,
                Unit.C,
                SettlementSource.METAR_ROUTINE,
                Decimal(1),
                active=icao not in _INACTIVE_ICAOS,
            )
        )
    specs.append(
        _station(
            Venue.POLYMARKET_GLOBAL,
            "HKO",
            "Hong Kong Observatory",
            "Hong Kong",
            "Asia/Hong_Kong",
            Unit.C,
            SettlementSource.HKO,
            Decimal(1),
        )
    )
    for icao, name, city, tz in _US_VENUE:
        specs.append(
            _station(
                Venue.POLYMARKET_US,
                icao,
                name,
                city,
                tz,
                Unit.F,
                SettlementSource.NWS_CLI,
                Decimal(2),
            )
        )

    by_key = {(spec.venue, spec.icao): spec for spec in specs}
    by_id = {spec.station_id: spec for spec in specs}
    return by_key, by_id


_BY_KEY, _BY_ID = _build_registry()


def get_station(venue: Venue, icao: str) -> StationSpec | None:
    return _BY_KEY.get((venue, icao.upper()))


def require_station(venue: Venue, icao: str) -> StationSpec:
    station = get_station(venue, icao)
    if station is None:
        raise KeyError(f"unknown station {venue.value}:{icao}")
    return station


def get_station_by_id(station_id: str) -> StationSpec | None:
    return _BY_ID.get(station_id)


def get_station_by_slug_city(
    city_slug: str,
    venue: Venue = Venue.POLYMARKET_GLOBAL,
) -> StationSpec | None:
    normalized = city_slug.lower()
    # Prefer the Phase 0/1 shortlist when a city has more than one station
    # (Denver has KDEN and KBKF); resolutionSource overrides this default.
    for station in initial_stations():
        if station.venue is venue and station.slug_city == normalized:
            return station
    for station in _BY_ID.values():
        if station.venue is venue and station.slug_city == normalized:
            return station
    return None


def all_stations() -> tuple[StationSpec, ...]:
    return tuple(_BY_ID.values())


def initial_stations() -> tuple[StationSpec, ...]:
    """Five US stations selected for the Phase 0/1 shortlist."""
    return tuple(
        require_station(Venue.POLYMARKET_GLOBAL, icao)
        for icao in ("KLAX", "KHOU", "KDEN", "KSEA", "KMIA")
    )
