"""Integrity checks for the per-product parameter files."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.climate import HVACMode
from homeassistant.components.number import NumberDeviceClass
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import Platform
from homeassistant.util import slugify
import pytest

from custom_components.aqua_temp.common.api_types import API_TYPES, APIParam
from custom_components.aqua_temp.common.consts import (
    BITWORD_CODES,
    FAULT_WORD_CODES,
    INTEGER_CLOUD_TYPES,
    PRODUCT_IDS,
    probe_codes_for_product,
)

PARAMETERS = (
    Path(__file__).parent.parent / "custom_components" / "aqua_temp" / "parameters"
)

PRODUCTS_WITH_FILES = sorted(
    {
        match.group(1)
        for path in PARAMETERS.glob("*.json")
        if (match := re.match(r"(?:mapping|entity_description)\.(.+)\.json", path.name))
    }
)

ALLOWED_PLATFORMS = {
    None,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.SELECT,
}


def _load(name: str) -> Any:
    return json.loads((PARAMETERS / name).read_text(encoding="utf-8"))


def _descriptions(product_id: str) -> list[dict[str, Any]]:
    return _load(f"entity_description.{product_id}.json")


def test_every_product_has_both_files() -> None:
    """Each product needs an entity description file and a mapping file."""
    for product_id in PRODUCTS_WITH_FILES:
        assert (PARAMETERS / f"entity_description.{product_id}.json").is_file()
        assert (PARAMETERS / f"mapping.{product_id}.json").is_file()


def test_products_with_files_are_requested_from_the_cloud() -> None:
    """The cloud only lists devices whose product ID is requested."""
    for product_id in PRODUCTS_WITH_FILES:
        assert product_id == "default" or product_id in PRODUCT_IDS


@pytest.mark.parametrize("api_type", API_TYPES)
def test_api_files_define_every_parameter(api_type: str) -> None:
    """Every API parameter used by the code is defined for each API type."""
    config = _load(f"api.{api_type}.json")

    for param in APIParam:
        assert str(param) in config, f"{param} missing in api.{api_type}.json"

    assert config["url"].startswith("https://")


@pytest.mark.parametrize("product_id", PRODUCTS_WITH_FILES)
def test_entity_descriptions_are_well_formed(product_id: str) -> None:
    """Keys are unique and every entry has a supported platform."""
    descriptions = _descriptions(product_id)
    keys = [item["key"] for item in descriptions]

    assert len(keys) == len(set(keys)), "duplicate protocol codes"

    for item in descriptions:
        assert item["key"]
        assert item["name"]
        assert item.get("platform") in ALLOWED_PLATFORMS, item


@pytest.mark.parametrize("product_id", PRODUCTS_WITH_FILES)
def test_number_descriptions_have_valid_ranges(product_id: str) -> None:
    """Writable parameters need a non-empty range and a positive step."""
    for item in _descriptions(product_id):
        if item.get("platform") != Platform.NUMBER:
            continue

        minimum = item["native_min_value"]
        maximum = item["native_max_value"]
        step = item["native_step"]

        assert isinstance(minimum, int | float), item
        assert isinstance(maximum, int | float), item
        assert minimum < maximum, item
        assert step > 0, item
        assert ((maximum - minimum) / step) == pytest.approx(
            round((maximum - minimum) / step)
        ), f"range of {item['key']} is not a multiple of its step"


@pytest.mark.parametrize("product_id", PRODUCTS_WITH_FILES)
def test_device_classes_are_valid(product_id: str) -> None:
    """Device classes must exist for their platform; sensors compare them as enums."""
    device_classes = {
        Platform.SENSOR: SensorDeviceClass,
        Platform.BINARY_SENSOR: BinarySensorDeviceClass,
        Platform.NUMBER: NumberDeviceClass,
    }

    for item in _descriptions(product_id):
        if (device_class := item.get("device_class")) is not None:
            device_classes[item["platform"]](device_class)


@pytest.mark.parametrize("product_id", PRODUCTS_WITH_FILES)
def test_temperature_parameters_are_in_celsius(product_id: str) -> None:
    """Ranges of temperature parameters are written in °C and converted later."""
    for item in _descriptions(product_id):
        if item.get("device_class") in ("temperature", "temperature_delta"):
            assert item["unit_of_measurement"] == "°C", item


HITEMP = "1245226668902080512"

# Ranges and steps exactly as the HiTemp app offers them. Only these may be written.
HITEMP_NUMBERS = {
    "R01": (38, 60, 0.5),
    "R03": (1, 20, 0.5),
    "R05": (30, 90, 0.5),
    "R06": (0, 450, 5),
    "E02": (-20, 20, 0.5),
    "E03": (0, 500, 1),
    "E04": (0, 500, 1),
    "D01": (-30, 0, 0.5),
    "D02": (0, 30, 0.5),
    "D03": (30, 90, 1),
    "D04": (1, 20, 1),
    "D05": (1, 8, 1),
    "D07": (-10, 20, 0.5),
    "G01": (30, 70, 0.5),
    "G02": (0, 90, 1),
    "G03": (0, 23, 1),
    "G04": (1, 99, 1),
    "R08": (-20, 10, 0.5),
    "R09": (0, 30, 0.5),
    "R10": (10, 40, 0.5),
    "H32": (1, 255, 1),
}
HITEMP_SELECTS = {
    "R04": {"0": "NO", "1": "YES"},
    "M17": {"0": "Off", "1": "Low", "2": "High"},
    "E01": {"0": "Manual", "1": "Automatic"},
    "H99": {"0": "NO", "1": "YES"},
    "D06": {"0": "Standard", "1": "Economic", "2": "Intelligent"},
    "R07": {"0": "NO", "1": "YES"},
    "H01": {"0": "NO", "1": "YES"},
    "mode_real": {"0": "Intelligent", "2": "Eco", "3": "Hybrid", "4": "Fast heating"},
}
# Writable codes shown without enabling them first
HITEMP_DAILY = {"R01", "R03", "R04", "R05", "R06", "M17", "mode_real"}

# Every code the HiTemp app shows, by password level
HITEMP_APP_CODES = {
    "002 (user)": {
        *("E01", "E02", "E03", "E04", "H98", "H99"),
        *("R01", "R03", "R04", "R05", "R06"),
        *("T01", "T02", "T03", "T04", "T05", "T10", "O07"),
    },
    "066 (installer)": {
        *("/01", "/02", "E05", "H01", "H03", "H07", "H30", "H31", "H32"),
        *(f"D0{index}" for index in range(1, 8)),
        *(f"G0{index}" for index in range(1, 5)),
        *(f"N{index:02}" for index in range(1, 12)),
        *("R07", "R08", "R09", "R10", "R12", "R14", "R15"),
        *("R17", "R18", "R19", "R20"),
        *("S01", "S03", "S04", "S05", "S06"),
        *("O01", "O02", "O03", "O04", "O05", "O06", "O08", "O09"),
    },
    "App settings": {"M17", "mode_real"},
}
CONFIDENCE_LEVELS = {"documented", "observed", "uncertain"}
SOURCE_IDS = {
    "workbook",
    "workbook-hw211",
    "darksplat",
    "victor",
    "aquatemp-130",
    "aquatemp-108",
    "trianco-manual",
    "evoheat-manual",
    "ha-230400",
    "schematic",
    "app",
    "s300",
}


def _assert_register_name(key: str, item: dict[str, Any]) -> None:
    """A finished entity uses the code-first name and a known source."""
    name = item["name"]
    code = item.get("named_code", key)
    register = item.get("register")

    if register and f"({register})" in name:
        if item.get("named_code"):
            assert name.startswith(f"{code} "), key
        else:
            assert name.endswith(f"({register})"), key
    elif register and "." in str(register):
        address, bit = str(register).split(".", 1)
        assert name.startswith(f"Reg {address} bit {int(bit)}"), key
    elif register:
        assert name.startswith(f"Reg {register} ") or name.startswith(f"{code} "), key
    else:
        assert name.startswith(f"{code} "), key

    if "source" in item:
        assert set(item["source"]) <= SOURCE_IDS, key
        assert item["source"], key


def _hitemp_items() -> dict[str, dict[str, Any]]:
    return {item["key"]: item for item in _descriptions(HITEMP)}


def test_hitemp_writable_parameters_match_the_app() -> None:
    """Only the well understood parameters are writable, with the app's ranges."""
    items = _hitemp_items()
    numbers = {key for key, item in items.items() if item["platform"] == "number"}
    selects = {key for key, item in items.items() if item["platform"] == "select"}

    assert numbers == set(HITEMP_NUMBERS)
    assert selects == set(HITEMP_SELECTS)

    for key, (minimum, maximum, step) in HITEMP_NUMBERS.items():
        item = items[key]
        assert (
            item["native_min_value"],
            item["native_max_value"],
            item["native_step"],
        ) == (minimum, maximum, step), key

    for key, options in HITEMP_SELECTS.items():
        assert items[key]["options"] == options, key

    for key in numbers | selects:
        item = items[key]
        if key in HITEMP_DAILY:
            assert item.get("enabled_by_default", True) is True, key
            assert item["entity_category"] is None, key
        else:
            assert item["enabled_by_default"] is False, key
            assert item["entity_category"] == "config", key


