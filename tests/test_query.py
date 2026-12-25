import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call, patch
from urllib.error import HTTPError

from wox_plugin import (
    ActionContext,
    Context,
    InvokePluginToolHandlerOption,
    PluginInitParams,
    Query,
    QueryElement,
    QueryEnv,
    QueryHint,
    QueryResultRestore,
    QueryType,
    RestoreQueryResultRequest,
    Selection,
    WoxImageType,
    WoxPreviewType,
)

from src.main import WALLPAPER_CATEGORIES, UnsplashAPIError, UnsplashClient, UnsplashPlugin, set_wallpaper_for_platform


ROOT = Path(__file__).resolve().parents[1]
PLUGIN_I18N = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))["I18n"]


class FakeResponse:
    def __init__(self, body, headers=None):
        self.body = body
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, _exc_type, _exc, _tb):
        return False

    def read(self):
        return self.body


class FakeAPI:
    def __init__(self, settings=None, locale="en_US"):
        self.settings = settings or {}
        self.notifications = []
        self.toolbar_messages = []
        self.cleared_toolbar_messages = []
        self.tools = {}
        self.commands = []
        self.changed_queries = []
        self.refreshed_queries = []
        self.translations = dict(PLUGIN_I18N[locale])
        self.cache_folder = ""

    async def get_cache_folder(self, _ctx):
        return self.cache_folder

    async def register_plugin_tool(self, _ctx, option):
        from wox_plugin import RegisterPluginToolResult

        self.tools[option.tool.name] = option
        return RegisterPluginToolResult()

    async def get_setting(self, _ctx, key):
        return self.settings.get(key, "")

    async def notify(self, _ctx, message):
        self.notifications.append(message)

    async def show_toolbar_msg(self, _ctx, msg):
        self.toolbar_messages.append(msg)

    async def clear_toolbar_msg(self, _ctx, toolbar_msg_id):
        self.cleared_toolbar_messages.append(toolbar_msg_id)

    async def on_setting_changed(self, _ctx, _callback):
        return None

    async def register_query_commands(self, _ctx, commands):
        self.commands.extend(commands)

    async def change_query(self, _ctx, query):
        self.changed_queries.append(query)

    async def refresh_query(self, ctx, param):
        self.refreshed_queries.append((ctx, param))

    async def get_translation(self, _ctx, key):
        return self.translations.get(key, key)


class FakeUnsplashClient:
    def __init__(self, photos=None):
        self.photos = photos or []
        self.search_calls = []
        self.topic_calls = []
        self.tracked = []

    async def search_photos(self, **kwargs):
        self.search_calls.append(kwargs)
        return self.photos

    async def topic_photos(self, **kwargs):
        self.topic_calls.append(kwargs)
        return self.photos

    async def track_download(self, access_key, download_location):
        self.tracked.append((access_key, download_location))


class FakeDownloader:
    def __init__(self, output_path):
        self.output_path = output_path
        self.calls = []

    async def download(self, access_key, url, directory, filename):
        self.calls.append((access_key, url, directory, filename))
        return self.output_path


def make_query(search):
    return Query(
        id="query-1",
        type=QueryType.INPUT,
        raw_query=f"unsplash {search}",
        selection=Selection(),
        env=QueryEnv(),
        trigger_keyword="unsplash",
        command="",
        search=search,
    )


def make_command_query(command, search):
    return Query(
        id="query-1",
        type=QueryType.INPUT,
        raw_query=f"unsplash {command} {search}".strip(),
        selection=Selection(),
        env=QueryEnv(),
        trigger_keyword="unsplash",
        command=command,
        search=search,
    )


def sample_photo():
    return {
        "id": "photo-1",
        "description": "A mountain lake",
        "alt_description": "mountain lake under sky",
        "width": 4000,
        "height": 2500,
        "urls": {
            "thumb": "https://images.unsplash.com/thumb.jpg",
            "regular": "https://images.unsplash.com/regular.jpg",
            "full": "https://images.unsplash.com/full.jpg",
        },
        "links": {
            "html": "https://unsplash.com/photos/photo-1",
            "download_location": "https://api.unsplash.com/photos/photo-1/download",
        },
        "user": {
            "name": "Ada Lovelace",
            "links": {"html": "https://unsplash.com/@ada"},
        },
    }


