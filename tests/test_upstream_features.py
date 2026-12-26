import asyncio
import tempfile
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pyrogram import raw

import main


class TranscriptionModelProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_poll_uses_ceiling_and_picks_up_new_version_immediately(self):
        class Request:
            def __init__(self, version):
                self.version = version

        class Client:
            def __init__(self):
                self.models = [SimpleNamespace(version=1), SimpleNamespace(version=8)]
                self.versions = []

            async def invoke(self, request):
                self.versions.append(request.version)
                if request.version != main._TRANSCRIPTION_MODELS_PROBE_CEILING:
                    self.fail("Expected every poll to use the int32 ceiling")
                return self.models

        client = Client()
        state = {"prod": {"version": 1, "checked_at": 0.0}}
        first = await main._invoke_versioned_models(
            client, "prod", state, Request, "test transcription"
        )
        self.assertEqual(max(model.version for model in first), 8)
        self.assertEqual(state["prod"]["version"], 8)

        client.models = [
            SimpleNamespace(version=1),
            SimpleNamespace(version=8),
            SimpleNamespace(version=9),
        ]
        second = await main._invoke_versioned_models(
            client, "prod", state, Request, "test transcription"
        )
        self.assertEqual(max(model.version for model in second), 9)
        self.assertEqual(state["prod"]["version"], 9)
        self.assertEqual(
            client.versions,
            [main._TRANSCRIPTION_MODELS_PROBE_CEILING] * 2,
        )

    async def test_ceiling_failure_falls_back_to_last_known_version(self):
        class Request:
            def __init__(self, version):
                self.version = version

        class Client:
            def __init__(self):
                self.versions = []

            async def invoke(self, request):
                self.versions.append(request.version)
                if request.version == main._TRANSCRIPTION_MODELS_PROBE_CEILING:
                    raise RuntimeError("ceiling rejected")
                return [SimpleNamespace(version=1), SimpleNamespace(version=8)]

        client = Client()
        state = {"prod": {"version": 8, "checked_at": 0.0}}
        result = await main._invoke_versioned_models(
            client, "prod", state, Request, "test transcription"
        )

        self.assertEqual(max(model.version for model in result), 8)
        self.assertEqual(
            client.versions,
            [main._TRANSCRIPTION_MODELS_PROBE_CEILING, 8],
        )
        self.assertEqual(state["prod"]["version"], 8)


class AiComposeTonesTests(unittest.TestCase):
    def setUp(self):
        self.default = raw.types.AiComposeToneDefault(
            tone="formal", emoji_id=123, title="Formal"
        )
        self.custom = raw.types.AiComposeTone(
            id=42, access_hash=99, slug="formal", title="Personal",
            creator=False, author_id=None,
        )

    def payload(self, tones=None, hash_value=1):
        return raw.types.aicompose.Tones(
            hash=hash_value,
            tones=tones if tones is not None else [self.default, self.custom],
            users=[raw.types.User(id=777, first_name="Private author")],
        )

    def clean(self, response):
        return main.sanitize_telegram_method_payload(
            main.pyrogram_raw_to_dict(response)
        )

    def test_only_system_default_tones_survive(self):
        self.assertEqual(self.clean(self.payload()), {
            "_": "types.aicompose.Tones",
            "tones": [{
                "_": "types.AiComposeToneDefault",
                "tone": "formal", "emoji_id": 123, "title": "Formal",
            }],
        })

    def test_hash_and_custom_tone_changes_are_ignored(self):
        baseline = self.clean(self.payload([self.default]))
        self.assertEqual(baseline, self.clean(self.payload(hash_value=987)))
        changed_custom = raw.types.AiComposeTone(
            id=42, access_hash=100, slug="formal", title="Changed personal",
            creator=True, author_id=None,
        )
        self.assertEqual(baseline, self.clean(self.payload([self.default, changed_custom], 654)))

    def test_system_tone_changes_remain_detectable(self):
        baseline = self.clean(self.payload())
        for field, value in (("tone", "casual"), ("title", "Official"), ("emoji_id", 456)):
            with self.subTest(field=field):
                changed = raw.types.AiComposeToneDefault(
                    tone=self.default.tone,
                    emoji_id=self.default.emoji_id,
                    title=self.default.title,
                )
                setattr(changed, field, value)
                self.assertNotEqual(baseline, self.clean(self.payload([changed])))

    def test_request_uses_hash_zero_and_is_enabled_in_both_environments(self):
        request = main.build_telegram_method_request("aicompose.getTones")
        self.assertIsInstance(request, raw.functions.aicompose.GetTones)
        self.assertEqual(request.hash, 0)
        for env in ("prod", "test"):
            resources = [
                item for item in main.load_urls(env)
                if item.method_name == "aicompose.getTones"
            ]
            self.assertEqual(len(resources), 1)
            self.assertEqual(resources[0].filename, "aicompose.getTones.json")

    def test_fetch_serializes_only_scrubbed_system_tones(self):
        client = unittest.mock.Mock(invoke=unittest.mock.AsyncMock(return_value=self.payload()))

        async def fetch():
            with patch.dict("os.environ", {
                "TELEGRAM_API_ID": "12345",
                "TELEGRAM_API_HASH": "test-api-hash",
            }), patch.object(
                main, "_get_telegram_method_client",
                new=unittest.mock.AsyncMock(return_value=client),
            ):
                return await main.fetch_telegram_method_content("aicompose.getTones", "prod")

        content = asyncio.run(fetch())
        self.assertEqual(__import__("json").loads(content), self.clean(self.payload()))
        self.assertNotIn(b"Private author", content)
        self.assertNotIn(b"access_hash", content)


