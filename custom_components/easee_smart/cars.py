"""Cars: open for every brand. Each car is a set of entities from any integration."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

MAX_CARS = 6
DEFAULT_CAPACITY = 60.0
DEFAULT_CAR_TARGET = 100
CONF_CARS = "cars"

# Fields of one car (stored as a dict in options["cars"])
F_NAME = "name"
F_DEVICE = "device_id"
F_IMAGE = "image"
F_SOC = "soc"
F_CAPACITY = "capacity"
F_TARGET = "target"
F_PLUG = "plug"
F_START = "start_entity"
F_REFRESH = "refresh_entity"
F_LIMIT = "limit_entity"
F_RANGE = "range_entity"
F_MAX_KW = "max_kw"
ENTITY_FIELDS = (F_SOC, F_PLUG, F_START, F_REFRESH, F_LIMIT, F_RANGE)

# Domains that can be "pressed" or "turned on"
ACTION_DOMAINS = ["switch", "button", "script", "input_boolean", "input_button"]


@dataclass(frozen=True)
class Car:
    """One car the charger can see."""

    index: int
    name: str
    soc_entity: str | None
    capacity: float
    plug_entity: str | None
    target: int
    image: str | None = None
    device_id: str | None = None
    start_entity: str | None = None
    refresh_entity: str | None = None
    limit_entity: str | None = None
    range_entity: str | None = None
    raw: dict = field(default_factory=dict, compare=False)


def car_from_dict(index: int, d: dict[str, Any]) -> Car:
    return Car(
        index=index,
        name=(d.get(F_NAME) or "").strip() or f"Auto {index + 1}",
        soc_entity=d.get(F_SOC) or None,
        capacity=float(d.get(F_CAPACITY) or DEFAULT_CAPACITY),
        plug_entity=d.get(F_PLUG) or None,
        target=int(d.get(F_TARGET) or DEFAULT_CAR_TARGET),
        image=(d.get(F_IMAGE) or "").strip() or None,
        device_id=d.get(F_DEVICE) or None,
        start_entity=d.get(F_START) or None,
        refresh_entity=d.get(F_REFRESH) or None,
        limit_entity=d.get(F_LIMIT) or None,
        range_entity=d.get(F_RANGE) or None,
        raw=dict(d),
    )


def cars_from_options(opts: dict[str, Any]) -> list[Car]:
    """Configured cars; migrates the single battery sensor of v1.3."""
    raw = opts.get(CONF_CARS)
    if isinstance(raw, list):
        return [car_from_dict(i, d) for i, d in enumerate(raw) if isinstance(d, dict)]
    if opts.get("soc_entity"):
        return [
            car_from_dict(
                0,
                {F_NAME: "Auto 1", F_SOC: opts["soc_entity"], F_CAPACITY: opts.get("battery_capacity")},
            )
        ]
    return []


# --------------------------------------------------------------------- detect
NOT_A_CAR = re.compile(
    r"iphone|ipad|phone|pixel|galaxy_s|watch|tablet|laptop|macbook|airpods|remote|"
    r"door|window|motion|thermostat|smoke|bms|powerwall|home_battery|thuisaccu|victron|"
    r"inverter|ups|energysocket|p1_meter|ac_system|multiplus|quattro|cerbo|solarcharger|"
    r"battery_monitor|smartshunt|bmv|vebus|ve_bus|zonneplan|homewizard",
    re.I,
)
SOC_HINT = re.compile(r"ev_battery_level|state_of_charge|\bsoc\b|_soc|battery_level|charge_level|accuniveau|battery", re.I)
SOC_EXCLUDE = re.compile(r"soh|health|gezondheid|target|doel|limit|range|temperature|12v|aux|capacity|voltage", re.I)
PLUG_HINT = re.compile(r"plug|cable|kabel|stekker|charger_connected|connected_to_charger|plugged", re.I)
START_HINT = re.compile(r"start_charg|charge_start|charging_start|^switch\..*charg(e|ing|er)(_switch)?$|laden_starten|charge_control", re.I)
START_EXCLUDE = re.compile(r"climate|heat|defrost|seat|window|steering|port|schedule|limit", re.I)
REFRESH_HINT = re.compile(r"force_update|refresh|update_data|request_update|wake|ververs|poll|sync", re.I)
LIMIT_HINT = re.compile(r"charge_limit|charging_limit|target_soc|target_state_of_charge|ac_charging_limit|charge_target|max_soc|laadlimiet|laaddoel", re.I)
RANGE_HINT = re.compile(r"range|actieradius|bereik", re.I)
CAR_HINT = re.compile(r"odometer|kilometerstand|mileage|\bvin\b|_vin$|range|actieradius|plug|stekker|charging_state|laadstatus", re.I)
CAPACITY_HINT = re.compile(r"battery_capacity|capacity|capaciteit|kapazit", re.I)


def _dc(hass: HomeAssistant, entry: er.RegistryEntry) -> str | None:
    state = hass.states.get(entry.entity_id)
    if state is not None and state.attributes.get("device_class"):
        return state.attributes["device_class"]
    return entry.device_class or entry.original_device_class


def _unit(hass: HomeAssistant, entry: er.RegistryEntry) -> str | None:
    state = hass.states.get(entry.entity_id)
    return state.attributes.get("unit_of_measurement") if state else entry.unit_of_measurement


def state_age_s(hass: HomeAssistant, entity_id: str | None, now: datetime | None = None) -> float | None:
    """Seconds since the entity last reported (changed or not); None when unknown."""
    state = hass.states.get(entity_id) if entity_id else None
    if state is None:
        return None
    stamp = max(
        (t for t in (getattr(state, "last_reported", None), getattr(state, "last_updated", None)) if isinstance(t, datetime)),
        default=None,
    )
    if stamp is None:
        return None
    return max(0.0, ((now or datetime.now(UTC)) - stamp).total_seconds())


def _recency(hass: HomeAssistant, entity_id: str) -> float:
    """Sort key: the most recently updated entity first (unknown age last)."""
    age = state_age_s(hass, entity_id)
    return age if age is not None else float("inf")


def _usable(hass: HomeAssistant, entity_id: str) -> bool:
    state = hass.states.get(entity_id)
    return state is not None and state.state not in ("unavailable",)


def _pick(entries: list[er.RegistryEntry], regex: re.Pattern, exclude: re.Pattern | None = None) -> str | None:
    hits = [
        e for e in entries
        if regex.search(e.entity_id) or regex.search(str(e.original_name or "")) or regex.search(str(e.translation_key or ""))
    ]
    if exclude:
        hits = [e for e in hits if not exclude.search(e.entity_id)]
    return sorted(hits, key=lambda e: e.entity_id)[0].entity_id if hits else None


def detect_car_entities(hass: HomeAssistant, device_id: str) -> dict[str, Any]:
    """Guess every entity Easee Smart can use from one car device (any brand)."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get(device_id)
    entries = [
        e for e in er.async_entries_for_device(ent_reg, device_id)
        if not e.disabled_by
    ]
    out: dict[str, Any] = {F_DEVICE: device_id}
    if device:
        out[F_NAME] = device.name_by_user or device.name

    sensors = [e for e in entries if e.domain == "sensor"]
    socs = [
        e for e in sensors
        if (_dc(hass, e) == "battery" or _unit(hass, e) == "%")
        and SOC_HINT.search(f"{e.entity_id} {e.original_name or ''} {e.translation_key or ''}")
        and not SOC_EXCLUDE.search(e.entity_id)
        and _usable(hass, e.entity_id)
    ]
    if socs:
        # Some integrations expose two battery levels and one of them is only refreshed now and then:
        # among equally named candidates the one that reported most recently wins.
        best = sorted(
            socs,
            key=lambda e: (
                0 if re.search(r"ev_battery_level|state_of_charge|soc", e.entity_id) else 1,
                _recency(hass, e.entity_id),
                e.entity_id,
            ),
        )[0]
        out[F_SOC] = best.entity_id

    plugs = [e for e in entries if e.domain == "binary_sensor" and (_dc(hass, e) == "plug" or PLUG_HINT.search(e.entity_id))]
    if plugs:
        out[F_PLUG] = sorted(plugs, key=lambda e: (0 if _dc(hass, e) == "plug" else 1, e.entity_id))[0].entity_id

    actions = [e for e in entries if e.domain in ("switch", "button")]
    start = _pick(actions, START_HINT, START_EXCLUDE)
    if start:
        out[F_START] = start
    refresh = _pick([e for e in entries if e.domain == "button"], REFRESH_HINT)
    if refresh:
        out[F_REFRESH] = refresh
    limit = _pick([e for e in entries if e.domain == "number"], LIMIT_HINT)
    if limit:
        out[F_LIMIT] = limit
    rng = _pick([e for e in sensors if _dc(hass, e) == "distance" or RANGE_HINT.search(e.entity_id)], RANGE_HINT, re.compile(r"total|odometer|kilometerstand", re.I))
    if rng:
        out[F_RANGE] = rng

    for e in sensors:  # usable battery size, e.g. Victron "Battery capacity"
        if CAPACITY_HINT.search(f"{e.entity_id} {e.original_name or ''}") and not re.search(r"soh|health|%", str(_unit(hass, e) or "")):
            state = hass.states.get(e.entity_id)
            try:
                value = float(state.state) if state else None
            except (TypeError, ValueError):
                value = None
            if value and 5 <= value <= 250:
                out[F_CAPACITY] = round(value, 1)
                break

    for e in entries:  # a picture the integration already provides (Tesla, VW, Mercedes …)
        state = hass.states.get(e.entity_id)
        if state is not None and state.attributes.get("entity_picture"):
            out[F_IMAGE] = state.attributes["entity_picture"]
            break
    return out