class TestUnsplashPlugin(unittest.IsolatedAsyncioTestCase):
    async def test_featured_refresh_replaces_loading_and_reports_failures(self):
        client = FakeUnsplashClient([sample_photo()])
        plugin = UnsplashPlugin(client=client)
        api = FakeAPI({"access_key": "key"})
        ctx = Context.new()
        await plugin.init(ctx, PluginInitParams(api=api, plugin_directory="."))
        response = await plugin.query(ctx, make_query(""))
        self.assertEqual(response.results[0].title, "Featured wallpapers are loading")
        await plugin.refresh_featured_wallpaper_cache(ctx)
        self.assertEqual(len(api.refreshed_queries), 1)
        self.assertIs(api.refreshed_queries[0][0], ctx)
        response = await plugin.query(ctx, make_query(""))
        self.assertIsNotNone(response.layout.grid_layout)
        client.photos = []
        await plugin.refresh_featured_wallpaper_cache(ctx)
        response = await plugin.query(ctx, make_query(""))
        self.assertEqual(response.results[0].title, "No Unsplash photos found")
        client.topic_photos = AsyncMock(side_effect=UnsplashAPIError(401, "Unauthorized"))
        await plugin.refresh_featured_wallpaper_cache(ctx)
        response = await plugin.query(ctx, make_query(""))
        self.assertIn("invalid", response.results[0].sub_title)
        self.assertIsNone(response.layout.grid_layout)
        self.assertEqual(response.results[0].preview.preview_data, "")
        client.topic_photos = AsyncMock(return_value=[sample_photo()])
        await plugin.refresh_featured_wallpaper_cache(ctx)
        self.assertIsNone(plugin.featured_error)
        response = await plugin.query(ctx, make_query(""))
        self.assertIsNotNone(response.layout.grid_layout)
        await plugin.query(ctx, make_command_query("search", "ocean"))
        count = len(api.refreshed_queries)
        await plugin.refresh_featured_wallpaper_cache(ctx)
        self.assertEqual(len(api.refreshed_queries), count)

    async def test_only_photo_results_use_grid_layout(self):
        client = FakeUnsplashClient([sample_photo()])
        plugin = UnsplashPlugin(client=client)
        api = FakeAPI({"access_key": "key"})
        ctx = Context.new()
        await plugin.init(ctx, PluginInitParams(api=api, plugin_directory="."))
        response = await plugin.query(ctx, make_command_query("search", "ocean"))
        self.assertIsNotNone(response.layout.grid_layout)
        client.photos = []
        for query in (make_command_query("search", "ocean"), make_command_query("search", ""), make_query("su"), make_query("")):
            with self.subTest(query=query.raw_query):
                response = await plugin.query(ctx, query)
                self.assertTrue(response.results[0].title)
                self.assertEqual(response.results[0].preview.preview_data, "")
                self.assertIsNone(response.layout.grid_layout)
                self.assertNotIn("GridLayout", json.loads(response.to_json())["Layout"])
        client.search_photos = AsyncMock(side_effect=UnsplashAPIError(429, "Rate limited"))
        response = await plugin.query(ctx, make_command_query("search", "ocean"))
        self.assertIsNone(response.layout.grid_layout)
        self.assertEqual(response.results[0].preview.preview_data, "")
        api.settings["access_key"] = ""
        response = await plugin.query(ctx, make_query(""))
        self.assertIsNone(response.layout.grid_layout)
        self.assertEqual(response.results[0].preview.preview_data, "")
        api.settings["access_key"] = "key"
        plugin.latest_wallpapers = [sample_photo()]
        response = await plugin.query(ctx, make_query(""))
        self.assertIsNotNone(response.layout.grid_layout)

    async def test_query_hints_and_refinements_preserve_legacy_search(self):
        client = FakeUnsplashClient([sample_photo()])
        plugin = UnsplashPlugin(client=client)
        await plugin.init(Context.new(), PluginInitParams(api=FakeAPI({"access_key": "key"}), plugin_directory="."))
        query = make_command_query("search", "legacy text")
        query.query_hint = QueryHint(elements=[QueryElement(id="keywords", kind="argument", value="  blue sky  ")])
        query.refinements = {"orientation": "portrait", "content_filter": "high"}
        for system, modifier in (("Darwin", "cmd"), ("Windows", "ctrl"), ("Linux", "ctrl")):
            with patch("src.main.platform.system", return_value=system):
                response = await plugin.query(Context.new(), query)
            self.assertEqual(client.search_calls[-1]["query"], "blue sky")
            self.assertEqual(client.search_calls[-1]["orientation"], "portrait")
            self.assertEqual(client.search_calls[-1]["content_filter"], "high")
            self.assertEqual([r.hotkey for r in response.refinements], [f"{modifier}+o", f"{modifier}+h"])
            self.assertEqual(response.layout.grid_layout.columns, 4)
            self.assertEqual(json.loads(response.to_json())["Results"][0]["Id"], "photo-1")
        query.query_hint.elements[0].value = "   "
        calls = len(client.search_calls)
        await plugin.query(Context.new(), query)
        self.assertEqual(len(client.search_calls), calls)
        query.query_hint = None
        query.refinements = {"orientation": "invalid", "content_filter": "invalid"}
        await plugin.query(Context.new(), query)
        self.assertEqual(client.search_calls[-1]["query"], "legacy text")
        self.assertEqual(client.search_calls[-1]["orientation"], "landscape")
        self.assertEqual(client.search_calls[-1]["content_filter"], "low")

    async def test_tools_share_search_and_wallpaper_operations_without_launcher_ui(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            client = FakeUnsplashClient([sample_photo()])
            client.get_photo = AsyncMock(return_value=sample_photo())
            downloader = FakeDownloader(Path(temp_dir) / "photo-1.jpg")
            wallpaper = Mock()
            api = FakeAPI({"access_key": "key", "download_dir": temp_dir})
            plugin = UnsplashPlugin(client=client, downloader=downloader, wallpaper_setter=wallpaper)
            ctx = Context.new()
            await plugin.init(ctx, PluginInitParams(api=api, plugin_directory="."))
            self.assertEqual(set(api.tools), {"search_photos", "set_wallpaper"})
            search = api.tools["search_photos"]
            result = await search.handler(ctx, InvokePluginToolHandlerOption(arguments={"query": "ocean", "per_page": 3}))
            self.assertEqual(result.output["photos"][0]["id"], "photo-1")
            self.assertEqual(client.search_calls[-1]["per_page"], 3)
            self.assertTrue(search.tool.annotations.read_only)
            tool = api.tools["set_wallpaper"]
            result = await tool.handler(ctx, InvokePluginToolHandlerOption(arguments={"photo_id": "photo-1"}))
            self.assertIsNone(result.error)
            self.assertEqual(result.output, {"path": str(downloader.output_path)})
            client.get_photo.assert_awaited_once_with("key", "photo-1")
            self.assertEqual(client.tracked, [("key", sample_photo()["links"]["download_location"])])
            wallpaper.assert_called_once_with(downloader.output_path)
            self.assertFalse(tool.tool.annotations.read_only)
            self.assertEqual(api.notifications + api.toolbar_messages + api.changed_queries, [])
            for photo_id in ("", "../outside", "a/b"):
                result = await tool.handler(ctx, InvokePluginToolHandlerOption(arguments={"photo_id": photo_id}))
                self.assertEqual(result.error.code, "EXECUTION_FAILED")
            self.assertEqual(client.get_photo.await_count, 1)
            for arguments in ({"query": " "}, {"query": "ocean"}):
                api.settings["access_key"] = ""
                result = await search.handler(ctx, InvokePluginToolHandlerOption(arguments=arguments))
                self.assertIsNone(result.output)
                self.assertEqual(result.error.code, "EXECUTION_FAILED")
            api.settings["access_key"] = "key"
            client.search_photos = AsyncMock(side_effect=UnsplashAPIError(429, "Rate limited"))
            result = await search.handler(ctx, InvokePluginToolHandlerOption(arguments={"query": "ocean"}))
            self.assertEqual(result.error.message, "Rate limited")
            wallpaper.side_effect = RuntimeError("Wallpaper failed")
            result = await tool.handler(ctx, InvokePluginToolHandlerOption(arguments={"photo_id": "photo-1"}))
            self.assertIsNone(result.output)
            self.assertEqual(result.error.message, "Wallpaper failed")

    async def test_init_does_not_register_visible_query_commands(self):
        plugin = UnsplashPlugin(client=FakeUnsplashClient())
        api = FakeAPI()

        await plugin.init(Context.new(), PluginInitParams(api=api, plugin_directory="."))

        self.assertEqual(api.commands, [])

    async def test_empty_query_without_access_key_still_guides_user_to_configure_key(self):
        plugin = UnsplashPlugin(client=FakeUnsplashClient())
        api = FakeAPI()
        await plugin.init(Context.new(), PluginInitParams(api=api, plugin_directory="."))

        results = (await plugin.query(Context.new(), make_query(""))).results

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].title, "i18n:result_access_key_title")
        self.assertEqual(results[0].sub_title, "i18n:result_access_key_subtitle")

    async def test_default_query_with_access_key_uses_cached_featured_wallpaper_groups(self):
        latest_photo = sample_photo()
        latest_photo["id"] = "latest-photo"
        popular_photo = sample_photo()
        popular_photo["id"] = "popular-photo"
        client = FakeUnsplashClient()
        client.topic_photos = AsyncMock(side_effect=[[latest_photo], [popular_photo]])
        plugin = UnsplashPlugin(client=client, start_background_refresh=False)
        api = FakeAPI({"access_key": "abc123"})
        await plugin.init(Context.new(), PluginInitParams(api=api, plugin_directory="."))
        await plugin.refresh_featured_wallpaper_cache(Context.new())

        results = (await plugin.query(Context.new(), make_query(""))).results

        self.assertEqual([result.id for result in results], ["latest-photo", "popular-photo"])
        self.assertEqual(results[0].group, "i18n:group_latest_wallpapers")
        self.assertEqual(results[1].group, "i18n:group_popular_wallpapers")
        self.assertGreater(results[0].group_score, results[1].group_score)
        self.assertEqual(client.search_calls, [])
        client.topic_photos.assert_has_awaits(
            [
                call(
                    access_key="abc123",
                    topic="wallpapers",
                    per_page=12,
                    orientation="landscape",
                    order_by="latest",
                ),
                call(
                    access_key="abc123",
                    topic="wallpapers",
                    per_page=12,
                    orientation="landscape",
                    order_by="popular",
                ),
            ]
        )

    async def test_default_query_with_empty_cache_does_not_call_unsplash(self):
        client = FakeUnsplashClient([sample_photo()])
        plugin = UnsplashPlugin(client=client, start_background_refresh=False)
        api = FakeAPI({"access_key": "abc123"})
        await plugin.init(Context.new(), PluginInitParams(api=api, plugin_directory="."))

        results = (await plugin.query(Context.new(), make_query(""))).results

        self.assertEqual(client.search_calls, [])
        self.assertEqual(client.topic_calls, [])
        self.assertEqual(results[0].title, "Featured wallpapers are loading")

    async def test_home_restart_uses_compact_metadata_for_all_groups_before_any_network(self):
        with tempfile.TemporaryDirectory() as directory, patch("src.main.time", return_value=1000) as clock:
            ctx = Context.new()
            api = FakeAPI({"access_key": "private-key", "results_per_page": "6"})
            api.cache_folder = directory
            params = PluginInitParams(api=api, plugin_directory=".")
            photo = sample_photo()
            photo["description"] = None
            photo["user"]["bio"] = photo["user"]["links"]["followers"] = "unused"
            photo["urls"]["raw"] = photo["links"]["likes"] = "unused"
            client = FakeUnsplashClient([dict(photo, id="category")])
            client.topic_photos = AsyncMock(
                side_effect=[[dict(photo, id=f"{order}-{i}") for i in range(6)] for order in ("latest", "popular")]
            )
            plugin = UnsplashPlugin(client=client)
            await plugin.init(ctx, params)
            await plugin.refresh_featured_wallpaper_cache(ctx)
            await plugin.refresh_category_wallpaper_cache(ctx)
            files = list(Path(directory).glob("*.json"))
            for path in files:
                raw = path.read_text(encoding="utf-8")
                self.assertNotIn("private-key", raw)
                self.assertNotIn("unused", raw)
                self.assertNotIn("alt_description", raw)

            clock.return_value += 1799
            client = FakeUnsplashClient()
            restarted = UnsplashPlugin(client=client, start_background_refresh=True)
            await restarted.init(ctx, params)
            home = await restarted.query(ctx, make_query(""))
            expected = [f"{order}-{i}" for order in ("latest", "popular") for i in range(4)]
            self.assertEqual([r.id for r in home.results], expected + ["category"])
            for order in ("latest", "popular"):
                query = make_query("")
                query.refinements = {"category": order}
                results = (await restarted.query(ctx, query)).results
                self.assertEqual([r.id for r in results], [f"{order}-{i}" for i in range(6)])
                result = results[0]
                self.assertEqual(result.title, photo["alt_description"])
                self.assertIn(photo["user"]["name"], result.sub_title)
                self.assertEqual(result.icon.image_data, photo["urls"]["thumb"])
                self.assertEqual(result.preview.preview_data, "url:" + photo["urls"]["regular"])
                self.assertEqual(result.actions[0].context_data["full_url"], photo["urls"]["full"])
                self.assertEqual(result.actions[0].context_data["download_location"], photo["links"]["download_location"])
                self.assertEqual(result.actions[1].context_data["photographer_url"], photo["user"]["links"]["html"])
                self.assertEqual(result.actions[1].context_data["photo_url"], photo["links"]["html"])
            await asyncio.sleep(0)
            self.assertFalse(client.search_calls or client.topic_calls)

    async def test_stale_home_renders_immediately_and_shares_one_refresh_across_queries(self):
        with tempfile.TemporaryDirectory() as directory, patch("src.main.time", return_value=1000) as clock:
            ctx = Context.new()
            api = FakeAPI({"access_key": "key"})
            api.cache_folder = directory
            params = PluginInitParams(api=api, plugin_directory=".")
            client = FakeUnsplashClient([dict(sample_photo(), id="old-topic")])
            seed = UnsplashPlugin(client=client)
            await seed.init(ctx, params)
            await seed.refresh_featured_wallpaper_cache(ctx)
            client.photos = [dict(sample_photo(), id="old-category")]
            await seed.refresh_category_wallpaper_cache(ctx)
            clock.return_value += 6 * 3600 + 1
            started, release = asyncio.Event(), asyncio.Event()

            async def fetch(**kwargs):
                started.set()
                await release.wait()
                return [dict(sample_photo(), id=kwargs["order_by"])]

            client = FakeUnsplashClient([dict(sample_photo(), id="new-category")])
            client.topic_photos = AsyncMock(side_effect=fetch)
            plugin = UnsplashPlugin(client=client, start_background_refresh=True)
            await plugin.init(ctx, params)
            for _ in range(2):
                home = await asyncio.wait_for(plugin.query(ctx, make_query("")), timeout=1)
                self.assertEqual([r.id for r in home.results], ["old-topic", "old-category"])
            await asyncio.wait_for(started.wait(), timeout=1)
            release.set()
            await asyncio.gather(plugin.featured_refresh_task, plugin.category_refresh_task)
            self.assertTrue(api.refreshed_queries[-1][1].preserve_selected_index)
            restarted = UnsplashPlugin(client=client, start_background_refresh=True)
            await restarted.init(ctx, params)
            for instance in (plugin, restarted):
                home = await instance.query(ctx, make_query(""))
                self.assertEqual([r.id for r in home.results], ["latest", "popular", "new-category"])
            await asyncio.sleep(0)
            self.assertEqual(client.topic_photos.await_count, 2)
            self.assertEqual(len(client.search_calls), len(WALLPAPER_CATEGORIES))

    async def test_expired_topic_failure_preserves_disk_copy_and_does_not_loop(self):
        with tempfile.TemporaryDirectory() as directory, patch("src.main.time", return_value=1000) as clock:
            ctx = Context.new()
            api = FakeAPI({"access_key": "key"})
            api.cache_folder = directory
            params = PluginInitParams(api=api, plugin_directory=".")
            client = FakeUnsplashClient([sample_photo()])
            plugin = UnsplashPlugin(client=client)
            await plugin.init(ctx, params)
            await plugin.refresh_featured_wallpaper_cache(ctx)
            clock.return_value += 1801
            client.topic_photos = AsyncMock(side_effect=UnsplashAPIError(429, "Limit"))
            plugin = UnsplashPlugin(client=client, start_background_refresh=True)
            await plugin.init(ctx, params)
            query = make_query("")
            query.refinements = {"category": "popular"}
            self.assertEqual((await plugin.query(ctx, query)).results[0].id, "photo-1")
            await plugin.featured_refresh_task
            self.assertEqual((await plugin.query(ctx, query)).results[0].id, "photo-1")
            await asyncio.sleep(0)
            self.assertEqual(client.topic_photos.await_count, 1)
            self.assertFalse(client.search_calls)
            restarted = UnsplashPlugin(client=client)
            await restarted.init(ctx, params)
            self.assertEqual((await restarted.query(ctx, query)).results[0].id, "photo-1")

    async def test_legacy_categories_show_before_topics_and_keep_original_age(self):
        with tempfile.TemporaryDirectory() as directory:
            ctx = Context.new()
            api = FakeAPI({"access_key": "key"})
            api.cache_folder = directory
            path = Path(directory) / "categories-landscape-low-12.json"
            photo = sample_photo()
            photo["user"]["bio"] = "unused"
            path.write_text(json.dumps({"expires": 10**10, "groups": {"ocean": [photo]}}), encoding="utf-8")
            created = path.stat().st_mtime
            client = FakeUnsplashClient([dict(sample_photo(), id="topic")])
            plugin = UnsplashPlugin(client=client, start_background_refresh=True)
            with patch("src.main.time", return_value=created + 6 * 3600 - 100) as clock:
                await plugin.init(ctx, PluginInitParams(api=api, plugin_directory="."))
                home = await plugin.query(ctx, make_query(""))
                self.assertEqual([r.id for r in home.results], ["photo-1"])
                self.assertNotIn("unused", path.read_text(encoding="utf-8"))
                await plugin.featured_refresh_task
                self.assertFalse(client.search_calls)
                clock.return_value += 101
                home = await plugin.query(ctx, make_query(""))
                self.assertEqual([r.id for r in home.results], ["topic", "photo-1"])
                await plugin.category_refresh_task
                self.assertEqual(len(client.search_calls), len(WALLPAPER_CATEGORIES))
                self.assertEqual(len(client.topic_calls), 2)

    async def test_topics_expire_after_half_an_hour_but_home_categories_last_six_hours(self):
        with tempfile.TemporaryDirectory() as directory, patch("src.main.time", return_value=1000) as clock:
            ctx = Context.new()
            api = FakeAPI({"access_key": "key"})
            api.cache_folder = directory
            params = PluginInitParams(api=api, plugin_directory=".")
            client = FakeUnsplashClient([sample_photo()])
            for elapsed, expected_topics, expected_categories in (
                (0, 2, 20),
                (1799, 2, 20),
                (1800, 4, 20),
                (21599, 6, 20),
                (21600, 6, 40),
            ):
                clock.return_value = 1000 + elapsed
                plugin = UnsplashPlugin(client=client, start_background_refresh=True)
                await plugin.init(ctx, params)
                await plugin.query(ctx, make_query(""))
                for task in (plugin.featured_refresh_task, plugin.category_refresh_task):
                    if task:
                        await task
                self.assertEqual(len(client.topic_calls), expected_topics)
                self.assertEqual(len(client.search_calls), expected_categories)

    async def test_low_quota_pauses_previews_across_restart_but_allows_manual_search_and_resume(self):
        def response(remaining):
            body = json.dumps({"results": [sample_photo()]}).encode()
            return FakeResponse(body, {"x-ratelimit-remaining": str(remaining)})

        with tempfile.TemporaryDirectory() as directory:
            ctx = Context.new()
            api = FakeAPI({"access_key": "key"})
            api.cache_folder = directory
            params = PluginInitParams(api=api, plugin_directory=".")
            topic = FakeResponse(json.dumps([sample_photo()]).encode(), {"X-Ratelimit-Remaining": "14"})
            opener = Mock(side_effect=[topic, topic, response(10), response(13), response(12), response(11)] + [response(9)] * 20)
            plugin = UnsplashPlugin(client=UnsplashClient(opener), start_background_refresh=True)
            await plugin.init(ctx, params)
            await plugin.query(ctx, make_query(""))
            await plugin.category_refresh_task
            self.assertEqual(opener.call_count, 6)
            self.assertEqual(len(plugin.category_wallpapers), 4)

            opener = Mock(return_value=response(9))
            restarted = UnsplashPlugin(client=UnsplashClient(opener))
            await restarted.init(ctx, params)
            await restarted.refresh_category_wallpaper_cache(ctx)
            opener.assert_not_called()
            search = await restarted.query(ctx, make_command_query("search", "beach"))
            self.assertEqual(search.results[0].id, "photo-1")
            await restarted.refresh_category_wallpaper_cache(ctx)
            self.assertEqual(opener.call_count, 1)
            opener.return_value = response(49)
            query = make_query("")
            query.refinements = {"category": "ocean"}
            self.assertEqual((await restarted.query(ctx, query)).results[0].id, "photo-1")
            await restarted.refresh_category_wallpaper_cache(ctx)
            self.assertEqual(opener.call_count, 1 + 1 + 16)
            self.assertEqual(len(restarted.category_wallpapers), 20)

    async def test_low_topic_balance_keeps_stale_previews_and_never_starts_first_batch(self):
        with tempfile.TemporaryDirectory() as directory, patch("src.main.time", return_value=1000) as clock:
            ctx = Context.new()
            api = FakeAPI({"access_key": "key"})
            api.cache_folder = directory
            params = PluginInitParams(api=api, plugin_directory=".")
            seed = UnsplashPlugin(client=FakeUnsplashClient([sample_photo()]))
            await seed.init(ctx, params)
            await seed.refresh_category_wallpaper_cache(ctx)
            clock.return_value += 21601
            topic = FakeResponse(json.dumps([dict(sample_photo(), id="topic")]).encode(), {"X-RateLimit-Remaining": "13"})
            opener = Mock(return_value=topic)
            plugin = UnsplashPlugin(client=UnsplashClient(opener), start_background_refresh=True)
            await plugin.init(ctx, params)
            home = await plugin.query(ctx, make_query(""))
            self.assertEqual([r.id for r in home.results], ["photo-1"])
            await plugin.category_refresh_task
            self.assertEqual(opener.call_count, 2)
            self.assertEqual(len(plugin.category_wallpapers), 20)

    async def test_missing_or_corrupt_cache_loads_on_demand_and_respects_changed_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            ctx = Context.new()
            api = FakeAPI({"access_key": "key"})
            api.cache_folder = directory
            client = FakeUnsplashClient([sample_photo()])
            params = PluginInitParams(api=api, plugin_directory=".")
            plugin = UnsplashPlugin(client=client, start_background_refresh=True)
            (Path(directory) / "topics-landscape-12.json").write_text("{", encoding="utf-8")
            await plugin.init(ctx, params)
            await plugin.query(ctx, make_command_query("search", "river"))
            self.assertFalse(client.topic_calls)
            self.assertEqual(len(client.search_calls), 1)
            query = make_query("")
            query.refinements = {"category": "latest"}
            self.assertEqual((await plugin.query(ctx, query)).results[0].title, "Featured wallpapers are loading")
            await plugin.featured_refresh_task
            self.assertEqual((await plugin.query(ctx, query)).results[0].id, "photo-1")
            for key, value in (("orientation", "portrait"), ("results_per_page", "25")):
                api.settings[key] = value
                await plugin._on_setting_changed(ctx, key, value)
                client.photos = [dict(sample_photo(), id=value)]
                self.assertEqual((await plugin.query(ctx, query)).results[0].title, "Featured wallpapers are loading")
                await plugin.featured_refresh_task
                self.assertEqual((await plugin.query(ctx, query)).results[0].id, value)
            self.assertEqual(client.topic_calls[-1]["orientation"], "portrait")
            self.assertEqual(client.topic_calls[-1]["per_page"], 25)
            self.assertEqual(len(client.search_calls), 1)

    async def test_home_shows_one_unique_row_per_group_and_can_expand_topics(self):
        def photos(prefix):
            return [dict(sample_photo(), id=f"{prefix}-{i}") for i in range(6)]

        client = FakeUnsplashClient()
        plugin = UnsplashPlugin(client=client)
        ctx = Context.new()
        await plugin.init(ctx, PluginInitParams(api=FakeAPI({"access_key": "key"}), plugin_directory="."))
        plugin.latest_wallpapers = photos("latest")
        plugin.popular_wallpapers = photos("popular")
        plugin.category_wallpapers = {name: [plugin.latest_wallpapers[0], *photos(name)] for name in reversed(WALLPAPER_CATEGORIES)}
        query = make_query("")
        response = await plugin.query(ctx, query)
        expected = ["i18n:group_latest_wallpapers", "i18n:group_popular_wallpapers", *(f"i18n:category_{k}" for k in WALLPAPER_CATEGORIES)]
        self.assertEqual([result.group for result in response.results], [group for group in expected for _ in range(4)])
        self.assertEqual(len({r.id for r in response.results}), 4 * len(expected))
        scores = [r.group_score for r in response.results[::4]]
        self.assertEqual(scores, sorted(set(scores), reverse=True))
        self.assertEqual(response.layout.grid_layout.columns, 4)
        self.assertTrue(all(r.actions[0].context_data["id"] == r.id for r in response.results))
        for topic in ("latest", "popular"):
            query.refinements = {"category": topic}
            response = await plugin.query(ctx, query)
            self.assertEqual([r.id for r in response.results], [f"{topic}-{i}" for i in range(6)])
        self.assertFalse(client.search_calls or client.topic_calls)

    async def test_home_refresh_is_shared_reuses_filters_and_survives_host_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            api = FakeAPI({"access_key": "private-key", "orientation": "portrait", "content_filter": "high", "results_per_page": "9"})
            api.cache_folder = directory
            ctx = Context.new()
            client = FakeUnsplashClient()
            started, release = asyncio.Event(), asyncio.Event()

            async def search(**kwargs):
                started.set()
                await release.wait()
                return [dict(sample_photo(), id=kwargs["query"].replace(" ", "-"))]

            client.search_photos = AsyncMock(side_effect=search)
            client.topic_photos = AsyncMock(side_effect=[[sample_photo()], []])
            plugin = UnsplashPlugin(client=client)
            await plugin.init(ctx, PluginInitParams(api=api, plugin_directory="."))
            await plugin.refresh_featured_wallpaper_cache(ctx)
            plugin.start_background_refresh = True
            home = await plugin.query(ctx, make_query(""))
            self.assertEqual(len(home.results), 1)
            await asyncio.wait_for(started.wait(), timeout=1)
            task = plugin.category_refresh_task
            await plugin.query(ctx, make_query(""))
            self.assertIs(plugin.category_refresh_task, task)
            release.set()
            await task
            self.assertTrue(api.refreshed_queries[0][1].preserve_selected_index)
            self.assertEqual(client.search_photos.await_count, len(WALLPAPER_CATEGORIES))
            for invocation in client.search_photos.await_args_list:
                self.assertEqual(invocation.kwargs["orientation"], "portrait")
                self.assertEqual(invocation.kwargs["content_filter"], "high")
                self.assertEqual(invocation.kwargs["per_page"], 9)
            home = await plugin.query(ctx, make_query(""))
            self.assertEqual(len(home.results), 1 + len(WALLPAPER_CATEGORIES))
            query = make_query("")
            query.refinements = {"category": "ocean"}
            await plugin.query(ctx, query)
            self.assertEqual(client.search_photos.await_count, len(WALLPAPER_CATEGORIES))
            cache = next(Path(directory).glob("categories-*.json"))
            self.assertNotIn("private-key", cache.read_text(encoding="utf-8"))

            restarted = UnsplashPlugin(client=client)
            await restarted.init(ctx, PluginInitParams(api=api, plugin_directory="."))
            await restarted.refresh_category_wallpaper_cache(ctx)
            self.assertEqual(client.search_photos.await_count, len(WALLPAPER_CATEGORIES))
            restored = await restarted.query(ctx, make_query(""))
            self.assertEqual([r.id for r in restored.results], [r.id for r in home.results])
            self.assertEqual(restored.results[0].actions[0].context_data["full_url"], sample_photo()["urls"]["full"])

    async def test_home_skips_failed_categories_and_stops_new_batches_on_rate_limit(self):
        api = FakeAPI({"access_key": "key"})
        client = FakeUnsplashClient()
        client.search_photos = AsyncMock(
            side_effect=[UnsplashAPIError(503, "Unavailable"), [], [sample_photo()], UnsplashAPIError(429, "Limit")]
        )
        plugin = UnsplashPlugin(client=client)
        ctx = Context.new()
        await plugin.init(ctx, PluginInitParams(api=api, plugin_directory="."))
        plugin.latest_wallpapers = [dict(sample_photo(), id="latest")]
        await plugin.refresh_category_wallpaper_cache(ctx)
        self.assertEqual(client.search_photos.await_count, 4)
        home = await plugin.query(ctx, make_query(""))
        self.assertEqual([r.id for r in home.results], ["latest", "photo-1"])
        self.assertEqual(home.results[1].group, "i18n:category_ocean")

    async def test_new_content_filter_does_not_reuse_previous_home_previews(self):
        with tempfile.TemporaryDirectory() as directory:
            ctx = Context.new()
            api = FakeAPI({"access_key": "key"})
            api.cache_folder = directory
            client = FakeUnsplashClient([sample_photo()])
            plugin = UnsplashPlugin(client=client)
            await plugin.init(ctx, PluginInitParams(api=api, plugin_directory="."))
            await plugin.refresh_category_wallpaper_cache(ctx)
            api.settings["content_filter"] = "high"
            await plugin._on_setting_changed(ctx, "content_filter", "high")
            self.assertFalse(plugin.category_wallpapers)
            client.photos = [dict(sample_photo(), id="filtered")]
            await plugin.refresh_category_wallpaper_cache(ctx)
            home = await plugin.query(ctx, make_query(""))
            self.assertEqual([r.id for r in home.results], ["filtered"])
            self.assertEqual(client.search_calls[-1]["content_filter"], "high")

    async def test_home_category_picker_is_localized_and_supports_individual_categories(self):
        client = FakeUnsplashClient([sample_photo()])
        plugin = UnsplashPlugin(client=client)
        ctx = Context.new()
        settings = {"access_key": "key", "results_per_page": "8", "orientation": "portrait", "content_filter": "high"}
        await plugin.init(ctx, PluginInitParams(api=FakeAPI(settings, locale="zh_CN"), plugin_directory="."))
        plugin.latest_wallpapers = [dict(sample_photo(), id="latest")]
        query = make_query("")
        with patch("src.main.platform.system", return_value="Darwin"):
            response = await plugin.query(ctx, query)
        picker = json.loads(response.to_json())["Refinements"][0]
        self.assertEqual(picker["Id"], "category")
        self.assertEqual(picker["Title"], "壁纸分类")
        self.assertEqual(picker["Type"], "singleSelect")
        self.assertEqual(picker["Hotkey"], "cmd+shift+t")
        self.assertEqual(picker["DefaultValue"], ["featured"])
        titles = {option["Value"]: option["Title"] for option in picker["Options"]}
        self.assertEqual(titles["featured"], "全部分类")
        self.assertEqual(titles["ocean"], "海洋")
        self.assertEqual(titles["minimalist"], "极简")
        self.assertEqual(len(titles), len(picker["Options"]))
        for value, title in titles.items():
            self.assertEqual(title, PLUGIN_I18N["zh_CN"][f"category_{value}"])
        self.assertEqual(client.search_calls, [])

        query.refinements = {"category": "ocean"}
        response = await plugin.query(ctx, query)
        self.assertEqual(len(client.search_calls), 1)
        self.assertIn("ocean", client.search_calls[0]["query"])
        self.assertEqual(client.search_calls[0]["orientation"], "portrait")
        self.assertEqual(client.search_calls[0]["content_filter"], "high")
        self.assertEqual(client.search_calls[0]["per_page"], 8)
        self.assertEqual(response.results[0].group, "i18n:category_ocean")
        self.assertEqual(response.results[0].actions[0].name, "i18n:action_set_wallpaper")
        self.assertEqual(response.layout.grid_layout.columns, 4)
        self.assertEqual([r.id for r in response.refinements], ["category", "orientation", "content_filter"])
        await plugin.refresh_featured_wallpaper_cache(ctx)
        self.assertEqual(plugin.api.refreshed_queries, [])

        for value in ("featured", "unknown"):
            query.refinements = {"category": value}
            response = await plugin.query(ctx, query)
            self.assertEqual(response.results[0].group, "i18n:group_latest_wallpapers")
        self.assertEqual(len(client.search_calls), 1)

    async def test_category_cache_respects_filters_expiry_and_settings(self):
        client = FakeUnsplashClient([sample_photo()])
        plugin = UnsplashPlugin(client=client)
        ctx = Context.new()
        api = FakeAPI({"access_key": "key"})
        await plugin.init(ctx, PluginInitParams(api=api, plugin_directory="."))
        query = make_query("")
        query.refinements = {"category": "mountains"}
        with patch("src.main.monotonic", return_value=100) as clock:
            await plugin.query(ctx, query)
            await plugin.query(ctx, query)
            self.assertEqual(len(client.search_calls), 1)
            query.refinements.update(orientation="portrait", content_filter="high")
            await plugin.query(ctx, query)
            self.assertEqual(client.search_calls[-1]["orientation"], "portrait")
            self.assertEqual(client.search_calls[-1]["content_filter"], "high")
            clock.return_value += 1801
            await plugin.query(ctx, query)
            self.assertEqual(len(client.search_calls), 3)
            api.settings["access_key"] = "new-key"
            await plugin._on_setting_changed(ctx, "access_key", "new-key")
            await plugin.query(ctx, query)
            self.assertEqual(client.search_calls[-1]["access_key"], "new-key")
        self.assertEqual(client.topic_calls, [])

    async def test_category_failures_keep_picker_and_do_not_affect_search(self):
        client = FakeUnsplashClient()
        client.search_photos = AsyncMock(side_effect=[UnsplashAPIError(429, "Rate limited"), [], [sample_photo()]])
        plugin = UnsplashPlugin(client=client)
        ctx = Context.new()
        await plugin.init(ctx, PluginInitParams(api=FakeAPI({"access_key": "key"}), plugin_directory="."))
        query = make_query("")
        query.refinements = {"category": "abstract"}
        with patch("src.main.platform.system", return_value="Linux"):
            response = await plugin.query(ctx, query)
        self.assertIn("rate limit", response.results[0].sub_title)
        self.assertEqual(response.refinements[0].hotkey, "ctrl+shift+t")
        response = await plugin.query(ctx, query)
        self.assertIn("Abstract", response.results[0].sub_title)
        self.assertIsNone(response.layout.grid_layout)
        self.assertEqual(response.refinements[0].id, "category")
        search = make_command_query("search", "custom keywords")
        search.refinements = query.refinements
        response = await plugin.query(ctx, search)
        self.assertEqual(client.search_photos.await_args.kwargs["query"], "custom keywords")
        self.assertEqual(response.results[0].group, "")
        self.assertEqual([r.id for r in response.refinements], ["orientation", "content_filter"])

    async def test_refresh_featured_wallpaper_cache_uses_latest_and_popular_wallpapers_topics(self):
        client = FakeUnsplashClient([sample_photo()])
        plugin = UnsplashPlugin(client=client, start_background_refresh=False)
        api = FakeAPI({"access_key": "abc123", "results_per_page": "8", "orientation": "landscape"})
        await plugin.init(Context.new(), PluginInitParams(api=api, plugin_directory="."))

        await plugin.refresh_featured_wallpaper_cache(Context.new())

        self.assertEqual(
            client.topic_calls,
            [
                {
                    "access_key": "abc123",
                    "topic": "wallpapers",
                    "per_page": 8,
                    "orientation": "landscape",
                    "order_by": "latest",
                },
                {
                    "access_key": "abc123",
                    "topic": "wallpapers",
                    "per_page": 8,
                    "orientation": "landscape",
                    "order_by": "popular",
                },
            ],
        )

    async def test_missing_access_key_guides_user_to_unsplash_developers(self):
        plugin = UnsplashPlugin(client=FakeUnsplashClient())
        api = FakeAPI()
        await plugin.init(Context.new(), PluginInitParams(api=api, plugin_directory="."))

        results = (await plugin.query(Context.new(), make_command_query("search", "forest"))).results

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].title, "i18n:result_access_key_title")
        self.assertEqual(results[0].sub_title, "i18n:result_access_key_subtitle")
        self.assertEqual(results[0].preview.preview_data, "")

    async def test_search_request_settings_are_passed_to_unsplash_client(self):
        client = FakeUnsplashClient([sample_photo()])
        plugin = UnsplashPlugin(client=client)
        api = FakeAPI(
            {
                "access_key": "abc123",
                "results_per_page": "8",
                "orientation": "landscape",
                "content_filter": "high",
            }
        )
        await plugin.init(Context.new(), PluginInitParams(api=api, plugin_directory="."))

        await plugin.query(Context.new(), make_command_query("search", "ocean"))

        self.assertEqual(
            client.search_calls,
            [
                {
                    "access_key": "abc123",
                    "query": "ocean",
                    "per_page": 8,
                    "orientation": "landscape",
                    "content_filter": "high",
                }
            ],
        )

    async def test_photo_maps_to_result_with_attribution_preview_and_actions(self):
        plugin = UnsplashPlugin(client=FakeUnsplashClient([sample_photo()]))
        api = FakeAPI({"access_key": "abc123", "results_per_page": "12"})
        await plugin.init(Context.new(), PluginInitParams(api=api, plugin_directory="."))

        results = (await plugin.query(Context.new(), make_command_query("search", "mountains"))).results

        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertEqual(result.id, "photo-1")
        self.assertEqual(result.identity_key, "photo-1")
        self.assertEqual(result.restore, QueryResultRestore(data={"id": "photo-1"}))
        self.assertEqual(result.icon.image_type, WoxImageType.URL)
        self.assertEqual(result.icon.image_data, "https://images.unsplash.com/thumb.jpg")
        self.assertIn("Photo by Ada Lovelace on Unsplash", result.sub_title)
        self.assertEqual(result.preview.preview_type, WoxPreviewType.IMAGE)
        self.assertEqual(result.preview.preview_data, "url:https://images.unsplash.com/regular.jpg")
        self.assertEqual([action.name for action in result.actions], ["i18n:action_set_wallpaper", "i18n:action_open_unsplash"])
        self.assertTrue(result.actions[0].is_default)
        self.assertTrue(result.actions[0].prevent_hide_after_action)

    async def test_api_errors_return_specific_user_messages(self):
        for status, expected in ((401, "invalid"), (403, "permission"), (429, "rate limit")):
            client = FakeUnsplashClient()
            client.search_photos = Mock(side_effect=UnsplashAPIError(status, "api error"))
            plugin = UnsplashPlugin(client=client)
            api = FakeAPI({"access_key": "bad-key"})
            await plugin.init(Context.new(), PluginInitParams(api=api, plugin_directory="."))

            results = (await plugin.query(Context.new(), make_command_query("search", "city"))).results

            self.assertIn(expected, results[0].sub_title.lower())

    async def test_search_empty_results_uses_chinese_translations(self):
        plugin = UnsplashPlugin(client=FakeUnsplashClient([]))
        api = FakeAPI({"access_key": "abc123"}, locale="zh_CN")
        await plugin.init(Context.new(), PluginInitParams(api=api, plugin_directory="."))

        results = (await plugin.query(Context.new(), make_command_query("search", "海边"))).results

        self.assertEqual(results[0].title, "未找到 Unsplash 图片")
        self.assertEqual(results[0].sub_title, "没有找到“海边”的相关结果。")

    async def test_plain_text_after_trigger_does_not_search(self):
        client = FakeUnsplashClient([sample_photo()])
        plugin = UnsplashPlugin(client=client)
        api = FakeAPI({"access_key": "abc123"})
        await plugin.init(Context.new(), PluginInitParams(api=api, plugin_directory="."))

        results = (await plugin.query(Context.new(), make_query("ocean"))).results

        self.assertEqual(client.search_calls, [])
        self.assertEqual(results[0].sub_title, "Type unsplash search ocean to search Unsplash wallpapers.")

    async def test_set_wallpaper_action_tracks_download_before_downloading(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = Path(temp_dir) / "photo-1.jpg"
            output_path.write_bytes(b"jpg")
            client = FakeUnsplashClient()
            downloader = FakeDownloader(output_path)
            wallpaper = Mock()
            plugin = UnsplashPlugin(client=client, downloader=downloader, wallpaper_setter=wallpaper)
            api = FakeAPI({"access_key": "abc123", "download_dir": temp_dir})
            await plugin.init(Context.new(), PluginInitParams(api=api, plugin_directory="."))

            await plugin.set_wallpaper(
                Context.new(),
                ActionContext(
                    result_id="photo-1",
                    result_action_id="set-wallpaper",
                    context_data={
                        "id": "photo-1",
                        "full_url": "https://images.unsplash.com/full.jpg",
                        "download_location": "https://api.unsplash.com/photos/photo-1/download",
                    },
                ),
            )

            self.assertEqual(client.tracked, [("abc123", "https://api.unsplash.com/photos/photo-1/download")])
            self.assertEqual(downloader.calls[0][1], "https://images.unsplash.com/full.jpg")
            wallpaper.assert_called_once_with(output_path)
            self.assertIn("Wallpaper updated", api.notifications[-1])
            self.assertEqual([message.id for message in api.toolbar_messages], ["unsplash-wallpaper-photo-1"] * 2)
            self.assertEqual(
                [message.title for message in api.toolbar_messages],
                ["Downloading wallpaper...", "Setting wallpaper..."],
            )
            self.assertEqual(api.cleared_toolbar_messages, ["unsplash-wallpaper-photo-1"])

    async def test_interactive_wallpaper_can_switch_desktops_in_one_bounded_call(self):
        api = FakeAPI({"access_key": "key"})
        ctx = Context.new()
        photo = sample_photo()
        path = Path('/tmp/A "mountain" lake.jpg')
        plugin = UnsplashPlugin(client=FakeUnsplashClient([photo]), downloader=FakeDownloader(path))
        await plugin.init(ctx, PluginInitParams(api=api, plugin_directory="."))
        action = ActionContext(
            result_id="photo", result_action_id="set", context_data=(await plugin._photo_result(ctx, photo)).actions[0].context_data
        )
        with (
            patch("src.main.platform.system", return_value="Darwin"),
            patch("src.main.subprocess.run", return_value=Mock(stdout="applied")) as run,
        ):
            await plugin.set_wallpaper(ctx, action)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][-2:], ["interactive", str(path.resolve())])
        self.assertLessEqual(run.call_args.kwargs["timeout"], 10)
        self.assertEqual(api.notifications, ["Wallpaper updated"])
        self.assertEqual(len(plugin.client.tracked), 1)

    async def test_desktop_switch_failure_reports_retry_without_background_wait(self):
        api = FakeAPI({"access_key": "key"}, locale="zh_CN")
        ctx = Context.new()
        client = FakeUnsplashClient()
        client.get_photo = AsyncMock(return_value=sample_photo())
        plugin = UnsplashPlugin(client=client, downloader=FakeDownloader(Path("/tmp/photo.jpg")))
        await plugin.init(ctx, PluginInitParams(api=api, plugin_directory="."))
        result = await plugin._photo_result(ctx, sample_photo())
        action = ActionContext(result_id="photo", result_action_id="set", context_data=result.actions[0].context_data)
        with (
            patch("src.main.platform.system", return_value="Darwin"),
            patch("src.main.subprocess.run", return_value=Mock(stdout="fullscreen")) as run,
            patch("src.main.asyncio.create_subprocess_exec") as background,
        ):
            await plugin.set_wallpaper(ctx, action)
            self.assertEqual(len(api.notifications), 1)
            self.assertIn("重试", api.notifications[0])
            tool = api.tools["set_wallpaper"]
            response = await tool.handler(ctx, InvokePluginToolHandlerOption(arguments={"photo_id": "photo-1"}))
            self.assertEqual(response.error.code, "EXECUTION_FAILED")
            self.assertEqual(len(api.notifications), 1)
            self.assertEqual([call.args[0][-2] for call in run.call_args_list], ["interactive", "current"])
            background.assert_not_called()

    async def test_unchanged_desktop_does_not_report_wallpaper_success(self):
        api = FakeAPI({"access_key": "key"})
        ctx = Context.new()
        plugin = UnsplashPlugin(client=FakeUnsplashClient(), downloader=FakeDownloader(Path("/tmp/photo.jpg")))
        await plugin.init(ctx, PluginInitParams(api=api, plugin_directory="."))
        action = ActionContext(
            result_id="photo",
            result_action_id="set",
            context_data=(await plugin._photo_result(ctx, sample_photo())).actions[0].context_data,
        )
        with (
            patch("src.main.platform.system", return_value="Darwin"),
            patch("src.main.subprocess.run", return_value=Mock(stdout="unverified\n")),
        ):
            await plugin.set_wallpaper(ctx, action)
        self.assertIn("Failed to set wallpaper", api.notifications[-1])
        self.assertNotIn("Wallpaper updated", api.notifications)

    async def test_late_download_does_not_override_a_newer_wallpaper_selection(self):
        ctx = Context.new()
        api = FakeAPI({"access_key": "key"})
        started, resume = asyncio.Event(), asyncio.Event()

        async def download(_key, _url, _directory, filename):
            if filename == "first.jpg":
                started.set()
                await resume.wait()
            return Path(filename)

        setter = Mock()
        downloader = Mock(download=AsyncMock(side_effect=download))
        plugin = UnsplashPlugin(client=FakeUnsplashClient(), downloader=downloader, wallpaper_setter=setter)
        await plugin.init(ctx, PluginInitParams(api=api, plugin_directory="."))

        async def select(photo_id):
            result = await plugin._photo_result(ctx, dict(sample_photo(), id=photo_id))
            await plugin.set_wallpaper(
                ctx, ActionContext(result_id=photo_id, result_action_id="set", context_data=result.actions[0].context_data)
            )

        first = asyncio.create_task(select("first"))
        await asyncio.wait_for(started.wait(), timeout=1)
        await select("second")
        resume.set()
        await asyncio.wait_for(first, timeout=1)
        setter.assert_called_once_with(Path("second.jpg"))
        self.assertEqual(api.notifications, ["Wallpaper updated"])

    async def test_restore_metadata_and_restore_query_result(self):
        client = FakeUnsplashClient([sample_photo()])
        client.get_photo = AsyncMock(return_value=sample_photo())
        plugin = UnsplashPlugin(client=client, start_background_refresh=False)
        api = FakeAPI({"access_key": "abc123"})
        ctx = Context.new()
        await plugin.init(ctx, PluginInitParams(api=api, plugin_directory="."))

        # Prompt/loading/empty/error results omit restore metadata
        loading = await plugin.query(ctx, make_query(""))
        self.assertIsNone(loading.results[0].restore)
        empty = await plugin.query(ctx, make_command_query("search", ""))
        self.assertIsNone(empty.results[0].restore)
        api.settings["access_key"] = ""
        no_key = await plugin.query(ctx, make_query(""))
        self.assertIsNone(no_key.results[0].restore)

        # Cold restore fetches photo via API and reconstructs actions
        api.settings["access_key"] = "abc123"
        restored = await plugin.restore_query_result(
            ctx,
            RestoreQueryResultRequest(identity_key="photo-1", data={"id": "photo-1"}),
        )
        self.assertIsNotNone(restored)
        assert restored is not None
        self.assertEqual(restored.identity_key, "photo-1")
        self.assertEqual(restored.restore, QueryResultRestore(data={"id": "photo-1"}))
        self.assertEqual(len(restored.actions), 2)
        client.get_photo.assert_awaited_once_with("abc123", "photo-1")

        # Invalid or 404 photo returns None; transient API failure raises
        self.assertIsNone(
            await plugin.restore_query_result(ctx, RestoreQueryResultRequest(identity_key="../bad", data={"id": "../bad"}))
        )
        client.get_photo = AsyncMock(side_effect=UnsplashAPIError(404, "Not Found"))
        self.assertIsNone(
            await plugin.restore_query_result(ctx, RestoreQueryResultRequest(identity_key="missing-id", data={"id": "missing-id"}))
        )
        client.get_photo = AsyncMock(side_effect=UnsplashAPIError(429, "Rate limited"))
        with self.assertRaises(UnsplashAPIError):
            await plugin.restore_query_result(ctx, RestoreQueryResultRequest(identity_key="rate-id", data={"id": "rate-id"}))


