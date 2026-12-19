"""Compatibility registry for Telegram TL methods missing from pinned Kurigram.

Keep wire definitions here so adding a method does not require growing main.py.
The pinned Kurigram schema and advertised connection layer remain unchanged.
"""
import asyncio

ONRAMP_PROVIDERS_CRC = b"\xdc\x00\x3e\x3f"
ONRAMP_CRYPTO_CURRENCY = "gram"
GET_BACKUP_HOLDER_DCS_CRC = b"\x94\xd4\x79\xd1"
GET_MAP_INDEX_CRC = b"\x10\x46\xa5\xb6"
MAP_INDEX_ID = 0x5D6F1E18
MAP_INDEX_FALLBACK_VERSION = 20261130

# Layer 235 AI-provider catalogue (compatible with the pinned Layer 237 client).
GET_AGENT_PROVIDERS_CRC = b"\x13\x74\x0e\xce"  # agent.getProviders#ce0e7413
AGENT_PROVIDER_ID = 0x47327C87
AGENT_PROVIDERS_ID = 0x872297F2
AGENT_PROVIDERS_NOT_MODIFIED_ID = 0x43F756AD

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



def register_agent_provider_types():
    """Register Layer 235 agent provider response types absent from pinned Kurigram."""
    from pyrogram.raw.all import objects
    from pyrogram.raw.core import Int, Long, String, TLObject, Vector

    provider_type = objects.get(AGENT_PROVIDER_ID)
    providers_type = objects.get(AGENT_PROVIDERS_ID)
    not_modified_type = objects.get(AGENT_PROVIDERS_NOT_MODIFIED_ID)

    if provider_type is None:
        class Provider(TLObject):
            QUALNAME = "types.agent.Provider"
            __slots__ = ["models_searchable", "id", "title", "vendor", "key_url", "icon_emoji_id"]

            def __init__(self, id, title, vendor, key_url, models_searchable=False, icon_emoji_id=None):
                self.models_searchable = bool(models_searchable)
                self.id = id
                self.title = title
                self.vendor = vendor
                self.key_url = key_url
                self.icon_emoji_id = icon_emoji_id

            @staticmethod
            def read(b, *args):
                flags = Int.read(b)
                return Provider(
                    models_searchable=bool(flags & (1 << 0)),
                    id=String.read(b),
                    title=String.read(b),
                    vendor=String.read(b),
                    key_url=String.read(b),
                    icon_emoji_id=Long.read(b) if flags & (1 << 1) else None,
                )

            def write(self):
                flags = 1 if self.models_searchable else 0
                if self.icon_emoji_id is not None:
                    flags |= 1 << 1
                payload = Int(AGENT_PROVIDER_ID, signed=False) + Int(flags)
                payload += String(self.id) + String(self.title)
                payload += String(self.vendor) + String(self.key_url)
                if self.icon_emoji_id is not None:
                    payload += Long(self.icon_emoji_id)
                return payload

        Provider.ID = AGENT_PROVIDER_ID
        Provider.__name__ = "Provider"
        objects[AGENT_PROVIDER_ID] = Provider
        provider_type = Provider

    if providers_type is None:
        class Providers(TLObject):
            QUALNAME = "types.agent.Providers"
            __slots__ = ["hash", "providers"]

            def __init__(self, hash, providers):
                self.hash = hash
                self.providers = providers

            @staticmethod
            def read(b, *args):
                hash_value = Long.read(b)
                vector_id = Int.read(b, signed=False)
                if vector_id != Vector.ID:
                    raise ValueError(
                        f"Invalid agent.providers vector constructor: 0x{vector_id:08x}"
                    )
                return Providers(
                    hash=hash_value,
                    providers=Vector.read(b, provider_type),
                )

            def write(self):
                vector = (
                    Int(Vector.ID, signed=False)
                    + Int(len(self.providers))
                    + b"".join(provider.write() for provider in self.providers)
                )
                return Int(AGENT_PROVIDERS_ID, signed=False) + Long(self.hash) + vector

        Providers.ID = AGENT_PROVIDERS_ID
        Providers.__name__ = "Providers"
        objects[AGENT_PROVIDERS_ID] = Providers
        providers_type = Providers

    if not_modified_type is None:
        class ProvidersNotModified(TLObject):
            QUALNAME = "types.agent.ProvidersNotModified"
            __slots__ = []

            @staticmethod
            def read(b, *args):
                return ProvidersNotModified()

            def write(self):
                return Int(AGENT_PROVIDERS_NOT_MODIFIED_ID, signed=False)

        ProvidersNotModified.ID = AGENT_PROVIDERS_NOT_MODIFIED_ID
        ProvidersNotModified.__name__ = "ProvidersNotModified"
        objects[AGENT_PROVIDERS_NOT_MODIFIED_ID] = ProvidersNotModified
        not_modified_type = ProvidersNotModified

    return provider_type, providers_type, not_modified_type


def build_agent_providers_request(hash=0):
    """Build agent.getProviders(hash) and register its Layer 235 response schema."""
    from pyrogram.raw.core import Long

    register_agent_provider_types()
    return _request_type(
        "GetProviders",
        GET_AGENT_PROVIDERS_CRC + Long(int(hash)),
    )


# Registry for methods that are not present in the pinned generated schema.
REQUEST_BUILDERS = {
    "wallet.getBackupHolderDcs": build_backup_holder_dcs_request,
    "payments.getOnrampProviders": build_onramp_providers_request,
    "messages.getMapIndex": build_map_index_request,
    "agent.getProviders": build_agent_providers_request,
}


def build_custom_request(method_name, **kwargs):
    builder = REQUEST_BUILDERS.get(method_name)
    if builder is None:
        raise KeyError(method_name)
    return builder(**kwargs) if kwargs else builder()