def _car_score(hass: HomeAssistant, ent_reg: er.EntityRegistry, device_id: str) -> int:
    """How much a device looks like a car besides having a battery level."""
    score = 0
    for e in er.async_entries_for_device(ent_reg, device_id):
        if e.disabled_by:
            continue
        text = f"{e.entity_id} {e.original_name or ''} {e.translation_key or ''}"
        if e.domain == "device_tracker":
            score += 1
        elif e.domain == "binary_sensor" and (_dc(hass, e) == "plug" or PLUG_HINT.search(text)):
            score += 2
        elif e.domain == "sensor" and (_dc(hass, e) == "distance" or CAR_HINT.search(text)):
            score += 2
        elif e.domain in ("switch", "button", "number") and (LIMIT_HINT.search(text) or START_HINT.search(e.entity_id)):
            score += 1
    return score


def suggest_car_devices(hass: HomeAssistant, exclude: set[str] | None = None) -> list[str]:
    """Devices that look like a car: an EV battery level plus range, plug, odometer or similar."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    exclude = exclude or set()
    found: dict[str, int] = {}
    for e in ent_reg.entities.values():
        if (
            e.domain != "sensor"
            or e.disabled_by
            or not e.device_id
            or e.device_id in exclude
            or e.device_id in found
            or _dc(hass, e) != "battery"
            or not re.search(r"ev_battery|state_of_charge|\bsoc\b|_soc", e.entity_id, re.I)
            or SOC_EXCLUDE.search(e.entity_id)
            or NOT_A_CAR.search(e.entity_id)
            or not _usable(hass, e.entity_id)
        ):
            continue
        device = dev_reg.async_get(e.device_id)
        label = f"{device.name_by_user or device.name or ''} {device.model or ''}" if device else ""
        if NOT_A_CAR.search(label):
            continue
        score = _car_score(hass, ent_reg, e.device_id)
        if score >= 2:  # a battery alone is not enough (home batteries, phones …)
            found[e.device_id] = score
    return sorted(found, key=lambda d: -found[d])


def _name_tokens(name: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", name.lower()) if len(t) >= 3 and t not in ("auto", "car", "the", "van")]


def find_car_soc(hass: HomeAssistant, car: dict[str, Any]) -> str | None:
    """Find the battery level of a car that has none linked yet.

    1. The car's own device, if one is linked (any brand).
    2. Otherwise a battery-level sensor of a car-like device whose name contains the name of the car.
    3. Otherwise the only car-like device in Home Assistant that is not linked to another car.
    """
    device_id = car.get(F_DEVICE)
    if device_id:
        return detect_car_entities(hass, device_id).get(F_SOC)
    ent_reg = er.async_get(hass)
    tokens = _name_tokens(str(car.get(F_NAME) or ""))
    if tokens:
        hits = []
        for e in ent_reg.entities.values():
            if e.domain != "sensor" or e.disabled_by or not _usable(hass, e.entity_id):
                continue
            text = f"{e.entity_id} {e.original_name or ''}".lower()
            if (
                any(t in text for t in tokens)
                and (_dc(hass, e) == "battery" or _unit(hass, e) == "%")
                and SOC_HINT.search(text)
                and not SOC_EXCLUDE.search(e.entity_id)
                and not NOT_A_CAR.search(e.entity_id)
            ):
                hits.append(e)
        if hits:
            return sorted(hits, key=lambda e: (_recency(hass, e.entity_id), e.entity_id))[0].entity_id
    suggested = suggest_car_devices(hass)
    if len(suggested) == 1:
        return detect_car_entities(hass, suggested[0]).get(F_SOC)
    return None


def fill_missing_car_entities(hass: HomeAssistant, car: dict[str, Any]) -> dict[str, Any]:
    """The car as configured, with every empty entity field filled in from what can be detected."""
    filled = dict(car)
    if car.get(F_DEVICE):
        found = detect_car_entities(hass, car[F_DEVICE])
        for key in (*ENTITY_FIELDS, F_IMAGE, F_CAPACITY):
            if not filled.get(key) and found.get(key):
                filled[key] = found[key]
    if not filled.get(F_SOC):
        soc = find_car_soc(hass, filled)
        if soc:
            filled[F_SOC] = soc
    return filled
