import copy
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from pyrogram.raw.core import Int, String
import telegram_tl
import main


class CustomTlRequestTests(unittest.TestCase):
    def test_onramp_request_wire_format_is_unchanged(self):
        request = telegram_tl.build_onramp_providers_request()
        self.assertEqual(
            bytes(request),
            telegram_tl.ONRAMP_PROVIDERS_CRC
            + Int(1)
            + String(telegram_tl.ONRAMP_CRYPTO_CURRENCY),
        )

    def test_backup_holder_request_wire_format_is_unchanged(self):
        request = telegram_tl.build_backup_holder_dcs_request()
        self.assertEqual(bytes(request), telegram_tl.GET_BACKUP_HOLDER_DCS_CRC)

    def test_map_index_request_uses_constructor_and_int32_version(self):
        request = telegram_tl.build_map_index_request(20261219)
        self.assertEqual(
            bytes(request),
            telegram_tl.GET_MAP_INDEX_CRC + Int(20261219),
        )

    def test_map_index_constructor_is_registered_and_decodes_documents(self):
        from pyrogram import raw

        map_type = telegram_tl.register_map_index_type()
        self.assertEqual(map_type.ID, telegram_tl.MAP_INDEX_ID)
        document = raw.types.Document(
            id=123,
            access_hash=456,
            file_reference=b"ref",
            date=100,
            mime_type="application/octet-stream",
            size=10,
            dc_id=4,
            attributes=[],
        )
        decoded = map_type(index=document, style=document, glyphs=document)
        payload = main.pyrogram_raw_to_dict(decoded)
        self.assertEqual(payload["_"], "types.MapIndex")
        self.assertEqual(payload["index"]["id"], 123)

    def test_map_version_is_read_from_app_config(self):
        app_config = SimpleNamespace(
            config=SimpleNamespace(
                value=[
                    SimpleNamespace(key="other", value=SimpleNamespace(value="x")),
                    SimpleNamespace(key="map_version", value=SimpleNamespace(value="20261219")),
                ]
            )
        )
        self.assertEqual(telegram_tl.extract_map_version(app_config), 20261219)

    def test_invalid_map_version_is_ignored(self):
        app_config = SimpleNamespace(
            config=SimpleNamespace(
                value=[SimpleNamespace(key="map_version", value="not-an-int")]
            )
        )
        self.assertIsNone(telegram_tl.extract_map_version(app_config))

    def test_custom_registry_exposes_expected_methods(self):
        self.assertEqual(
            set(telegram_tl.REQUEST_BUILDERS),
            {
                "wallet.getBackupHolderDcs",
                "payments.getOnrampProviders",
                "messages.getMapIndex",
                "agent.getProviders",
            },
        )

    def test_main_builder_routes_map_index_to_custom_registry(self):
        request = main.build_telegram_method_request("messages.getMapIndex")
        self.assertEqual(
            bytes(request),
            telegram_tl.GET_MAP_INDEX_CRC
            + Int(telegram_tl.MAP_INDEX_FALLBACK_VERSION),
        )

    def test_main_builder_keeps_existing_custom_methods_available(self):
        self.assertEqual(
            bytes(main.build_telegram_method_request("wallet.getBackupHolderDcs")),
            telegram_tl.GET_BACKUP_HOLDER_DCS_CRC,
        )
        self.assertEqual(
            bytes(main.build_telegram_method_request("payments.getOnrampProviders")),
            telegram_tl.ONRAMP_PROVIDERS_CRC
            + Int(1)
            + String(telegram_tl.ONRAMP_CRYPTO_CURRENCY),
        )

    def test_map_index_comparison_ignores_rotating_document_handles(self):
        payload_a = {
            "_": "types.MapIndex",
            "index": {"_": "types.Document", "id": 1, "access_hash": 10, "file_reference": "a", "size": 20},
            "style": {"_": "types.Document", "id": 2, "access_hash": 11, "file_reference": "b", "size": 30},
            "glyphs": {"_": "types.Document", "id": 3, "access_hash": 12, "file_reference": "c", "size": 40},
        }
        payload_b = copy.deepcopy(payload_a)
        for number, key in enumerate(("index", "style", "glyphs"), start=100):
            payload_b[key]["access_hash"] = number
            payload_b[key]["file_reference"] = f"rotated-{number}"

        encode = lambda value: (main.json.dumps(value) + "\n").encode()
        self.assertEqual(
            main.normalize_telegram_method_for_compare(encode(payload_a)),
            main.normalize_telegram_method_for_compare(encode(payload_b)),
        )
        payload_b["glyphs"]["size"] = 999
        self.assertNotEqual(
            main.normalize_telegram_method_for_compare(encode(payload_a)),
            main.normalize_telegram_method_for_compare(encode(payload_b)),
        )

    def test_need_doc_invalid_is_treated_as_unavailable(self):
        self.assertTrue(main.is_telegram_method_unavailable(RuntimeError("500 NEED_DOC_INVALID")))

    def test_layer237_schema_methods_are_available(self):
        from pyrogram.raw.functions.messages import GetShareThemeBackdrops, GetVoipModels
        from pyrogram.raw.functions.feed import GetInterestCategories
        from pyrogram.raw.functions.payments import GetCurrencyRates

        self.assertIsInstance(
            main.build_telegram_method_request("messages.getShareThemeBackdrops"),
            GetShareThemeBackdrops,
        )
        self.assertIsInstance(
            main.build_telegram_method_request("feed.getInterestCategories"),
            GetInterestCategories,
        )
        self.assertIsInstance(
            main.build_telegram_method_request("messages.getVoipModels"),
            GetVoipModels,
        )
        self.assertIsInstance(
            main.build_telegram_method_request("wallet.getCurrencyRates"),
            GetCurrencyRates,
        )

    def test_global_method_resources_are_enabled_in_both_manifests(self):
        expected = {
            "wallet.getCurrencyRates",
            "wallet.getBackupHolderDcs",
            "payments.getOnrampProviders",
            "messages.getShareThemeBackdrops",
            "feed.getInterestCategories",
            "messages.getVoipModels",
            "messages.getMapIndex",
        }
        for env, path in (("prod", "prod.txt"), ("test", "test.txt")):
            with self.subTest(env=env):
                resources = {
                    line.split()[0].removeprefix("method:")
                    for line in Path(path).read_text(encoding="utf-8").splitlines()
                    if line.startswith("method:")
                }
                self.assertTrue(expected.issubset(resources))

    def test_currency_rates_comparison_ignores_live_rate_values(self):
        first = {
            "_": "types.payments.CurrencyRates",
            "rates": [
                {"currency": "USD", "rate": 1.23},
                {"currency": "EUR", "rate": 1.11},
            ],
        }
        second = {
            "_": "types.payments.CurrencyRates",
            "rates": [
                {"currency": "USD", "rate": 9.99},
                {"currency": "EUR", "rate": 8.88},
            ],
        }
        encode = lambda value: (main.json.dumps(value) + "\n").encode()
        self.assertEqual(
            main.normalize_telegram_method_for_compare(encode(first)),
            main.normalize_telegram_method_for_compare(encode(second)),
        )
        second["rates"].append({"currency": "GBP", "rate": 1.0})
        self.assertNotEqual(
            main.normalize_telegram_method_for_compare(encode(first)),
            main.normalize_telegram_method_for_compare(encode(second)),
        )

    def test_voip_model_comparison_ignores_document_handles(self):
        first = [
            {"_": "types.VoipModel", "version": 1, "languages": ["en"],
             "document": {"id": 11, "access_hash": 100, "file_reference": "a"}}
        ]
        second = [
            {"_": "types.VoipModel", "version": 1, "languages": ["en"],
             "document": {"id": 11, "access_hash": 999, "file_reference": "b"}}
        ]
        encode = lambda value: (main.json.dumps(value) + "\n").encode()
        self.assertEqual(
            main.normalize_telegram_method_for_compare(encode(first)),
            main.normalize_telegram_method_for_compare(encode(second)),
        )

    def test_feed_interest_categories_scrubs_account_selection(self):
        payload = {
            "_": "types.feed.InterestCategories",
            "categories": [{"id": 1, "title": "Technology"}],
            "selected": [1, 2],
        }
        cleaned = main.sanitize_telegram_method_payload(payload)
        self.assertIn("categories", cleaned)
        self.assertNotIn("selected", cleaned)

    def test_existing_layer_advertisement_is_unchanged(self):
        import pyrogram.raw.all as raw_all
        import pyrogram.session.session as session_module

        self.assertEqual(raw_all.layer, 239)
        self.assertEqual(session_module.layer, 239)