def test_main_temperatures_name_their_register() -> None:
    """The tank and air temperatures cite the workbook address."""
    items = _hitemp_items()
    expected = {
        "T01": "2019",
        "T02": "2020",
        "T03": "2021",
        "T04": "2022",
        "T05": "2023",
        "T06": "2024",
        "T10": "2025",
    }

    for key, register in expected.items():
        assert items[key]["register"] == register
        assert items[key]["name"].endswith(f"({register})")
        assert "workbook" in items[key]["source"]

    assert items["T06"]["confidence"] == "uncertain"
    assert items["T20"]["platform"] == "sensor"
    assert items["T20"]["register"] == "2026"
    assert items["T21"]["register"] == "2027"
    for key in ("T11", "T12"):
        assert items[key]["platform"] is None, key
        assert items[key]["requested"] is False, key
    assert "register" not in items["T07"]


# Codes the workbook (or Darksplat, for the legacy O numbers) gives each bit
RAW_BIT_CODES = {
    "2050": {
        **{bit: f"S0{bit + 1}" for bit in range(6)},
        **{bit: f"O0{bit - 7}" for bit in range(8, 14)},
        14: "O10",
        15: "O11",
    },
    "2051": {0: "O12", 1: "O13", 2: "O14", 3: "O15"},
    "2085": {
        **{0: "P04", 1: "P01", 2: "P02", 3: "P05", 4: "P07", 5: "P034"},
        **{8: "E01", 9: "E02", 13: "E09"},
    },
    "1133": dict.fromkeys(range(4), "L05"),
    "1129": {0: "L01"},
    "1151": {0: "M11"},
    "1142": {},
    "T08": {},
    "F03": {},
    "L28": {},
}
FULL_WORDS = ("2050", "2051", "2085", "1142", "T08", "F03", "L28")


