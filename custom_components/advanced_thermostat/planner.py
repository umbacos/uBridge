"""Weekly schedule model and thermostat control rules."""

from datetime import datetime
from math import isfinite

DOMAIN = "advanced_thermostat"
MAX_TEMPLATES = 32


def temperature(value, low, high):
    """Validate a target in the thermostat's native unit."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Enter a numeric temperature.")
    if not isfinite(value) or not low <= value <= high:
        raise ValueError(f"Temperature must be between {low} and {high}.")
    return float(value)


def label(value):
    """Validate display names before storing them."""
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 32:
        raise ValueError("Names must contain 1–32 characters.")
    return value.strip()


def day_program(day):
    """Validate a 24-hour program using the two profile indices."""
    if (
        not isinstance(day, list)
        or len(day) != 24
        or any(type(slot) is not int or slot not in (0, 1) for slot in day)
    ):
        raise ValueError("Each day needs 24 hourly slots with profile index 0 or 1.")
    return day.copy()


def validate_plan(profiles, week, templates, low, high):
    """Return an independent, validated copy of a complete planner update."""
    if not isinstance(profiles, list) or len(profiles) != 2:
        raise ValueError("The planner needs exactly two temperature profiles.")
    if any(not isinstance(profile, dict) for profile in profiles):
        raise ValueError("Each profile needs a name and temperature.")
    clean_profiles = [
        {
            "name": label(profile.get("name")),
            "temperature": temperature(profile.get("temperature"), low, high),
        }
        for profile in profiles
    ]
    if clean_profiles[0]["name"].casefold() == clean_profiles[1]["name"].casefold():
        raise ValueError("Give the two profiles different names.")
    if not isinstance(week, list) or len(week) != 7:
        raise ValueError("The week needs seven days, starting on Monday.")
    if not isinstance(templates, list) or len(templates) > MAX_TEMPLATES:
        raise ValueError(f"The planner supports up to {MAX_TEMPLATES} named templates.")
    if any(not isinstance(item, dict) for item in templates):
        raise ValueError("Each template needs a name and a day program.")
    clean_templates = [
        {"name": label(item.get("name")), "hours": day_program(item.get("hours"))}
        for item in templates
    ]
    if len({item["name"].casefold() for item in clean_templates}) != len(clean_templates):
        raise ValueError("Template names must be unique.")
    return {
        "profiles": clean_profiles,
        "week": [day_program(day) for day in week],
        "templates": clean_templates,
    }


def default_settings(cooling, fahrenheit):
    """Start with a uniform Eco schedule and HVAC off."""
    comfort, eco = (24, 27) if cooling else (21, 17)
    if fahrenheit:
        comfort, eco = (round(value * 9 / 5 + 32) for value in (comfort, eco))
    return {
        "profiles": [
            {"name": "Comfort", "temperature": comfort},
            {"name": "Eco", "temperature": eco},
        ],
        "week": [[1] * 24 for _ in range(7)],
        "templates": [],
        "revision": 0,
        "override": None,
        "enabled": False,
    }


def parse_expiry(value, now):
    """Validate an optional timezone-aware override end time."""
    if value is None:
        return None
    try:
        expiry = datetime.fromisoformat(value)
    except (TypeError, ValueError) as err:
        raise ValueError("Enter a valid override expiry.") from err
    if expiry.utcoffset() is None or expiry <= now:
        raise ValueError("Override expiry must be a future time with a timezone.")
    return expiry.isoformat()


def effective_target(settings, local_now):
    """Resolve the current target, including an active manual override."""
    override = settings["override"]
    if override and (
        override["expires_at"] is None
        or datetime.fromisoformat(override["expires_at"]) > local_now
    ):
        return override["temperature"]
    profile = settings["week"][local_now.weekday()][local_now.hour]
    return settings["profiles"][profile]["temperature"]


def relay_demand(cooling, running, measured, target, tolerance):
    """Turn on outside the deadband and turn off at the target."""
    difference = measured - target if cooling else target - measured
    return difference > 0 if running else difference >= tolerance