class TestUnsplashClient(unittest.IsolatedAsyncioTestCase):
    async def test_quota_pause_times_out_and_ignores_missing_or_invalid_headers(self):
        body = json.dumps(sample_photo()).encode()
        opener = Mock(
            side_effect=[
                HTTPError("https://api.unsplash.com/photos/photo-1", 429, "Limit", {}, None),
                FakeResponse(body),
                FakeResponse(body, {"X-Ratelimit-Remaining": "unknown"}),
            ]
        )
        with tempfile.TemporaryDirectory() as folder, patch("src.main.time", return_value=1000) as clock:
            client = UnsplashClient(opener)
            client.load_quota_pause(Path(folder))
            with self.assertRaises(UnsplashAPIError):
                await client.get_photo("key", "photo-1")
            self.assertEqual(client.category_pause_until, 4600)
            for _ in range(2):
                self.assertEqual((await client.get_photo("key", "photo-1"))["id"], "photo-1")
                self.assertEqual(client.category_pause_until, 4600)
            clock.return_value = 4601
            restarted = UnsplashClient(opener)
            restarted.load_quota_pause(Path(folder))
            self.assertEqual(restarted.category_pause_until, 0)

    def test_out_of_order_responses_cannot_cancel_low_quota_pause(self):
        client = UnsplashClient()
        with patch("src.main.monotonic", return_value=12):
            client._observe_quota({"X-Ratelimit-Remaining": "13"}, started=10)
            client._observe_quota({"X-Ratelimit-Remaining": "15"}, started=11)
            self.assertGreater(client.category_pause_until, 0)
            client._observe_quota({"X-Ratelimit-Remaining": "49"}, started=13)
            self.assertEqual(client.category_pause_until, 0)

    async def test_get_photo_uses_official_endpoint(self):
        opener = Mock(return_value=FakeResponse(json.dumps(sample_photo()).encode()))
        photo = await UnsplashClient(opener=opener).get_photo("key", "photo-1")
        self.assertEqual(photo["id"], "photo-1")
        self.assertEqual(opener.call_args.args[0].full_url, "https://api.unsplash.com/photos/photo-1")

    async def test_search_photos_builds_official_request_shape(self):
        captured = {}

        def opener(request, timeout):
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["timeout"] = timeout
            body = json.dumps({"results": [sample_photo()]}).encode("utf-8")
            return FakeResponse(body)

        client = UnsplashClient(opener=opener)

        photos = await client.search_photos(
            access_key="abc123",
            query="blue sky",
            per_page=9,
            orientation="landscape",
            content_filter="low",
        )

        self.assertEqual(photos[0]["id"], "photo-1")
        self.assertIn("https://api.unsplash.com/search/photos?", captured["url"])
        self.assertIn("query=blue+sky", captured["url"])
        self.assertIn("per_page=9", captured["url"])
        self.assertIn("orientation=landscape", captured["url"])
        self.assertEqual(captured["headers"]["Authorization"], "Client-ID abc123")
        self.assertEqual(captured["headers"]["Accept-version"], "v1")
        self.assertEqual(captured["timeout"], 15)

    async def test_search_photos_raises_status_specific_api_error(self):
        def opener(_request, timeout):
            self.assertEqual(timeout, 15)
            raise HTTPError("https://api.unsplash.com/search/photos", 429, "Too Many Requests", {}, None)

        client = UnsplashClient(opener=opener)

        with self.assertRaises(UnsplashAPIError) as raised:
            await client.search_photos(
                access_key="abc123",
                query="city",
                per_page=12,
                orientation="landscape",
                content_filter="low",
            )

        self.assertEqual(raised.exception.status_code, 429)

    async def test_topic_photos_builds_wallpapers_topic_request_shape(self):
        captured = {}

        def opener(request, timeout):
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["timeout"] = timeout
            body = json.dumps([sample_photo()]).encode("utf-8")
            return FakeResponse(body)

        client = UnsplashClient(opener=opener)

        photos = await client.topic_photos(
            access_key="abc123",
            topic="wallpapers",
            per_page=12,
            orientation="landscape",
            order_by="popular",
        )

        self.assertEqual(photos[0]["id"], "photo-1")
        self.assertIn("https://api.unsplash.com/topics/wallpapers/photos?", captured["url"])
        self.assertIn("per_page=12", captured["url"])
        self.assertIn("orientation=landscape", captured["url"])
        self.assertIn("order_by=popular", captured["url"])
        self.assertEqual(captured["headers"]["Authorization"], "Client-ID abc123")
        self.assertEqual(captured["headers"]["Accept-version"], "v1")
        self.assertEqual(captured["timeout"], 15)