def test_raw_bits_cover_the_words_with_the_workbook_labels() -> None:
    """Every bit of the full words has a raw entity; labels follow the workbook."""
    items = _hitemp_items()
    raw = {
        key: item for key, item in items.items() if re.fullmatch(r".+_bit_\d\d", key)
    }
    expected = {
        *(f"{word}_bit_{bit:02}" for word in FULL_WORDS for bit in range(16)),
        *(f"1133_bit_{bit:02}" for bit in range(4)),
        "1129_bit_00",
        "1151_bit_00",
    }

    assert set(raw) == expected
    assert len(raw) == 118

    for key, item in raw.items():
        word, bit = item["bit_of"]
        assert key == f"{word}_bit_{bit:02}"
        prefix = f"Reg {word} bit {bit}" if word.isdigit() else f"{word} bit {bit}"
        code = RAW_BIT_CODES[word].get(bit)
        if code is None:
            assert item["name"] == prefix, key
            assert item["confidence"] == "uncertain", key
        else:
            assert item["name"].startswith(f"{prefix} ({code} "), key
        assert item.get("device_class") is None, key
        assert item["entity_category"] == "diagnostic", key


def test_named_bits_use_the_planned_device_classes() -> None:
    """Switches open, motors and defrost run, the Wi-Fi bit connects."""
    items = _hitemp_items()
    expected = {
        **dict.fromkeys(("S01", "S03", "S04", "S05"), "opening"),
        **dict.fromkeys(("O01", "O02", "O04", "O05", "O14"), "running"),
        **dict.fromkeys(
            ("compressor_running", "electric_heater_on", "defrost"), "running"
        ),
        "O13": "connectivity",
        **dict.fromkeys(("S02", "S06", "O03", "O06", "O10", "O11", "O12", "O15")),
    }

    for key, device_class in expected.items():
        assert items[key]["platform"] == Platform.BINARY_SENSOR, key
        assert items[key].get("device_class") == device_class, key


