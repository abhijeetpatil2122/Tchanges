"""Compatibility registry for Telegram TL methods missing from pinned Kurigram.

Keep wire definitions here so adding a method does not require growing main.py.
The pinned Kurigram schema and advertised connection layer remain unchanged.
"""
import asyncio

ONRAMP_PROVIDERS_CRC = b"\\xdc\\x00\\x3e\\x3f"
ONRAMP_CRYPTO_CURRENCY = "gram"
GET_BACKUP_HOLDER_DCS_CRC = b"\\x94\\xd4\\x79\\xd1"
GET_MAP_INDEX_CRC = b"\\x10\\x46\\xa5\\xb6"
MAP_INDEX_ID = 0x5D6F1E18
MAP_INDEX_FALLBACK_VERSION = 20261130

_MAP_INDEX_TYPE = None
_MAP_INDEX_STATE = {
    "prod": {"version": MAP_INDEX_FALLBACK_VERSION},
    "test": {"version": MAP_INDEX_FALLBACK_VERSION},
}


def _request_type(name, payload):
    from pyrogram.raw.core import TLObject

    class CustomRequest(TLObject):
        QUALNAME = f"functions.compat.{name}"

        def __bytes__(self):
            return payload

        def write(self, *args, **kwargs):
            return bytes(self)

    return CustomRequest()


def build_backup_holder_dcs_request():
    return _request_type("GetBackupHolderDcs", GET_BACKUP_HOLDER_DCS_CRC)


def build_onramp_providers_request():
    from pyrogram.raw.core import Int, String

    return _request_type(
        "GetOnrampProviders",
        ONRAMP_PROVIDERS_CRC + Int(1) + String(ONRAMP_CRYPTO_CURRENCY),
    )


def register_map_index_type():
    """Register the Layer 240 MapIndex constructor without replacing existing types."""
    global _MAP_INDEX_TYPE
    if _MAP_INDEX_TYPE is not None:
        return _MAP_INDEX_TYPE

    from pyrogram.raw.all import objects
    from pyrogram.raw.core import TLObject

    existing = objects.get(MAP_INDEX_ID)
    if existing is not None:
        _MAP_INDEX_TYPE = existing
        return existing

    class MapIndex(TLObject):
        QUALNAME = "types.MapIndex"
        ID = MAP_INDEX_ID
        __slots__ = ["index", "style", "glyphs"]

        def __init__(self, index, style, glyphs):
            self.index = index
            self.style = style
            self.glyphs = glyphs

        @staticmethod
        def read(b, *args):
            return MapIndex(
                index=TLObject.read(b),
                style=TLObject.read(b),
                glyphs=TLObject.read(b),
            )

    objects[MAP_INDEX_ID] = MapIndex
    _MAP_INDEX_TYPE = MapIndex
    return MapIndex


def build_map_index_request(version=MAP_INDEX_FALLBACK_VERSION):
    from pyrogram.raw.core import Int

    register_map_index_type()
    return _request_type("GetMapIndex", GET_MAP_INDEX_CRC + Int(int(version)))


def extract_map_version(app_config):
    config = getattr(app_config, "config", None)
    for entry in getattr(config, "value", None) or []:
        if getattr(entry, "key", None) == "map_version":
            value = getattr(entry, "value", None)
            raw_value = getattr(value, "value", value)
            try:
                return int(raw_value)
            except (TypeError, ValueError):
                return None
    return None


async def _send_once(client, request):
    """Send once so Telegram's NEED_DOC_INVALID reaches the unavailable handler."""
    from pyrogram.raw.functions import InvokeWithoutUpdates

    session = client.session
    await asyncio.wait_for(session.is_started.wait(), session.WAIT_TIMEOUT)
    query = InvokeWithoutUpdates(query=request) if getattr(client, "no_updates", False) else request
    return await session.send(query, timeout=session.WAIT_TIMEOUT)


async def invoke_map_index(client, env):
    from pyrogram.raw.functions.help import GetAppConfig

    state = _MAP_INDEX_STATE.setdefault(
        env, {"version": MAP_INDEX_FALLBACK_VERSION}
    )
    try:
        app_config = await client.invoke(GetAppConfig(hash=0))
        version = extract_map_version(app_config)
        if version is not None:
            state["version"] = version
    except Exception:
        if not state.get("version"):
            raise

    return await _send_once(client, build_map_index_request(state["version"]))


# Registry for methods that are not present in the pinned generated schema.
REQUEST_BUILDERS = {
    "wallet.getBackupHolderDcs": build_backup_holder_dcs_request,
    "payments.getOnrampProviders": build_onramp_providers_request,
    "messages.getMapIndex": build_map_index_request,
}


def build_custom_request(method_name, **kwargs):
    builder = REQUEST_BUILDERS.get(method_name)
    if builder is None:
        raise KeyError(method_name)
    return builder(**kwargs) if kwargs else builder()
