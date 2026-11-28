from copy import copy
from enum import StrEnum
import json
import logging
import os
from pathlib import Path
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.number import NumberDeviceClass
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_TEMPERATURE_UNIT,
    CONF_USERNAME,
    EntityCategory,
    Platform,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import translation
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.json import JSONEncoder
from homeassistant.helpers.storage import Store

from ..common.api_types import APIParam
from ..common.consts import (
    CONFIG_FAN_MODES,
    CONFIG_HVAC_MODES,
    CONFIG_HVAC_OTHER_VALUES,
    CONFIG_HVAC_SET,
    CONFIGURATION_FILE,
    DEFAULT_ENTRY_ID,
    DEFAULT_NAME,
    DOMAIN,
    INTEGER_CLOUD_TYPES,
    PRODUCT_ID_DEFAULT,
    PRODUCT_IDS,
    STORAGE_VERSION,
    ProductParameter,
)
from ..common.entity_descriptions import (
    DEFAULT_ENTITY_DESCRIPTIONS,
    AquaTempBinarySensorEntityDescription,
    AquaTempEntityDescription,
    AquaTempNumberEntityDescription,
    AquaTempSelectEntityDescription,
    AquaTempSensorEntityDescription,
)
from ..common.storage import get_storage_lock
from ..common.utils import labelled_options
from ..models.config_data import ConfigData

_LOGGER = logging.getLogger(__name__)

CREDENTIAL_KEYS = (CONF_PASSWORD, CONF_USERNAME)

# Parameter file fields shown as state attributes, in display order.
# register and source are explanations of the code, not live readings, so they
# stay out of the recorder with the rest of this map.
PARAMETER_INFO_ATTRIBUTES = {
    "app_name": "app_name",
    "level": "level",
    "app_range": "range",
    "app_value": "app_value",
    "app_options": "app_options",
    "confidence": "confidence",
    "description": "description",
    "guidance": "guidance",
    "register": "register",
    "source": "source",
}


def _load_json_file(file_path: str) -> Any | None:
    """Load a JSON file, or return None if it does not exist (blocking)."""
    path = Path(file_path)

    if not path.exists():
        return None

    return json.loads(path.read_text(encoding="utf-8"))


def _device_class[T: StrEnum](device_classes: type[T], data_item: dict) -> T | None:
    """Return the device class as the platform's enum, which sensors require."""
    device_class = data_item.get("device_class")

    return None if device_class is None else device_classes(device_class)


def _state_class(data_item: dict) -> SensorStateClass | None:
    state_class = data_item.get("state_class")

    return None if state_class is None else SensorStateClass(state_class)


def _parameter_info(data_item: dict) -> dict[str, Any] | None:
    """Return the explanation of a parameter, or None if the file has none."""
    info = {
        attribute: data_item[field]
        for field, attribute in PARAMETER_INFO_ATTRIBUTES.items()
        if data_item.get(field) is not None
    }

    if not info:
        return None

    if (difference_of := data_item.get("difference_of")) is not None:
        return {"calculated_from": " - ".join(difference_of), **info}

    if (bit_of := data_item.get("bit_of")) is not None:
        code, bit = bit_of
        return {"calculated_from": f"{code} bit {bit}", **info}

    for field, separator in (("time_of", ":"), ("date_of", "-")):
        if (codes := data_item.get(field)) is not None:
            return {"calculated_from": separator.join(codes), **info}

    return {"code": data_item["key"], **info}


def _common_fields(
    data_item: dict, translation_key: str, default_category: str | None
) -> dict[str, Any]:
    """Return the description fields every parameter file entity shares."""
    entity_category = data_item.get("entity_category", default_category)

    return {
        "key": data_item["key"],
        "name": data_item.get("name"),
        "entity_category": (
            None if entity_category is None else EntityCategory(entity_category)
        ),
        "entity_registry_enabled_default": data_item.get("enabled_by_default", True),
        "translation_key": translation_key,
        "requires_value": True,
        "value_labels": data_item.get("options"),
        "parameter_info": _parameter_info(data_item),
    }