def test_every_hitemp_sensor_is_enabled() -> None:
    """Readings are recorded from the start, unknown ones included."""
    for key, item in _hitemp_items().items():
        if item["platform"] in (Platform.SENSOR, Platform.BINARY_SENSOR):
            assert item.get("enabled_by_default", True) is True, key


def test_codes_from_other_boards_have_no_entity() -> None:
    """Addresses and packed codes of other maps are not modelled."""
    keys = set(_hitemp_items())
    excluded = {"2055", "1149", "2030", *BITWORD_CODES, *FAULT_WORD_CODES}

    assert not keys & excluded


def test_probe_sensors_read_the_probe_request() -> None:
    """Probe sensors are probed, not read in the main request, and none is missed."""
    items = _hitemp_items()
    probe_keys = {key for key, item in items.items() if item.get("probe")}
    probe_codes = set(probe_codes_for_product(HITEMP))
    letters = {
        *(f"O0{index}" for index in range(1, 7)),
        *(f"O1{index}" for index in range(6)),
        *(f"S0{index}" for index in range(1, 7)),
    }
    assert probe_codes - probe_keys == {"2026", "2027"}
    assert not probe_codes & {*letters, *FAULT_WORD_CODES, *BITWORD_CODES}
    assert not probe_codes & {"MainBoard Version", "code_version"}
    for key in probe_keys:
        item = items[key]
        assert item["platform"] == Platform.SENSOR, key
        assert item["entity_category"] == "diagnostic", key
        assert "state_class" not in item, key
    for key in letters:
        assert items[key].get("bit_of"), key


@pytest.mark.parametrize("product_id", PRODUCTS_WITH_FILES)
def test_entity_names_are_unique(product_id: str) -> None:
    """Two entities with one name would get a _2 entity id on a new install."""
    seen: dict[tuple[str, str], str] = {}

    for item in _descriptions(product_id):
        if item.get("platform") is None:
            continue
        name = (item["platform"], slugify(item["name"]))
        assert name not in seen, f"{item['key']} and {seen.get(name)}"
        seen[name] = item["key"]


def test_registers_match_the_workbook_extract() -> None:
    """A numeric register is a real dtu_wifi address, and bits name that word."""
    workbook = (
        Path(__file__).parents[1] / "docs" / "HW211_REGISTER_MAP_FULL.md"
    ).read_text(encoding="utf-8")

    for key, item in _hitemp_items().items():
        register = item.get("register")
        if not register:
            continue
        address = str(register).split("-", 1)[0].split(".", 1)[0]
        if not address.isdigit():
            continue
        # 1142 is an observed flag word with no dtu_wifi row. 1159 was
        # requested by the original integration and is not in the sheet.
        if f"| {address} |" not in workbook:
            assert address in {"1142", "1159"}, key
        bit_of = item.get("bit_of")
        if bit_of is not None:
            assert str(bit_of[0]) == address, key
            assert int(str(register).split(".")[1]) == bit_of[1], key