class TelegramMethodSafetyTests(unittest.TestCase):
    def test_file_list_uses_current_nested_expandable_blockquote_schema(self):
        block = main._rich_file_list(["main.py", "config.json"])
        self.assertEqual(block["type"], "expandable_blockquote")
        self.assertNotIn("text", block)
        self.assertEqual(len(block["blocks"]), 1)
        nested_list = block["blocks"][0]
        self.assertEqual(nested_list["type"], "list")
        self.assertEqual(len(nested_list["items"]), 2)
        first = nested_list["items"][0]["blocks"][0]
        second = nested_list["items"][1]["blocks"][0]
        self.assertEqual(first["type"], "paragraph")
        self.assertEqual(first["text"], "main.py")
        self.assertEqual(second["text"], "config.json")

    def test_file_list_includes_every_filename_without_more_placeholder(self):
        names = [f"file_{index}.json" for index in range(75)]
        blocks = main._rich_notification_blocks(
            title="Update",
            updated_names=names,
            ai_text="Summary",
        )
        expandable = next(
            block for block in blocks if block["type"] == "expandable_blockquote"
        )
        items = expandable["blocks"][0]["items"]
        self.assertEqual(len(items), 75)
        self.assertIn("file_74.json", str(items))
        self.assertIn("file_0.json", str(items))
        self.assertTrue(all(len(item["blocks"]) == 1 for item in items))
        self.assertNotIn("and 40 more files", str(blocks))

    def test_each_changed_file_is_rendered_as_its_own_bullet(self):
        names = ["one.css", "two.css", "three.js", "four.js", "five.js"]
        block = main._rich_file_list(names)
        items = block["blocks"][0]["items"]
        self.assertEqual(len(items), len(names))
        rendered = [item["blocks"][0]["text"] for item in items]
        self.assertEqual(
            rendered,
            names,
        )

    def test_python_list_ai_summary_is_normalized(self):
        raw = "['Included models cover tinylid.bin.gz and silero_vad.onnx.gz.']"
        self.assertEqual(
            main._parse_ai_summary_points(raw),
            ["Included models cover tinylid.bin.gz and silero_vad.onnx.gz."],
        )

    def test_malformed_json_ai_summary_recovers_unquoted_bullet(self):
        raw = (
            '{"bullets":["Removed view transitions across page navigation in '
            'webapp-common.js and premiumbot.css, eliminating duplicate '
            'animations.",Added initial state placeholders and preloading '
            'support for 3D GL icons and Lottie stickers in premiumbot-3d.js, '
            'premiumbot-lottie.js, and related CSS files to prevent empty '
            'slots during page loads.","Updated UI styling and structure '
            'across components, including disabling native scrollbars and '
            'updating pill badge colors and spacing."]}'
        )
        points = main._parse_ai_summary_points(raw)
        self.assertEqual(len(points), 3)
        self.assertTrue(points[0].startswith("Removed view transitions"))
        self.assertTrue(points[1].startswith("Added initial state placeholders"))
        self.assertTrue(points[2].startswith("Updated UI styling"))
        self.assertNotIn('{"bullets"', str(points))

    def test_json_array_ai_summary_is_normalized(self):
        raw = '["First change.", "Second change."]'
        self.assertEqual(
            main._parse_ai_summary_points(raw),
            ["First change.", "Second change."],
        )

    def test_code_diff_is_rendered_in_collapsible_preformatted_block(self):
        diff = "diff --git a/app.js b/app.js\n+added\n-removed"
        blocks = main._rich_notification_blocks(
            title="Updated Files",
            updated_names=["app.js"],
            ai_text="Summary",
            diff_text=diff,
        )
        details = [block for block in blocks if block["type"] == "details"]
        self.assertEqual([block["summary"] for block in details], ["AI Summary", "Changes"])
        code_block = details[1]["blocks"][0]
        self.assertEqual(code_block["type"], "pre")
        self.assertEqual(code_block["language"], "diff")
        self.assertIn("+added", code_block["text"])
        self.assertIn("-removed", code_block["text"])

    def test_new_and_updated_files_are_separate_notification_batches(self):
        batches = main._change_notification_batches(
            new_names=["new-a.json", "new-b.json"],
            updated_names=["changed-a.json"],
        )
        self.assertEqual(
            batches,
            [
                ("🆕 New Files", "new", ["new-a.json", "new-b.json"]),
                ("🔄 Updated Files", "updated", ["changed-a.json"]),
            ],
        )

        new_blocks = main._rich_notification_blocks(
            title=batches[0][0],
            new_names=batches[0][2],
            ai_text="Summary",
        )
        updated_blocks = main._rich_notification_blocks(
            title=batches[1][0],
            updated_names=batches[1][2],
            ai_text="Summary",
        )
        self.assertIn("new-a.json", str(new_blocks))
        self.assertNotIn("changed-a.json", str(new_blocks))
        self.assertIn("changed-a.json", str(updated_blocks))
        self.assertNotIn("new-a.json", str(updated_blocks))
        self.assertEqual(new_blocks[0]["text"], "🆕 2 new files")
        self.assertEqual(updated_blocks[0]["text"], "🔄 1 file updated")

    def test_compact_rich_notification_layout(self):
        test_blocks = main._rich_notification_blocks(
            title="Updated Files",
            environment="test",
            updated_names=["one.json", "two.json"],
            ai_text="Explains both changes.",
            commit_url="https://github.com/example/data/commit/abc123",
        )
        expected_test_button = {
            "type": "button",
            "button": {
                "text": "Test Server",
                "style": "success",
                "disabled": {},
            },
        }
        self.assertEqual(test_blocks[0], {
            "type": "paragraph",
            "text": [expected_test_button],
        })
        self.assertEqual(test_blocks[1], {
            "type": "heading",
            "text": "🔄 2 files updated",
            "size": 3,
        })
        self.assertEqual(test_blocks[2], {"type": "divider"})
        self.assertEqual(test_blocks[3]["type"], "expandable_blockquote")
        file_items = test_blocks[3]["blocks"][0]["items"]
        self.assertEqual([item["blocks"][0]["text"] for item in file_items], ["one.json", "two.json"])
        self.assertEqual([block["summary"] for block in test_blocks if block["type"] == "details"], ["AI Summary"])
        self.assertEqual(test_blocks[-1], {
            "type": "footer",
            "text": [
                {"type": "bold", "text": "@BotApiNews"},
                " • ",
                {
                    "type": "button",
                    "button": {
                        "text": "Commit",
                        "style": "primary",
                        "url": "https://github.com/example/data/commit/abc123",
                    },
                },
            ],
        })
        self.assertFalse(any(block.get("type") == "buttons" for block in test_blocks))

        production_blocks = main._rich_notification_blocks(
            title="New Files",
            environment="production",
            new_names=["new.json"],
            ai_text="Explains the new resource.",
        )
        self.assertEqual(production_blocks[1], {
            "type": "heading",
            "text": "🆕 1 new file",
            "size": 3,
        })
        self.assertEqual(production_blocks[-1], {
            "type": "footer",
            "text": [{"type": "bold", "text": "@BotApiNews"}],
        })

    def test_mixed_file_counts_use_changed_heading(self):
        blocks = main._rich_notification_blocks(
            title="Changes",
            updated_names=["updated.json"],
            new_names=["new.json", "another-new.json"],
            ai_text="Summary",
        )
        self.assertEqual(blocks[0], {
            "type": "heading",
            "text": "🆕🔄 3 files changed",
            "size": 3,
        })
    def test_inline_rich_text_button_is_counted_in_message_character_limit(self):
        blocks = [
            main._rich_paragraph([{
                "type": "button",
                "button": {
                    "text": "Test Server",
                    "style": "success",
                    "disabled": {},
                },
            }]),
        ]
        self.assertEqual(main._rich_message_metrics(blocks), (11, 1))

    def test_ai_summary_prompt_is_detailed_without_expanding_free_tier_budget(self):
        self.assertIn("human-readable technical change summary", main.AI_SUMMARY_PROMPT)
        self.assertIn("Do not force a fixed bullet count", main.AI_SUMMARY_PROMPT)
        self.assertIn("before/after behaviour", main.AI_SUMMARY_PROMPT)
        self.assertNotIn("Usually use 1–4 bullets", main.AI_SUMMARY_PROMPT)

        generation_config = main.CONFIG["ai_summary"]
        self.assertEqual(generation_config["max_diff_chars"], 60000)
        self.assertEqual(generation_config["max_raw_diff_chars"], 2000000)
        self.assertEqual(generation_config["max_compressed_chars"], 90000)

    def test_ai_rich_text_supports_clean_semantic_emphasis(self):
        parsed = main._rich_markup(
            "<b>Behaviour change</b> with <i>context</i>, "
            "<mark>important value</mark>, and <s>removed option</s>"
        )
        self.assertEqual(
            parsed,
            [
                {"type": "bold", "text": "Behaviour change"},
                " with ",
                {"type": "italic", "text": "context"},
                ", ",
                {"type": "marked", "text": "important value"},
                ", and ",
                {"type": "strikethrough", "text": "removed option"},
            ],
        )

    def test_rich_message_documented_limits_are_checked(self):
        blocks = main._rich_notification_blocks(
            title="Update",
            updated_names=[f"file_{index}.json" for index in range(40)],
            ai_text="A <b>formatted</b> summary with <code>code</code>.",
        )
        characters, block_count = main._validate_rich_message_limits(blocks)
        self.assertGreater(characters, 0)
        self.assertLessEqual(characters, 32768)
        self.assertLessEqual(block_count, 500)

        too_many_chars = [{"type": "paragraph", "text": "x" * 32769}]
        with self.assertRaisesRegex(ValueError, "32,768-character"):
            main._validate_rich_message_limits(too_many_chars)

        too_many_blocks = [
            {"type": "paragraph", "text": "x"} for _ in range(501)
        ]
        with self.assertRaisesRegex(ValueError, "500-block"):
            main._validate_rich_message_limits(too_many_blocks)

    def test_config_json_resources_use_config_category(self):
        names = (
            "help.getAppConfig.json",
            "help.getCdnConfig.json",
            "help.getConfig.json",
            "help.getCountriesList.json",
            "help.getInviteText.json",
            "help.getPassportConfig.json",
            "help.getPremiumPromo.json",
            "help.getPromoData.json",
            "help.getTimezonesList.json",
        )
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(main.classify_resource_category(name), "config")
        self.assertEqual(
            main.classify_resource_category("aicompose.getTones.json"), "json"
        )

    def test_misplaced_config_duplicates_are_removed_after_normalization(self):
        with tempfile.TemporaryDirectory() as temp:
            watch_dir = Path(temp) / "production"
            canonical = watch_dir / "config" / "help.getConfig.json"
            misplaced = watch_dir / "json" / "help.getConfig.json"
            canonical.parent.mkdir(parents=True)
            misplaced.parent.mkdir(parents=True)
            canonical.write_text(
                '{"_":"types.Config","date":1,"expires":10,"feature":true}',
                encoding="utf-8",
            )
            misplaced.write_text(
                '{"_":"types.Config","date":2,"expires":20,"feature":true}',
                encoding="utf-8",
            )

            with patch.object(
                main, "get_env_paths", return_value=(watch_dir, Path(temp) / "state")
            ):
                moved = main.migrate_legacy_resource_layout("prod")

            self.assertEqual(moved, 1)
            self.assertTrue(canonical.is_file())
            self.assertFalse(misplaced.exists())

    def test_misplaced_config_with_real_difference_is_archived(self):
        with tempfile.TemporaryDirectory() as temp:
            watch_dir = Path(temp) / "production"
            canonical = watch_dir / "config" / "help.getConfig.json"
            misplaced = watch_dir / "json" / "help.getConfig.json"
            canonical.parent.mkdir(parents=True)
            misplaced.parent.mkdir(parents=True)
            canonical.write_text(
                '{"_":"types.Config","date":1,"expires":10,"feature":true}',
                encoding="utf-8",
            )
            misplaced.write_text(
                '{"_":"types.Config","date":2,"expires":20,"feature":false}',
                encoding="utf-8",
            )

            with patch.object(
                main, "get_env_paths", return_value=(watch_dir, Path(temp) / "state")
            ):
                moved = main.migrate_legacy_resource_layout("prod")

            self.assertEqual(moved, 1)
            self.assertTrue(canonical.is_file())
            self.assertFalse(misplaced.exists())
            self.assertEqual(
                (watch_dir / "legacy" / "help.getConfig.json").read_text(
                    encoding="utf-8"
                ),
                '{"_":"types.Config","date":2,"expires":20,"feature":false}',
            )

    def test_legacy_conflicting_snapshot_is_archived_not_fatal(self):
        with tempfile.TemporaryDirectory() as temp:
            watch_dir = Path(temp) / "production"
            watch_dir.mkdir()
            legacy = watch_dir / "aicompose.getTones.json"
            canonical = watch_dir / "json" / "aicompose.getTones.json"
            canonical.parent.mkdir()
            legacy.write_text('{"tones":["old","extra"]}', encoding="utf-8")
            canonical.write_text('{"tones":["current"]}', encoding="utf-8")

            with patch.object(
                main, "get_env_paths", return_value=(watch_dir, Path(temp) / "state")
            ):
                moved = main.migrate_legacy_resource_layout("prod")

            archive = watch_dir / "legacy" / "aicompose.getTones.json"
            self.assertEqual(moved, 1)
            self.assertFalse(legacy.exists())
            self.assertEqual(canonical.read_text(encoding="utf-8"), '{"tones":["current"]}')
            self.assertEqual(
                archive.read_text(encoding="utf-8"), '{"tones":["old","extra"]}'
            )

    def test_ai_summary_keeps_supported_inline_rich_text_inside_details(self):
        blocks = main._rich_notification_blocks(
            title="Update",
            ai_text="<b>Core changed</b> in <code>send()</code>",
        )
        details = next(block for block in blocks if block["type"] == "details")
        self.assertEqual(details["blocks"][0]["type"], "list")
        self.assertEqual(details["blocks"][0]["items"][0]["type"], "1")
        self.assertEqual(details["blocks"][0]["items"][0]["value"], 1)
        self.assertEqual(
            details["blocks"][0]["items"][0]["blocks"][0]["text"],
            [
                {"type": "bold", "text": "Core changed"},
                " in ",
                {"type": "code", "text": "send()"},
            ],
        )
        self.assertEqual(
            details["blocks"][0]["items"][0]["blocks"][0]["type"],
            "paragraph",
        )

    def test_ai_summary_uses_native_numbered_rich_list(self):
        blocks = main._rich_notification_blocks(
            title="Update",
            ai_text="<b>First change</b>\nSecond change\nThird change",
        )
        details = next(block for block in blocks if block["type"] == "details")
        numbered = details["blocks"][0]
        self.assertEqual(numbered["type"], "list")
        self.assertEqual([item["type"] for item in numbered["items"]], ["1", "1", "1"])
        self.assertEqual([item["value"] for item in numbered["items"]], [1, 2, 3])
        self.assertEqual(
            numbered["items"][0]["blocks"][0]["text"],
            {"type": "bold", "text": "First change"},
        )

    def test_scrub_tones_keeps_only_system_defaults(self):
        payload = {
            "_": "types.aicompose.Tones",
            "hash": 999,
            "tones": [
                {"_": "types.AiComposeToneDefault", "id": 1, "title": "Default"},
                {"_": "types.AiComposeTone", "id": 2, "title": "Personal"},
            ],
            "users": [{"_": "types.User", "id": 10}],
        }
        cleaned = main.sanitize_telegram_method_payload(payload)
        self.assertEqual(
            [tone["_"] for tone in cleaned["tones"]],
            ["types.AiComposeToneDefault"],
        )
        self.assertNotIn("hash", cleaned)
        self.assertNotIn("users", cleaned)

    def test_scrub_feed_selected_account_preferences(self):
        payload = {
            "_": "types.feed.InterestCategories",
            "categories": [{"id": 1, "title": "Tech"}],
            "selected": [{"id": 1}],
        }
        cleaned = main.sanitize_telegram_method_payload(payload)
        self.assertIn("categories", cleaned)
        self.assertNotIn("selected", cleaned)

    def test_scrub_self_user_and_phone(self):
        payload = [
            {"_": "types.User", "is_self": True, "id": 1, "phone": "123"},
            {"_": "types.User", "is_self": False, "id": 2, "phone": "456"},
        ]
        cleaned = main.sanitize_telegram_method_payload(payload)
        self.assertEqual(len(cleaned), 1)
        self.assertNotIn("phone", cleaned[0])

    def test_supported_method_builders(self):
        names = (
            "help.getAppConfig",
            "help.getConfig",
            "help.getCountriesList",
            "help.getInviteText",
            "help.getCdnConfig",
            "help.getPassportConfig",
            "help.getTimezonesList",
            "help.getPremiumPromo",
            "help.getPromoData",
            "messages.getShareThemeBackdrops",
            "feed.getInterestCategories",
            "messages.getVoipModels",
            "wallet.getCurrencyRates",
            "aicompose.getTones",
            "langpack.getLanguages",
            "langpack.getLangPack",
            "langpack.getDifference",
        )
        for name in names:
            with self.subTest(method=name):
                self.assertIsNotNone(main.build_telegram_method_request(name))

    def test_wallet_mutations_are_rejected(self):
        for name in ("wallet.sendTransfer", "wallet.exportSecretPhrase"):
            with self.subTest(method=name), self.assertRaises(ValueError):
                main.build_telegram_method_request(name)

    def test_unsupported_newer_methods_fail_closed(self):
        names = (
            "agent.getModels",
        )
        for name in names:
            with self.subTest(method=name), self.assertRaises(ValueError):
                main.build_telegram_method_request(name)

    def test_notification_diff_pretty_prints_only_minified_json(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            repo_dir = root / "data"
            repo_dir.mkdir()
            def git(*args):
                return subprocess.run(
                    ["git", *args], cwd=repo_dir, check=True,
                    capture_output=True, text=True,
                )

            git("init")
            git("config", "user.name", "Tchanges Tests")
            git("config", "user.email", "tests@example.invalid")
            baseline = repo_dir / "baseline.txt"
            baseline.write_text("baseline\n", encoding="utf-8")
            git("add", "baseline.txt")
            git("commit", "-m", "baseline")

            payload = {
                "ok": True,
                "result": {
                    "project_schema_version": 1,
                    "root_files": [{"name": "schema.js", "singleton": True}],
                    "embedded_documentation": "A" * 4000,
                },
            }
            json_path = repo_dir / "cloud-capabilities.json"
            json_path.write_text(
                __import__("json").dumps(payload, separators=(",", ":")),
                encoding="utf-8",
            )
            git("add", "cloud-capabilities.json")
            git("commit", "-m", "add cloud capabilities")
            commit_hash = git("rev-parse", "HEAD").stdout.strip()

            with patch.object(main, "BASE_DIR", root), patch.object(
                main, "DATA_REPOSITORY_DIR", "data"
            ):
                diff = main._git_notification_diff(
                    "prod", commit_hash, ["cloud-capabilities.json"]
                )

        self.assertIsNotNone(diff)
        self.assertIn("+    \"project_schema_version\": 1,", diff)
        self.assertIn("+    \"root_files\": [", diff)
        self.assertIn("line clipped; original", diff)
        self.assertNotIn("+{\"ok\":true,\"result\"", diff)

    def test_notification_diff_keeps_existing_readable_json_style(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            repo_dir = root / "data"
            repo_dir.mkdir()
            def git(*args):
                return subprocess.run(
                    ["git", *args], cwd=repo_dir, check=True,
                    capture_output=True, text=True,
                )

            git("init")
            git("config", "user.name", "Tchanges Tests")
            git("config", "user.email", "tests@example.invalid")
            (repo_dir / "baseline.txt").write_text("baseline\n", encoding="utf-8")
            git("add", "baseline.txt")
            git("commit", "-m", "baseline")
            json_path = repo_dir / "small.json"
            json_path.write_text('{"ok":true}\n', encoding="utf-8")
            git("add", "small.json")
            git("commit", "-m", "add readable json")
            commit_hash = git("rev-parse", "HEAD").stdout.strip()

            with patch.object(main, "BASE_DIR", root), patch.object(
                main, "DATA_REPOSITORY_DIR", "data"
            ):
                diff = main._git_notification_diff("prod", commit_hash, ["small.json"])

        self.assertIn('+{"ok":true}', diff)
        self.assertNotIn('"ok": true', diff)

    def test_notification_detail_summary_is_named_changes(self):
        blocks = main._rich_notification_blocks(
            title="🆕 New Files",
            new_names=["cloud-capabilities.json"],
            ai_text="New Telegram Cloud schema.",
            diff_text="diff --git a/cloud-capabilities.json b/cloud-capabilities.json",
        )
        details = [block for block in blocks if block["type"] == "details"]
        self.assertEqual(
            [block["summary"] for block in details],
            ["AI Summary", "Changes"],
        )

    def test_diff_compressor_keeps_code_and_reduces_generated_assets(self):
        diff = (
            "diff --git a/source.js.map b/source.js.map\n"
            "+++ b/source.js.map\n+" + ("x" * 10000) + "\n"
            "diff --git a/app.min.js b/app.min.js\n"
            "+++ b/app.min.js\n+" + ("y" * 1200) + "\n"
            "diff --git a/config.py b/config.py\n+++ b/config.py\n+value = 42\n"
        )
        compact = main._compress_diff_for_ai(diff)
        self.assertIn("sourcemap", compact)
        self.assertIn("minified", compact)
        self.assertIn("value = 42", compact)

    def test_diff_compressor_groups_custom_readable_test_variants(self):
        diff = (
            "diff --git a/test/variant-a/config.json b/test/variant-a/config.json\n"
            "--- a/test/variant-a/config.json\n"
            "+++ b/test/variant-a/config.json\n"
            "+{\"feature\": true}\n"
            "diff --git a/test/variant-b/config.json b/test/variant-b/config.json\n"
            "--- a/test/variant-b/config.json\n"
            "+++ b/test/variant-b/config.json\n"
            "+{\"feature\": true}\n"
        )
        compact = main._compress_diff_for_ai(diff)
        self.assertIn("variant-a", compact)
        self.assertIn("variant-b", compact)



    def test_nested_python_list_inside_json_bullets_is_unwrapped(self):
        raw = {
            "bullets": [
                "First change.",
                "['WebGL shader compilation refactoring: removed parallel compilation checks.']",
                "['Touch action changed from none to pan-y.']",
                "['Resource version changed from 502 to 495.']",
            ]
        }
        self.assertEqual(
            main._parse_ai_summary_points(__import__("json").dumps(raw)),
            [
                "First change.",
                "WebGL shader compilation refactoring: removed parallel compilation checks.",
                "Touch action changed from none to pan-y.",
                "Resource version changed from 502 to 495.",
            ],
        )

    def test_summary_point_cleanup_preserves_legitimate_bracketed_text(self):
        self.assertEqual(main._clean_ai_summary_point("['Only one serialized point.']"), "Only one serialized point.")
        self.assertEqual(main._clean_ai_summary_point("Updated the [legacy] option list."), "Updated the [legacy] option list.")
        self.assertEqual(main._clean_ai_summary_point("2. Updated <code>createIcon()</code>."), "Updated <code>createIcon()</code>.")

    def test_rich_markup_supports_markdown_highlight_and_underline_alias(self):
        self.assertEqual(
            main._rich_markup("Value changed to ==pan-y== and <ins>underlined</ins>."),
            [
                "Value changed to ",
                {"type": "marked", "text": "pan-y"},
                " and ",
                {"type": "underline", "text": "underlined"},
                ".",
            ],
        )

    def test_gemini_generation_uses_schema_constrained_json(self):
        config = main._ai_summary_generation_config("gemini-3.8-flash")
        self.assertEqual(config["responseMimeType"], "application/json")
        self.assertEqual(
            config["responseSchema"]["properties"]["bullets"]["items"]["type"],
            "STRING",
        )
        self.assertEqual(config["maxOutputTokens"], 1024)
        self.assertEqual(config["thinkingConfig"]["thinkingLevel"], "low")
        self.assertEqual(
            main._ai_summary_generation_config("gemini-3.5-flash-lite")["thinkingConfig"]["thinkingLevel"],
            "minimal",
        )



    def test_rich_markup_supports_nested_inline_styles(self):
        self.assertEqual(
            main._rich_markup("<b>Nested <i>bold italic</i> text</b>"),
            {
                "type": "bold",
                "text": [
                    "Nested ",
                    {"type": "italic", "text": "bold italic"},
                    " text",
                ],
            },
        )

    def test_rich_markup_supports_links_and_rejects_unsafe_schemes(self):
        self.assertEqual(
            main._rich_markup('<a href="https://example.com/path">docs</a>'),
            {"type": "url", "text": ["docs"], "url": "https://example.com/path"},
        )
        self.assertEqual(
            main._rich_markup('<a href="javascript:alert(1)">unsafe</a>'),
            ["unsafe"],
        )
        self.assertEqual(
            main._rich_markup("[docs](https://example.com/docs)"),
            {"type": "url", "text": ["docs"], "url": "https://example.com/docs"},
        )

    def test_rich_markup_supports_anchors_references_datetime_emoji_and_math(self):
        self.assertEqual(
            main._rich_markup('<a name="section-1"></a>'),
            {"type": "anchor", "name": "section-1"},
        )
        self.assertEqual(
            main._rich_markup('<a href="#section-1">jump</a>'),
            {"type": "anchor_link", "text": ["jump"], "anchor_name": "section-1"},
        )
        self.assertEqual(
            main._rich_markup('<tg-reference name="ref-1">source</tg-reference>'),
            {"type": "reference", "text": ["source"], "name": "ref-1"},
        )
        self.assertEqual(
            main._rich_markup('<tg-time unix="1760000000" format="wDT">date</tg-time>'),
            {
                "type": "date_time",
                "text": ["date"],
                "unix_time": 1760000000,
                "date_time_format": "wDT",
            },
        )
        self.assertEqual(
            main._rich_markup('<tg-emoji emoji-id="123456">👍</tg-emoji>'),
            {
                "type": "custom_emoji",
                "custom_emoji_id": "123456",
                "alternative_text": "👍",
            },
        )
        self.assertEqual(
            main._rich_markup("<tg-math>x^2 + y^2</tg-math>"),
            {"type": "mathematical_expression", "expression": "x^2 + y^2"},
        )

    def test_rich_markup_supports_rich_markdown_inline_aliases(self):
        code = chr(96) + "code" + chr(96)
        self.assertEqual(
            main._rich_markup("**bold** __strong__ _italic_ ~~old~~ ||hidden|| " + code),
            [
                {"type": "bold", "text": "bold"},
                " ",
                {"type": "bold", "text": "strong"},
                " ",
                {"type": "italic", "text": "italic"},
                " ",
                {"type": "strikethrough", "text": "old"},
                " ",
                {"type": "spoiler", "text": "hidden"},
                " ",
                {"type": "code", "text": "code"},
            ],
        )

    def test_rich_text_character_count_includes_custom_emoji_and_math_source(self):
        self.assertEqual(
            main._rich_text_character_count(
                [
                    {"type": "custom_emoji", "custom_emoji_id": "1", "alternative_text": "👍"},
                    {"type": "mathematical_expression", "expression": "x^2"},
                ]
            ),
            4,
        )


if __name__ == "__main__":
    unittest.main()

    def test_fragment_html_dynamic_ton_rate_and_proof_are_normalized(self):
        first = (
            '<script>const state = {"tonRate":0.99050236166832, '
            '"ton_proof":"086fdfaddaaeae204e"};</script>'
        )
        second = (
            '<script>const state = {"tonRate": 0.991234, '
            '"ton_proof":"226110bc6387e52bb9"};</script>'
        )

        normalized_first, changed_first = main.normalize_content(first, True)
        normalized_second, changed_second = main.normalize_content(second, True)

        self.assertTrue(changed_first)
        self.assertTrue(changed_second)
        self.assertEqual(normalized_first, normalized_second)
        self.assertIn('"tonRate":"BotApiNews"', normalized_first)
        self.assertIn('"ton_proof":"BotApiNews"', normalized_first)

    def test_fragment_ton_rate_string_value_is_normalized(self):
        html = '<script>{"tonRate":"0.99050236166832"}</script>'
        normalized, changed = main.normalize_content(html, True)
        self.assertTrue(changed)
        self.assertIn('"tonRate":"BotApiNews"', normalized)
