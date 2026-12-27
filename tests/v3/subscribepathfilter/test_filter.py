"""Offline contract tests. Run with unittest discover, no NAS or credentials."""
import importlib.util
import json
import logging
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "plugins.v3" / "subscribepathfilter"
BLOCKED = "/virtual/target"
CONFIG = dict(enabled=True, paths="/virtual/source\n" + BLOCKED)


def file(path):
    return NS(path=path, file_path=path)


def sample():
    return NS(id=17, type="电视剧", note=[1, 2], state="R", best_version=0, episode_priority={},
              season=1, start_episode=1, total_episode=3, lack_episode=1)


class Subscription:
    def sync_library_progress_after_transfer(self, event):
        return self._sync_library_progress_after_transfer(event)

    def _sync_library_progress_after_transfer(self, event):
        return "recorded"

    def media_files(self, mediainfo):
        return mediainfo

    def resolve_subscribe_missing(self, subscribe, mediainfo):
        return mediainfo()

    def subscribe_files_info(self, subscribe):
        return self.view(self.media_files(self.input))

    def _SubscribeChain__apply_subscribe_update(self, current, changes, *, scene, rebase):
        current.__dict__.update(rebase(current))
        return current


class FileManager:
    def media_files(self, mediainfo):
        return mediainfo


class Download(FileManager):
    def _media_exists_with_server_cache(self, mediainfo, query):
        return None


class Emby:
    def get_tv_episodes(self):
        return read_emby_query_items(None, "/Episodes", {})

    def get_season_episode_ids(self, item_id, season, **kwargs):
        return {1: "outside"}


def read_emby_query_items(request, url, params):
    return request


def host():
    modules = {}
    for name in ("app.sdk.plugin", "app.sdk.logging", "app.chain.subscribe",
                 "app.chain.download", "app.modules.emby.emby", "app.modules.filemanager.module",
                 "app.application.mediaserver", "app.sdk.media", "app.schemas.mediaserver"):
        for i in range(1, len(name.split(".")) + 1):
            key = ".".join(name.split(".")[:i])
            mod = modules.setdefault(key, ModuleType(key))
            if "." in key:
                owner, attr = key.rsplit(".", 1)
                setattr(modules[owner], attr, mod)
    modules["app.sdk.plugin"]._PluginBase = type("Base", (), {"is_clone": False})
    modules["app.sdk.logging"].logger = logging.getLogger("test")
    modules["app.chain.subscribe"].SubscribeChain = Subscription
    modules["app.chain.download"].DownloadChain = Download
    modules["app.modules.filemanager.module"].FileManagerModule = FileManager
    modules["app.application.mediaserver"].MediaServerQueryError = ConnectionError
    modules["app.schemas.mediaserver"].ExistMediaInfo = NS
    modules["app.sdk.media"].MetaInfo = lambda p: NS(begin_season=1, episode_list=[2])
    emby = modules["app.modules.emby.emby"]
    emby.read_emby_query_items = read_emby_query_items
    emby.emby_episode_numbers = lambda r: range(r["IndexNumber"], r.get("IndexNumberEnd", r["IndexNumber"]) + 1)
    emby.Emby = Emby
    return modules