class TestWallpaperPlatforms(unittest.TestCase):
    def test_windows_wallpaper_uses_system_parameters_info(self):
        with patch("src.main.platform.system", return_value="Windows"), patch("src.main.ctypes.windll", create=True) as windll:
            windll.user32.SystemParametersInfoW.return_value = True

            set_wallpaper_for_platform(Path("C:/wall/photo.jpg"))

            windll.user32.SystemParametersInfoW.assert_called()

    def test_macos_wallpaper_uses_osascript(self):
        with patch("src.main.platform.system", return_value="Darwin"), patch("src.main.subprocess.run") as run:
            run.return_value.stdout = "applied\n"
            set_wallpaper_for_platform(Path("/tmp/photo.jpg"))

            command = run.call_args.args[0]
            self.assertEqual(command[0], "osascript")
            self.assertEqual(str(Path("/tmp/photo.jpg").resolve()), command[-1])

    def test_linux_gnome_wallpaper_uses_gsettings(self):
        with (
            patch("src.main.platform.system", return_value="Linux"),
            patch.dict("src.main.os.environ", {"XDG_CURRENT_DESKTOP": "GNOME"}),
            patch("src.main.subprocess.run") as run,
        ):
            set_wallpaper_for_platform(Path("/tmp/photo.jpg"))

            self.assertEqual(run.call_args.args[0][0], "gsettings")
            self.assertIn("file:///tmp/photo.jpg", run.call_args.args[0])

    def test_linux_unknown_desktop_raises_clear_error(self):
        with patch("src.main.platform.system", return_value="Linux"), patch.dict("src.main.os.environ", {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "Unsupported Linux desktop"):
                set_wallpaper_for_platform(Path("/tmp/photo.jpg"))


if __name__ == "__main__":
    unittest.main()