def test_open_switch_guide_matches_the_sensors() -> None:
    """The guide no longer claims the open switches stay unavailable or that 1 is closed."""
    guide = (Path(__file__).parents[1] / "docs" / "HITEMP_PARAMETERS.md").read_text(
        encoding="utf-8"
    )
    for heading in (
        "S01 Remote switch open (2050.0)",
        "S03 Low pressure switch open (2050.2)",
        "S04 High pressure switch open (2050.3)",
        "S05 Heater boost switch open (2050.4)",
    ):
        paragraph = guide.split(f"- **{heading}**:", 1)[1].split("\n", 1)[0]
        assert "1 = Closed" not in paragraph, heading
        assert "stays unavailable" not in paragraph.lower(), heading
        assert "1 = OP" in paragraph, heading


def test_every_exposed_entity_cites_its_source() -> None:
    """Finished entities explain themselves and name a known source."""
    guide = (Path(__file__).parents[1] / "docs" / "HITEMP_PARAMETERS.md").read_text(
        encoding="utf-8"
    )

    for key, item in _hitemp_items().items():
        if item.get("platform") is None:
            continue
        assert item["description"], key
        assert item["guidance"], key
        assert item["confidence"] in CONFIDENCE_LEVELS, key
        assert set(item["source"]) <= SOURCE_IDS, key
        assert item["name"] in guide, key


def test_hitemp_model_selection_is_read_only() -> None:
    """H98 selects the unit model and must never be written from Home Assistant."""
    h98 = _hitemp_items()["H98"]

    assert h98["platform"] == Platform.SENSOR
    assert h98["name"] == "H98 Model selection (1074)"
    assert h98["options"] == {"2": "0X08", "3": "0X18"}


def test_hitemp_every_app_code_is_described() -> None:
    """Every code from the app is present with its level and an explanation."""
    items = _hitemp_items()

    for level, codes in HITEMP_APP_CODES.items():
        for code in codes:
            item = items[code]
            assert item["level"] == level, code
            assert item["app_name"], code
            if level != "App settings":
                assert item["app_value"], code


def test_hitemp_writes_use_the_cloud_data_type() -> None:
    """Writable codes carry the cloud's data type; whole-number types use whole steps."""
    for key, item in _hitemp_items().items():
        if item["platform"] not in ("number", "select"):
            continue

        assert item["cloud_type"], key

        if item["cloud_type"] in INTEGER_CLOUD_TYPES:
            assert float(item["native_step"]).is_integer(), key
            assert float(item["native_min_value"]).is_integer(), key


def test_hitemp_entities_are_explained() -> None:
    """Exposed entities have a code-first name, a description and a confidence."""
    for key, item in _hitemp_items().items():
        if item["platform"] is None:
            assert item["description"], key
            continue

        assert item["confidence"] in CONFIDENCE_LEVELS, key
        assert item["description"], key

        if item.get("register") or item.get("named_code"):
            _assert_register_name(key, item)
        elif "difference_of" in item:
            first, second = item["difference_of"]
            assert item["name"].endswith(f"({first} - {second})"), key
        elif "bit_of" in item:
            code, bit = item["bit_of"]
            assert item["name"].endswith(f"({code} bit {bit})"), key
        elif "time_of" in item:
            assert item["name"].endswith("({}:{})".format(*item["time_of"])), key
        elif "date_of" in item:
            first, *_, last = item["date_of"]
            assert item["name"].endswith(f"({first}-{last})"), key
        elif key != "Power":
            assert item["name"].startswith(f"{key} "), key


def test_hitemp_uncertain_parameters_are_opt_in() -> None:
    """Writable codes whose effect is not documented are hidden until enabled."""
    uncertain_writable = {
        key
        for key, item in _hitemp_items().items()
        if item["platform"] in ("number", "select")
        and item["confidence"] == "uncertain"
    }

    assert uncertain_writable == {"D07", "H99"}

    for key in uncertain_writable:
        assert _hitemp_items()[key]["enabled_by_default"] is False, key