class Tests(unittest.TestCase):
    def setUp(self):
        modules = host()
        changes = patch.dict(sys.modules, modules)
        changes.start()
        self.addCleanup(changes.stop)
        spec = importlib.util.spec_from_file_location("filter_testing", PLUGIN / "__init__.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        self.plugin = mod.SubscribePathFilter()
        self.addCleanup(self.plugin.stop_service)
        self.plugin.init_plugin(CONFIG)
        self.assertTrue(self.plugin.get_state(), self.plugin._error)
        self.rules = self.plugin._hooks.rules
        self.chain = Subscription()
        self.emby = modules["app.modules.emby.emby"]
        self.mod = mod

    def scoped(self, func):
        return self.chain.resolve_subscribe_missing(sample(), func)

    def rows(self, rows):
        return self.emby.read_emby_query_items(rows, "server/Shows/7/Episodes", {})

    def test_manifest(self):
        meta = json.loads((ROOT / "package.v3.json").read_text())["SubscribePathFilter"]
        self.assertEqual(meta["version"], self.plugin.plugin_version)
        self.assertEqual(meta["name"], self.plugin.plugin_name)

    def test_boundaries(self):
        self.assertTrue(self.rules.blocked("/virtual/target//a/./b"))
        for path in ("/virtual/target2/a", "/virtual/target/../real", "/115/a.strm", None):
            self.assertFalse(self.rules.blocked(path))

    def test_invalid(self):
        for path in ("/", "", "/a/../b", "*.strm", "relative"):
            with self.assertRaises(ValueError):
                self.mod.Rules(path)

    def test_transfer(self):
        event = NS(event_data={"transferinfo": NS(target_item=file(BLOCKED + "/show"))})
        self.assertIsNone(self.chain.sync_library_progress_after_transfer(event))
        event.event_data["transferinfo"].target_item = file("/115/show.strm")
        event.event_data["fileitem"] = file("/virtual/source/show")
        self.assertEqual(self.chain.sync_library_progress_after_transfer(event), "recorded")
        del event.event_data["transferinfo"]
        self.assertIsNone(self.chain.sync_library_progress_after_transfer(event))

    def test_local_scope(self):
        paths = [file("/115/a.strm"), file("/local/a.mkv"), file(BLOCKED + "/a.strm")]
        for owner in (self.chain, FileManager()):
            self.assertEqual(self.scoped(lambda: owner.media_files(paths)), paths[:2])
            self.assertEqual(owner.media_files(paths), paths)

    def test_thread_isolation(self):
        items = [file(BLOCKED + "/a.strm")]
        with ThreadPoolExecutor(max_workers=1) as pool:
            self.assertEqual(self.scoped(lambda: pool.submit(self.chain.media_files, items).result()), items)

    def test_emby_versions(self):
        excluded = dict(Path=BLOCKED + "/x.strm", ParentIndexNumber=1, IndexNumber=1, Id="a")
        valid = dict(excluded, Id="b", IndexNumberEnd=2, MediaSources=[{"Path": "/115/x.strm"}])
        def query():
            self.assertEqual(self.rows([excluded, valid]), [valid])
            return Emby().get_season_episode_ids("7", 1)
        self.assertEqual(self.scoped(query), {1: "b", 2: "b"})
        self.assertEqual(self.rows([excluded]), [excluded])
        self.assertEqual(Emby().get_season_episode_ids("7", 1), {1: "outside"})

    def test_ambiguous_source_and_error_cleanup(self):
        with self.assertRaises(ConnectionError):
            self.scoped(lambda: self.rows([dict(ParentIndexNumber=1, IndexNumber=1)]))
        self.assertIsNone(self.plugin._hooks.scope.get())
        with self.assertRaises(ValueError):
            self.rules.ignore_item({"Path": BLOCKED + "/x", "MediaSources": [{}]})

    def test_coexisting_library(self):
        def check():
            self.rows([dict(Path=BLOCKED + "/x", ParentIndexNumber=1, IndexNumber=2)])
            chain = Download()
            chain.media_files = lambda m: [file("/115/x.strm")]
            return chain._media_exists_with_server_cache(NS(type="电视剧"), {}).seasons
        self.assertEqual(self.scoped(check), {1: [2]})

    def test_history_evidence(self):
        sub = sample()
        bucket = NS(library=[file(BLOCKED + "/b")], download=[])
        inspect = lambda: self.mod.inspected_progress(sub, {2: bucket}, self.rules)
        self.assertEqual(inspect(), [2])
        self.assertEqual(self.mod.progress_patch(sub, [2]), {"note": [1], "lack_episode": 2})
        bucket.download = [1]
        self.assertEqual(inspect(), [])
        bucket.download = []
        sub.episode_priority = {"2": 90}
        self.assertEqual(inspect(), [])
        sub.episode_priority = {}
        sub.best_version = 1
        self.assertEqual(inspect(), [])
        sub.best_version = 0
        bucket.library.append(file("/local/b"))
        self.assertEqual(inspect(), [])
        self.assertEqual(self.mod.progress_patch(sub, [3]), {})

    def test_preview_repair_and_replay(self):
        sub = sample()
        store = {}
        plugin = self.plugin
        plugin.save_data = store.__setitem__
        plugin.get_data = store.get
        repo = NS(list=lambda: [sub], get=lambda sid: sub)
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(Subscription, "subscription_repository", repo, create=True), \
             patch.object(Subscription, "input", [file(BLOCKED + "/a")], create=True), \
             patch.object(Subscription, "view", lambda self, files: NS(episodes={
                 2: NS(library=files, download=[])}), create=True):
            plugin.get_data_path = lambda: Path(tmp)
            with self.assertRaises(ValueError):
                plugin._audit("17", True)
            plugin._audit("17", False)
            self.assertEqual(sub.note, [1, 2])
            sub.state = "P"
            with self.assertRaises(ValueError):
                plugin._audit("17", True)
            plugin._audit("17", False)
            plugin._audit("17", True)
            self.assertEqual(sub.note, [1])
            self.assertEqual(len(list(Path(tmp).glob("*.json"))), 1)
            with self.assertRaises(ValueError):
                plugin._audit("17", True)

    def test_stop_reload(self):
        self.plugin.init_plugin(CONFIG)
        self.assertTrue(self.plugin.get_state())
        self.plugin.stop_service()
        self.assertIs(self.emby.read_emby_query_items, read_emby_query_items)
        self.assertEqual(self.chain.sync_library_progress_after_transfer(
            NS(event_data={"fileitem": file(BLOCKED + "/a")})), "recorded")

    def test_partial_install_rollback(self):
        self.plugin.stop_service()
        with patch.object(Download, "_media_exists_with_server_cache", lambda self: None):
            with self.assertRaises(RuntimeError):
                self.mod.Hooks(self.rules, logging.getLogger()).install()
        self.assertIs(self.emby.read_emby_query_items, read_emby_query_items)