def load_disabled_by_default_number_keys() -> set[str]:
    """Return the keys of number entities that are disabled by default (blocking)."""
    parameters = Path(__file__).parents[1] / "parameters"
    keys = set()

    for path in parameters.glob(f"{ProductParameter.ENTITY_DESCRIPTION}.*.json"):
        for data_item in json.loads(path.read_text(encoding="utf-8")):
            if data_item.get("platform") == Platform.NUMBER and not data_item.get(
                "enabled_by_default", True
            ):
                keys.add(data_item["key"])

    return keys


class AquaTempConfigManager:
    _api_config: dict | None
    _translations: dict | None
    _entry: ConfigEntry | None
    _entry_id: str
    _entry_title: str
    _config_data: ConfigData

    def __init__(self, hass: HomeAssistant | None, entry: ConfigEntry | None):
        self._hass = hass

        self._data = None
        self.platforms = []

        self._entity_descriptions = {}
        self._protocol_codes = {}
        self._protocol_codes_configuration = {}

        self._hvac_modes = {}
        self._hvac_modes_reverse = {}

        self._fan_modes = {}
        self._fan_modes_reverse = {}

        self._devices = {}
        self._api_config = None
        self._translations = None

        self._entry = entry
        self._entry_id = DEFAULT_ENTRY_ID if entry is None else entry.entry_id
        self._entry_title = DEFAULT_NAME if entry is None else entry.title

        self._config_data = ConfigData()

        self._is_initialized = False

        if hass is not None:
            self._store = Store(
                hass, STORAGE_VERSION, CONFIGURATION_FILE, encoder=JSONEncoder
            )

    @property
    def is_initialized(self) -> bool:
        is_initialized = self._is_initialized

        return is_initialized

    @property
    def entry_id(self) -> str:
        entry_id = self._entry_id

        return entry_id

    @property
    def entry_title(self) -> str:
        entry_title = self._entry_title

        return entry_title

    @property
    def entry(self) -> ConfigEntry:
        entry = self._entry

        return entry

    @property
    def config_data(self) -> ConfigData:
        config_data = self._config_data

        return config_data

    async def initialize(self, entry_config: dict):
        await self._load()

        self._config_data.update(entry_config)

        await self._load_api_config()

        self._translations = await translation.async_get_translations(
            self._hass, self._hass.config.language, "entity", {DOMAIN}
        )

        self._is_initialized = True

    async def remove(self, entry_id: str):
        if self._store is None:
            return

        async with get_storage_lock(self._hass):
            store_data = await self._store.async_load()

            entries = [DEFAULT_ENTRY_ID, entry_id]

            if store_data is not None:
                should_save = False
                data = {key: store_data[key] for key in store_data}

                for rm_entry_id in entries:
                    if rm_entry_id in store_data:
                        data.pop(rm_entry_id)

                        should_save = True

                if should_save:
                    await self._store.async_save(data)

    def get_entity_name(
        self, entity_description: AquaTempEntityDescription, device_info: DeviceInfo
    ) -> str:
        entity_key = entity_description.key
        platform = entity_description.platform

        device_name = device_info.get("name")

        translation_key = f"component.{DOMAIN}.entity.{platform}.{entity_key}.name"

        translated_name = self._translations.get(
            translation_key, entity_description.name
        )

        _LOGGER.debug(
            f"Translations requested, Key: {translation_key}, "
            f"Entity: {entity_description.name}, Value: {translated_name}"
        )

        entity_name = (
            device_name
            if translated_name is None or translated_name == ""
            else f"{device_name} {translated_name}"
        )

        return entity_name

    async def update_temperature_unit(self, device_code: str, value: str):
        _LOGGER.debug(f"Set temperature unit for device '{device_code}' to {value}")

        self._data[CONF_TEMPERATURE_UNIT][device_code] = value

        await self._save()

    def set_device(self, device_code: str, product_id: str):
        config = self._protocol_codes_configuration.get(product_id)
        entity_descriptions = self._entity_descriptions.get(product_id)

        mapping_key = "default" if config is None else product_id
        entity_descriptions_key = (
            "default" if entity_descriptions is None else product_id
        )

        self._devices[device_code] = {
            ProductParameter.MAPPING: mapping_key,
            ProductParameter.ENTITY_DESCRIPTION: entity_descriptions_key,
        }

        _LOGGER.info(
            f"Device {device_code} mapped to "
            f"Product ID {product_id}, "
            f"Mapping Key: {mapping_key}, "
            f"Entity Description Key: {entity_descriptions_key}"
        )

    def get_temperature_unit(self, device_code: str):
        temperature_units = self._data.get(CONF_TEMPERATURE_UNIT, {})
        temperature_unit = temperature_units.get(device_code, UnitOfTemperature.CELSIUS)

        return temperature_unit

    def get_supported_protocol_codes(self, device_code) -> list[str]:
        product_id = self._get_product_id(
            device_code, ProductParameter.ENTITY_DESCRIPTION
        )
        result = self._protocol_codes.get(
            product_id, self._protocol_codes.get(PRODUCT_ID_DEFAULT, [])
        )

        return result

    def get_pc_key(self, device_code: str, key: str):
        config = self._get_pc_mapping(device_code)
        protocol_code_key = config.get(key)

        return protocol_code_key

    def get_hvac_mode_pc_key(self, device_code: str, hvac_mode: str, key: str):
        config = self._get_pc_mapping(device_code)

        hvac_modes = config.get(CONFIG_HVAC_MODES) or {}
        hvac_mode_config = hvac_modes.get(hvac_mode) or {}
        protocol_code_key = hvac_mode_config.get(key)

        return protocol_code_key

    def get_hvac_modes(self, device_code: str) -> list[str]:
        product_id = self._get_mapping_product_id(device_code)

        result = self._hvac_modes.get(product_id)

        return result

    def get_fan_modes(self, device_code: str) -> list[str]:
        product_id = self._get_mapping_product_id(device_code)

        result = self._fan_modes.get(product_id)

        return result

    def get_fan_reverse_mapping(self, device_code, fan_mode) -> str:
        product_id = self._get_mapping_product_id(device_code)

        fan_modes = self._fan_modes_reverse.get(product_id, {})
        result = fan_modes.get(fan_mode)

        return result

    def get_hvac_reverse_mapping(self, device_code, hvac_mode) -> str:
        product_id = self._get_mapping_product_id(device_code)

        hvac_modes = self._hvac_modes_reverse.get(product_id, {})
        result = hvac_modes.get(hvac_mode)

        return result

    def get_number_description(
        self, device_code: str, key: str | None
    ) -> AquaTempNumberEntityDescription | None:
        """Return the writable parameter description of a protocol code."""
        for entity_description in self.get_entity_descriptions(device_code) or []:
            if (
                entity_description.key == key
                and entity_description.platform == Platform.NUMBER
            ):
                return entity_description

        return None

    def get_live_codes(self, device_code: str) -> set[str]:
        """Return the codes of live readings, which change on every poll."""
        return {
            description.key
            for description in self.get_entity_descriptions(device_code) or []
            if description.is_protocol_code
            and getattr(description, "state_class", None) is not None
        }

    def get_api_param(self, param: APIParam):
        result = self._api_config.get(str(param))

        return result

    def get_debug_data(self) -> dict:
        data = self._config_data.to_dict()

        for key in self._data:
            data[key] = self._data[key]

        return data

    async def _load(self):
        self._data = None

        await self._load_config_from_file()

        if self._data is None:
            self._data = {}

        default_configuration = self._get_defaults()

        for key in default_configuration:
            value = default_configuration[key]

            if key not in self._data:
                self._data[key] = value

        await self._save()

        await self._load_entity_descriptions("default")
        await self._load_pc_mapping("default")

        for product_id in PRODUCT_IDS:
            await self._load_entity_descriptions(product_id)
            await self._load_pc_mapping(product_id)

        log_messages = [
            f"Entity Descriptions: {len(self._entity_descriptions)}",
            f"protocol codes: {len(self._protocol_codes)}",
            f"protocol codes configuration: {len(self._protocol_codes_configuration)}",
            f"platforms: {len(self.platforms)}",
            f"HVAC modes: {self._hvac_modes}",
            f"HVAC modes - reversed: {self._hvac_modes_reverse}",
            f"Fan modes: {self._fan_modes}",
            f"Fan modes - reversed: {self._fan_modes_reverse}",
        ]

        log_message = f"Initialized, {', '.join(log_messages)}"

        _LOGGER.debug(log_message)

    async def _load_config_from_file(self):
        if self._store is not None:
            store_data = await self._store.async_load()

            if store_data is not None and self._entry_id in store_data:
                self._data = self._redact_credentials(store_data[self._entry_id])

    @staticmethod
    def _get_defaults() -> dict:
        data = {CONF_TEMPERATURE_UNIT: {}}

        return data

    async def _save(self):
        if self._store is None:
            return

        async with get_storage_lock(self._hass):
            should_save = False
            store_data = dict(await self._store.async_load() or {})

            entry_data = dict(store_data.get(self._entry_id, {}))

            _LOGGER.debug(
                f"Storing config data: {json.dumps(self._data)}, "
                f"Existing: {json.dumps(self._redact_credentials(entry_data))}"
            )

            # Older versions stored the credentials here as well
            for key in CREDENTIAL_KEYS:
                if key in entry_data:
                    entry_data.pop(key)
                    should_save = True

            for key in self._data:
                if entry_data.get(key) != self._data[key]:
                    should_save = True

                    entry_data[key] = self._data[key]

            if DEFAULT_ENTRY_ID in store_data:
                store_data.pop(DEFAULT_ENTRY_ID)
                should_save = True

            if should_save:
                store_data[self._entry_id] = entry_data

                await self._store.async_save(store_data)

    @staticmethod
    def _redact_credentials(data: dict) -> dict:
        return {key: value for key, value in data.items() if key not in CREDENTIAL_KEYS}

    async def _load_entity_descriptions(self, product_id: str):
        entities = copy(DEFAULT_ENTITY_DESCRIPTIONS)
        file_path = self._get_product_file(
            ProductParameter.ENTITY_DESCRIPTION, product_id
        )

        json_data = await self._hass.async_add_executor_job(_load_json_file, file_path)

        if json_data is None:
            return

        for data_item in json_data:
            platform = data_item.get("platform")
            key = data_item.get("key")
            translation_key = f"{product_id}_{key}".replace("/", "").lower()

            if platform == Platform.SENSOR:
                difference_of = data_item.get("difference_of")
                time_of = data_item.get("time_of")
                date_of = data_item.get("date_of")

                sensor_entity = AquaTempSensorEntityDescription(
                    **_common_fields(
                        data_item, translation_key, EntityCategory.DIAGNOSTIC
                    ),
                    device_class=(
                        _device_class(SensorDeviceClass, data_item)
                        if data_item.get("options") is None
                        else SensorDeviceClass.ENUM
                    ),
                    native_unit_of_measurement=data_item.get("unit_of_measurement"),
                    state_class=_state_class(data_item),
                    suggested_display_precision=data_item.get("display_precision"),
                    difference_of=(
                        None if difference_of is None else tuple(difference_of)
                    ),
                    bitword=data_item.get("bitword", False),
                    time_of=None if time_of is None else tuple(time_of),
                    date_of=None if date_of is None else tuple(date_of),
                    # Probe codes come from the separate probe request, where a
                    # code the cloud rejects can't break the main read
                    is_protocol_code=difference_of is None
                    and time_of is None
                    and date_of is None
                    and not data_item.get("probe", False),
                )

                entities.append(sensor_entity)

            elif platform == Platform.BINARY_SENSOR:
                bit_of = data_item.get("bit_of")

                binary_sensor_entity = AquaTempBinarySensorEntityDescription(
                    **_common_fields(
                        data_item, translation_key, EntityCategory.DIAGNOSTIC
                    ),
                    device_class=_device_class(BinarySensorDeviceClass, data_item),
                    on_value=data_item.get("on_value"),
                    bit_of=None if bit_of is None else tuple(bit_of),
                    is_protocol_code=bit_of is None,
                )

                entities.append(binary_sensor_entity)

            elif platform == Platform.NUMBER:
                number_entity = AquaTempNumberEntityDescription(
                    **_common_fields(data_item, translation_key, None),
                    device_class=_device_class(NumberDeviceClass, data_item),
                    native_unit_of_measurement=data_item.get("unit_of_measurement"),
                    native_min_value=data_item.get("native_min_value"),
                    native_max_value=data_item.get("native_max_value"),
                    native_step=data_item.get("native_step"),
                    send_as_integer=data_item.get("cloud_type") in INTEGER_CLOUD_TYPES,
                )

                entities.append(number_entity)

            elif platform == Platform.SELECT:
                select_entity = AquaTempSelectEntityDescription(
                    **_common_fields(data_item, translation_key, None),
                    options=labelled_options(data_item["options"]),
                )

                entities.append(select_entity)

            else:
                # Codes the cloud leaves empty on a product are documented
                # with "requested": false and kept out of the poll
                entity = AquaTempEntityDescription(
                    key=key,
                    name=data_item.get("name"),
                    is_protocol_code=data_item.get("requested", True),
                )

                entities.append(entity)

        self._update_platforms(entities)
        self._update_protocol_codes(product_id, entities)

        self._entity_descriptions[product_id] = entities

    async def _load_pc_mapping(self, product_id: str):
        file_path = self._get_product_file(ProductParameter.MAPPING, product_id)

        json_data = await self._hass.async_add_executor_job(_load_json_file, file_path)

        if json_data is None:
            return

        hvac_mode_mapping = {}
        hvac_mode_reverse_mapping = {}

        fan_mode_mapping = {}
        fan_mode_reverse_mapping = {}

        self._protocol_codes_configuration[product_id] = json_data

        hvac_modes = json_data.get(CONFIG_HVAC_MODES)

        for hvac_mode_ha_key in hvac_modes:
            hvac_mode = hvac_modes[hvac_mode_ha_key]
            hvac_mode_api = hvac_mode.get(CONFIG_HVAC_SET)

            hvac_mode_mapping[hvac_mode_ha_key] = hvac_mode_api
            hvac_mode_reverse_mapping[hvac_mode_api] = hvac_mode_ha_key

            # Device modes shown as this mode but never written by it
            for other_value in hvac_mode.get(CONFIG_HVAC_OTHER_VALUES, []):
                hvac_mode_reverse_mapping[other_value] = hvac_mode_ha_key

        fan_modes = json_data.get(CONFIG_FAN_MODES)

        for fan_mode_ha in fan_modes:
            fan_mode = fan_modes[fan_mode_ha]

            fan_mode_mapping[fan_mode_ha] = fan_mode
            fan_mode_reverse_mapping[fan_mode] = fan_mode_ha

        self._hvac_modes[product_id] = hvac_mode_mapping
        self._hvac_modes_reverse[product_id] = hvac_mode_reverse_mapping

        self._fan_modes[product_id] = fan_mode_mapping
        self._fan_modes_reverse[product_id] = fan_mode_reverse_mapping

    async def _load_api_config(self):
        api_type = self._config_data.api_type
        config_file = f"../parameters/api.{api_type}.json"
        file_path = os.path.join(os.path.dirname(__file__), config_file)

        json_data = await self._hass.async_add_executor_job(_load_json_file, file_path)

        if json_data is None:
            raise FileNotFoundError(file_path)

        self._api_config = json_data

    def _update_platforms(self, entity_descriptions):
        for entity_description in entity_descriptions:
            if (
                entity_description.platform not in self.platforms
                and entity_description.platform is not None
            ):
                self.platforms.append(entity_description.platform)

    def _update_protocol_codes(self, product_id, entity_descriptions):
        protocol_codes = []

        for entity_description in entity_descriptions:
            key = entity_description.key

            if entity_description.is_protocol_code and key not in protocol_codes:
                protocol_codes.append(key)

        self._protocol_codes[product_id] = protocol_codes

    def _get_product_id(self, device_code: str, param: ProductParameter):
        device = self._devices.get(device_code, {})
        product_id = device.get(param)

        return product_id

    def _get_mapping_product_id(self, device_code: str) -> str:
        product_id = self._get_product_id(device_code, ProductParameter.MAPPING)

        if product_id not in self._protocol_codes_configuration:
            product_id = PRODUCT_ID_DEFAULT

        return product_id

    def _get_pc_mapping(self, device_code) -> dict:
        product_id = self._get_mapping_product_id(device_code)

        result = self._protocol_codes_configuration.get(product_id)

        return result

    def get_entity_descriptions(self, device_code):
        product_id = self._get_product_id(
            device_code, ProductParameter.ENTITY_DESCRIPTION
        )

        result = self._entity_descriptions.get(product_id)

        if result is None:
            result = self._entity_descriptions.get(PRODUCT_ID_DEFAULT)

        return result

    @staticmethod
    def _get_product_file(parameter: ProductParameter, product_id):
        config_file = f"{parameter}.{product_id}.json"
        current_path = Path(__file__)
        parent_directory = current_path.parents[1]
        file_path = os.path.join(parent_directory, "parameters", config_file)

        return file_path