class MapIndexInvocationTests(unittest.IsolatedAsyncioTestCase):
    async def test_invocation_uses_latest_app_config_version_and_sends_once(self):
        original_state = copy.deepcopy(telegram_tl._MAP_INDEX_STATE)
        try:
            telegram_tl._MAP_INDEX_STATE["test"] = {"version": telegram_tl.MAP_INDEX_FALLBACK_VERSION}
            session = SimpleNamespace(
                is_started=SimpleNamespace(wait=AsyncMock()),
                WAIT_TIMEOUT=1,
                send=AsyncMock(return_value="map-response"),
            )
            client = SimpleNamespace(
                session=session,
                no_updates=False,
                invoke=AsyncMock(
                    return_value=SimpleNamespace(
                        config=SimpleNamespace(
                            value=[
                                SimpleNamespace(
                                    key="map_version",
                                    value=SimpleNamespace(value=20261219),
                                )
                            ]
                        )
                    )
                ),
            )
            result = await telegram_tl.invoke_map_index(client, "test")
            self.assertEqual(result, "map-response")
            self.assertEqual(session.send.await_count, 1)
            sent = session.send.await_args.args[0]
            self.assertEqual(bytes(sent), telegram_tl.GET_MAP_INDEX_CRC + Int(20261219))
        finally:
            telegram_tl._MAP_INDEX_STATE.clear()
            telegram_tl._MAP_INDEX_STATE.update(original_state)

    async def test_app_config_failure_uses_safe_fallback_version(self):
        original_state = copy.deepcopy(telegram_tl._MAP_INDEX_STATE)
        try:
            telegram_tl._MAP_INDEX_STATE["prod"] = {"version": 20261130}
            session = SimpleNamespace(
                is_started=SimpleNamespace(wait=AsyncMock()),
                WAIT_TIMEOUT=1,
                send=AsyncMock(return_value="fallback-response"),
            )
            client = SimpleNamespace(
                session=session,
                no_updates=False,
                invoke=AsyncMock(side_effect=RuntimeError("config unavailable")),
            )
            result = await telegram_tl.invoke_map_index(client, "prod")
            self.assertEqual(result, "fallback-response")
            sent = session.send.await_args.args[0]
            self.assertEqual(bytes(sent), telegram_tl.GET_MAP_INDEX_CRC + Int(20261130))
        finally:
            telegram_tl._MAP_INDEX_STATE.clear()
            telegram_tl._MAP_INDEX_STATE.update(original_state)


