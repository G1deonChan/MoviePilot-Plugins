"""MP V3 adapter. Limit changes to subscription calls and restore inherited methods."""
from contextvars import ContextVar
from functools import wraps
from inspect import signature
from threading import RLock

from .policy import Scope, field_of

_lock = RLock()


class Hooks:
    def __init__(self, rules, logger):
        self.rules = rules
        self.logger = logger
        self.scope = ContextVar("subscribe_path_scope", default=None)
        self.patches = []
        self.live = False

    def _patch(self, owner, name, params, handler):
        original = getattr(owner, name)
        if getattr(original, "_subscribe_path_filter", False):
            raise RuntimeError("已有实例接管 " + name)
        if not set(params.split()) <= set(signature(original).parameters):
            raise RuntimeError("宿主签名不兼容 " + name)
        inherited = name not in vars(owner)

        @wraps(original)
        def dispatch(*args, **kwargs):
            if not self.live:
                return original(*args, **kwargs)
            return handler(original, *args, **kwargs)

        dispatch._subscribe_path_filter = True
        setattr(owner, name, dispatch)
        self.patches.append((owner, name, original, inherited, dispatch))

    def install(self):
        from app.chain.subscribe import SubscribeChain
        from app.chain.download import DownloadChain
        from app.modules.emby import emby
        from app.modules.filemanager.module import FileManagerModule
        from app.application.mediaserver import MediaServerQueryError
        self.error = MediaServerQueryError
        self.expand = emby.emby_episode_numbers
        self.raw_files = SubscribeChain.subscribe_files_info
        if "read_emby_query_items" not in emby.Emby.get_tv_episodes.__code__.co_names:
            raise RuntimeError("Emby 分集查询方式已变更")
        if "_sync_library_progress_after_transfer" not in SubscribeChain.sync_library_progress_after_transfer.__code__.co_names:
            raise RuntimeError("整理事件接口已变更")
        with _lock:
            try:
                self._patch(SubscribeChain, "_sync_library_progress_after_transfer", "event", self.transfer)
                self._patch(SubscribeChain, "resolve_subscribe_missing", "subscribe mediainfo", self.scoped)
                self._patch(SubscribeChain, "subscribe_files_info", "subscribe", self.scoped)
                self._patch(SubscribeChain, "media_files", "mediainfo", self.files)
                self._patch(FileManagerModule, "media_files", "mediainfo", self.files)
                self._patch(emby, "read_emby_query_items", "request url params", self.emby_items)
                self._patch(emby.Emby, "get_season_episode_ids", "item_id season", self.episode_ids)
                self._patch(DownloadChain, "_media_exists_with_server_cache", "mediainfo query", self.exists)
                self.live = True
            except Exception:
                self.stop()
                raise

    def stop(self):
        with _lock:
            self.live = False
            for owner, name, original, inherited, wrapper in reversed(self.patches):
                if getattr(owner, name, None) is wrapper:
                    if inherited:
                        delattr(owner, name)
                    else:
                        setattr(owner, name, original)
            self.patches.clear()

    def transfer(self, original, chain, event):
        data = getattr(event, "event_data", None)
        if isinstance(data, dict) and self.rules.ignore_transfer(data):
            self.logger.info(f"仅跳过订阅入库进度，整理记录 {data.get('transfer_history_id')}")
            return None
        return original(chain, event)

    def scoped(self, original, chain, *args, **kwargs):
        state = Scope()
        token = self.scope.set(state)
        try:
            result = original(chain, *args, **kwargs)
            if state.failed:
                raise self.error("无法确认分集路径，已跳过本轮")
            return result
        finally:
            self.scope.reset(token)

    def files(self, original, obj, *args, **kwargs):
        items = original(obj, *args, **kwargs)
        if self.scope.get() is None or not items:
            return items
        return [f for f in items if not self.rules.blocked(field_of(f, "path"))]

    def emby_items(self, original, request, url, params):
        state = self.scope.get()
        if state is None or not url.rstrip("/").endswith("/Episodes"):
            return original(request, url, params)
        try:
            fields = dict.fromkeys((params.get("Fields") or "").split(",") + ["Path", "MediaSources"])
            rows = original(request, url, dict(params, Fields=",".join(filter(None, fields))))
            item_id = url.rstrip("/").split("/")[-2]
            kept = []
            for item in rows:
                season = item.get("ParentIndexNumber")
                if season is None or item.get("IndexNumber") is None:
                    continue
                numbers = self.expand(item)
                if self.rules.ignore_item(item):
                    state.removed.update((season, n) for n in numbers)
                    continue
                kept.append(item)
                if item.get("Id"):
                    for n in numbers:
                        state.ids[(item_id, season, n)] = str(item["Id"])
            return kept
        except Exception as exc:
            state.failed = True
            raise self.error("无法确认 Emby 分集路径") from exc

    def episode_ids(self, original, client, item_id, season, **kwargs):
        state = self.scope.get()
        if state is None:
            return original(client, item_id, season, **kwargs)
        return {n: v for (i, s, n), v in state.ids.items() if i == str(item_id) and s == season}

    def exists(self, original, chain, mediainfo, *args, **kwargs):
        state = self.scope.get()
        result = original(chain, mediainfo, *args, **kwargs)
        if state is not None and state.failed:
            raise self.error("Emby 路径查询失败")
        if state is None or not state.removed:
            return result
        # An excluded Emby series may be the first of several matches. Re-check
        # only the excluded numbers against MP's canonical local/remote paths.
        from app.sdk.media import MetaInfo
        from app.schemas.mediaserver import ExistMediaInfo
        found = {season: set(ns) for season, ns in (result.seasons or {}).items()} if result else {}
        for f in chain.media_files(mediainfo) or []:
            if not f.path or self.rules.blocked(f.path):
                continue
            meta = MetaInfo(f.path)
            season = meta.begin_season if meta.begin_season is not None else 1
            for n in meta.episode_list or []:
                if (season, n) in state.removed:
                    found.setdefault(season, set()).add(n)
        if not found:
            return result
        merged = {s: sorted(ns) for s, ns in found.items()}
        if result:
            return result.model_copy(update={"seasons": merged})
        return ExistMediaInfo(type=mediainfo.type, seasons=merged)
