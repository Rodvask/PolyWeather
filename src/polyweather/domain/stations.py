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
# Airport reference points (decimal degrees, WGS84) from public aerodrome data.
_COORDINATES = {
    "KATL": (33.6367, -84.4281),
    "KAUS": (30.1945, -97.6699),
    "KORD": (41.9786, -87.9048),
    "KDAL": (32.8471, -96.8518),
    "KDEN": (39.8561, -104.6737),
    "KBKF": (39.7017, -104.7513),
    "KHOU": (29.6454, -95.2789),
    "KLAX": (33.9425, -118.4081),
    "KMIA": (25.7959, -80.2870),
    "KLGA": (40.7769, -73.8740),
    "KSFO": (37.6190, -122.3749),
    "KSEA": (47.4502, -122.3088),
    "KNYC": (40.7789, -73.9692),
    "KMDW": (41.7860, -87.7524),
    "EHAM": (52.3086, 4.7639),
    "LTAC": (40.1281, 32.9951),
    "ZBAA": (40.0801, 116.5846),
    "SAEZ": (-34.8222, -58.5358),
    "RKPK": (35.1795, 128.9382),
    "FACT": (-33.9649, 18.6017),
    "ZUUU": (30.5785, 103.9471),
    "ZUCK": (29.7192, 106.6417),
    "ZGGG": (23.3924, 113.2988),
    "EFHK": (60.3172, 24.9633),
    "LTFM": (41.2753, 28.7519),
    "OEJN": (21.6796, 39.1565),
    "OPKC": (24.9065, 67.1608),
    "WMKK": (2.7456, 101.7099),
    "EGLC": (51.5053, 0.0553),
    "VILK": (26.7606, 80.8903),
    "LEMD": (40.4719, -3.5626),
    "RPLL": (14.5086, 121.0198),
    "MMMX": (19.4363, -99.0721),
    "LIMC": (45.6306, 8.7231),
    "UUWW": (55.5915, 37.2615),
    "EDDM": (48.3538, 11.7861),
    "MPMG": (8.9733, -79.5556),
    "LFPB": (48.9694, 2.4414),
    "ZSQD": (36.3619, 120.0883),
    "SBGR": (-23.4356, -46.4731),
    "RKSI": (37.4691, 126.4505),
    "ZSPD": (31.1434, 121.8052),
    "ZGSZ": (22.6393, 113.8107),
    "WSSS": (1.3502, 103.9940),
    "RCSS": (25.0694, 121.5525),
    "LLBG": (32.0114, 34.8867),
    "RJTT": (35.5523, 139.7798),
    "CYYZ": (43.6772, -79.6306),
    "EPWA": (52.1657, 20.9671),
    "NZWN": (-41.3272, 174.8053),
    "ZHHH": (30.7838, 114.2081),
    "ZHCC": (34.5197, 113.8409),
    "ZSJN": (36.8572, 117.2160),
    "HKO": (22.3022, 114.1742),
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
    # Registry order is the default when a city has several stations (Denver:
    # KDEN before KBKF); an event's resolutionSource overrides it.
    for station in _BY_ID.values():
        if station.venue is venue and station.slug_city == normalized:
            return station
    return None


def all_stations() -> tuple[StationSpec, ...]:
    return tuple(_BY_ID.values())


def trading_stations() -> tuple[StationSpec, ...]:
    """Active Polymarket.com stations that settle on routine METARs."""
    return tuple(
        station
        for station in _BY_ID.values()
        if station.venue is Venue.POLYMARKET_GLOBAL
        and station.active
        and station.source is SettlementSource.METAR_ROUTINE
    )