class AgentProvidersTlTests(unittest.TestCase):
    def test_main_builder_routes_agent_get_providers_to_compatibility_request(self):
        from pyrogram.raw.core import Long

        request = main.build_telegram_method_request("agent.getProviders")
        self.assertEqual(
            bytes(request),
            telegram_tl.GET_AGENT_PROVIDERS_CRC + Long(0),
        )

    def test_agent_get_providers_request_uses_verified_constructor_and_hash(self):
        from pyrogram.raw.core import Long

        request = telegram_tl.build_agent_providers_request(hash=0)
        self.assertEqual(
            bytes(request),
            telegram_tl.GET_AGENT_PROVIDERS_CRC + Long(0),
        )
        self.assertEqual(telegram_tl.GET_AGENT_PROVIDERS_CRC, b"\x13\x74\x0e\xce")

    def test_agent_provider_response_types_decode_full_and_not_modified(self):
        from io import BytesIO
        from pyrogram.raw.core import Int, Long, TLObject, Vector

        provider_type, _, not_modified_type = telegram_tl.register_agent_provider_types()
        provider = provider_type(
            id="example",
            title="Example AI",
            vendor="Example Inc.",
            key_url="https://example.com/key",
            models_searchable=True,
            icon_emoji_id=987654321,
        )
        encoded = (
            Int(telegram_tl.AGENT_PROVIDERS_ID, signed=False)
            + Long(123456)
            + Int(Vector.ID, signed=False)
            + Int(1)
            + provider.write()
        )
        decoded = TLObject.read(BytesIO(encoded))
        payload = main.pyrogram_raw_to_dict(decoded)
        self.assertEqual(payload["_"], "types.agent.Providers")
        self.assertEqual(payload["hash"], 123456)
        self.assertEqual(payload["providers"], [{
            "_": "types.agent.Provider",
            "models_searchable": True,
            "id": "example",
            "title": "Example AI",
            "vendor": "Example Inc.",
            "key_url": "https://example.com/key",
            "icon_emoji_id": 987654321,
        }])

        not_modified = TLObject.read(
            BytesIO(Int(telegram_tl.AGENT_PROVIDERS_NOT_MODIFIED_ID, signed=False))
        )
        self.assertIsInstance(not_modified, not_modified_type)
        self.assertEqual(
            main.pyrogram_raw_to_dict(not_modified),
            {"_": "types.agent.ProvidersNotModified"},
        )

    def test_agent_response_scrubbing_keeps_only_public_catalogue_fields(self):
        payload = {
            "_": "types.agent.Providers",
            "hash": 123,
            "providers": [{
                "_": "types.agent.Provider",
                "id": "example",
                "title": "Example",
                "vendor": "Example Inc.",
                "key_url": "https://example.com/key",
                "models_searchable": True,
            }],
        }
        cleaned = main.sanitize_telegram_method_payload(payload)
        self.assertEqual(cleaned, payload)
        self.assertNotIn("access_hash", str(cleaned))
        self.assertNotIn("api_key", str(cleaned))

    def test_agent_get_providers_is_enabled_in_both_manifests(self):
        for env, path in (("prod", "prod.txt"), ("test", "test.txt")):
            with self.subTest(env=env):
                resources = {
                    line.split()[0].removeprefix("method:")
                    for line in Path(path).read_text(encoding="utf-8").splitlines()
                    if line.startswith("method:")
                }
                self.assertIn("agent.getProviders", resources)

    def test_agent_not_available_remains_a_supported_optional_response(self):
        self.assertTrue(
            main.is_telegram_method_unavailable(
                RuntimeError("400 AGENT_NOT_AVAILABLE")
            )
        )


if __name__ == "__main__":
    unittest.main()