def test_hitemp_options_use_raw_cloud_values() -> None:
    """Value labels are keyed by the whole-number raw value the cloud reports."""
    for key, item in _hitemp_items().items():
        for raw in item.get("options", {}):
            assert raw == str(int(raw)), key

        if "app_options" in item:
            assert item["options"] == {}, key


def test_hitemp_live_values_are_recorded_for_graphs() -> None:
    """Live readings keep long-term statistics; settings do not."""
    items = _hitemp_items()
    live = {"T01", "T02", "T03", "T04", "T05", "T06", "T07", "T09", "T10", "O07", "O29"}

    for key in live | {"superheat", "water_delta_t"}:
        assert items[key]["state_class"] == "measurement", key

    for key in ("O08", "O09"):
        assert items[key]["state_class"] == "total_increasing", key
        assert items[key]["device_class"] == "duration", key

    assert items["O07"]["unit_of_measurement"] == "steps"

    for key, item in items.items():
        if key not in live and item.get("state_class") == "measurement":
            assert "difference_of" in item, key


def test_hitemp_calculated_sensors_use_requested_codes() -> None:
    """Calculated sensors subtract codes that are requested from the cloud."""
    items = _hitemp_items()

    assert items["superheat"]["difference_of"] == ["T05", "T04"]
    assert items["water_delta_t"]["difference_of"] == ["T03", "T02"]

    for key in ("superheat", "water_delta_t"):
        for code in items[key]["difference_of"]:
            assert items[code]["platform"] == "sensor"


def test_hitemp_differences_use_temperature_delta() -> None:
    """Hysteresis and superheat are temperature differences, not temperatures."""
    classes = {item["key"]: item.get("device_class") for item in _descriptions(HITEMP)}

    for key in ("R03", "R18", "N03", "N08", "E02", "superheat", "water_delta_t"):
        assert classes[key] == "temperature_delta", key


@pytest.mark.parametrize("product_id", PRODUCTS_WITH_FILES)
def test_mapping_codes_are_fetched(product_id: str) -> None:
    """Every protocol code used by the climate mapping must be requested."""
    mapping = _load(f"mapping.{product_id}.json")
    fetched = {item["key"] for item in _descriptions(product_id)}

    referenced = [
        mapping[key]
        for key in ("mode", "power", "temperature", "fan", "current_temperature")
    ]
    for mode in mapping["hvac_modes"].values():
        referenced.extend(
            mode[key]
            for key in ("target", "minimum", "maximum")
            if mode.get(key) is not None
        )
    if (selector := mapping.get("current_temperature_selector")) is not None:
        referenced.extend([selector["code"], *selector["values"].values()])

    for code in referenced:
        assert code in fetched, f"{code} is used by the mapping but never fetched"


@pytest.mark.parametrize("product_id", PRODUCTS_WITH_FILES)
def test_mapping_modes_are_consistent(product_id: str) -> None:
    """Mode values must be unique so the reverse mapping is unambiguous."""
    mapping = _load(f"mapping.{product_id}.json")
    hvac_modes = mapping["hvac_modes"]

    assert HVACMode.OFF in hvac_modes
    for mode in hvac_modes:
        HVACMode(mode)

    set_values = [mode["set"] for mode in hvac_modes.values()]
    assert len(set_values) == len(set(set_values))
    assert hvac_modes[HVACMode.OFF]["set"] is None
    for name, mode in hvac_modes.items():
        if name != HVACMode.OFF:
            assert mode["set"] is not None
            assert mode["target"] is not None

    other_values = [
        value for mode in hvac_modes.values() for value in mode.get("other_values", [])
    ]
    assert len(other_values) == len(set(other_values))
    assert not set(other_values) & set(set_values)

    fan_values = list(mapping["fan_modes"].values())
    assert fan_values
    assert len(fan_values) == len(set(fan_values))
