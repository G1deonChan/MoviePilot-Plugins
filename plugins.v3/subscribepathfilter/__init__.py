"""订阅路径屏蔽。仅改变订阅的文件视图和进度，保留整理、播放和刮削。"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json

from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase

from .hooks import Hooks
from .policy import Rules, inspected_progress, progress_patch


def _snapshot(sub):
    return {name: getattr(sub, name, None) for name in (
        "id", "activity_key", "media_source", "media_id", "season", "state", "note",
        "start_episode", "total_episode", "lack_episode", "last_update",
        "episode_priority", "current_priority", "best_version", "best_version_full",
    )}


class SubscribePathFilter(_PluginBase):
    plugin_name = "订阅路径屏蔽"
    plugin_desc = "按目录排除订阅入库进度和剧集查重，保留其他来源的同集文件。"
    plugin_icon = "https://raw.githubusercontent.com/G1deonChan/MoviePilot-Plugins/main/icons/subscribepathfilter.svg"
    plugin_version = "1.0.0"
    plugin_author = "G1deonChan"
    author_url = "https://github.com/G1deonChan"
    plugin_config_prefix = "subscribepathfilter_"
    plugin_order = 30
    auth_level = 1
    _hooks = None
    _error = ""

    def init_plugin(self, config=None):
        self.stop_service()
        self._error = ""
        config = dict(config or {})
        if not config.get("enabled"):
            return
        try:
            if self.is_clone:
                raise ValueError("仅主实例可启用")
            rules = Rules(config.get("paths") or "")
            self._hooks = Hooks(rules, logger)
            self._hooks.install()
            logger.info(f"订阅路径屏蔽已生效，共 {len(rules.roots)} 条目录规则")
        except Exception as exc:
            self.stop_service()
            self._error = f"启用失败，请检查配置及宿主兼容性：{exc}"
            logger.error(self._error)
            return
        # Never repeat a maintenance operation on subsequent starts.
        preview, apply = config.get("preview"), config.get("apply")
        if preview or apply:
            try:
                if self.update_config(dict(config, preview=False, apply=False)) is False:
                    raise RuntimeError("无法清除一次性操作")
                self._audit(config.get("ids", ""), bool(apply and not preview))
            except Exception as exc:
                self._error = f"历史检查停止：{exc}"
                logger.error(self._error)

    def _audit(self, selection, apply):
        from app.chain.subscribe import SubscribeChain
        chain = SubscribeChain()
        hooks = self._hooks
        selected = {int(s.strip()) for s in selection.replace("，", ",").split(",") if s.strip()}
        if not selected or len(selected) > 30 or min(selected) <= 0:
            raise ValueError("请指定 1 至 30 个有效订阅 ID")
        report = []
        for sub in chain.subscription_repository.list():
            if sub.id not in selected or sub.type != "电视剧" or sub.best_version or not sub.note:
                continue
            before = _snapshot(sub)
            # Compare the original file list and the filtered view. An unknown
            # server result is a reason to skip, never a reason to reset progress.
            raw = hooks.raw_files(chain, sub)
            if not raw or not raw.episodes:
                raise ValueError(f"#{sub.id} 原始文件列表不可用")
            candidates = inspected_progress(sub, raw.episodes or {}, hooks.rules)
            if not candidates:
                continue
            filtered = chain.subscribe_files_info(sub)
            if not filtered or not filtered.episodes:
                raise ValueError(f"#{sub.id} 过滤后文件列表不可用")
            buckets = filtered.episodes
            remove = [e for e in candidates if e in buckets and
                      not buckets[e].library and not buckets[e].download]
            if not remove:
                continue
            patch = progress_patch(sub, remove)
            report.append({"id": sub.id, "episodes": remove, "before": before, "patch": patch})
        manifest = {"paths": hooks.rules.roots, "ids": sorted(selected), "report": report}
        digest = sha256(json.dumps(manifest, sort_keys=True, default=str).encode()).hexdigest()
        if apply:
            if self.get_data("preview_digest") != digest:
                raise ValueError("请先预览；订阅状态或候选已变化时需要重新预览")
            self.save_data("preview_digest", "")
        else:
            self.save_data("preview_digest", digest)
        summary = []
        for item in report:
            sid = item["id"]
            message = f"#{sid} 集号 {item['episodes']}"
            if apply:
                backup = self.get_data_path() / (
                    f"before-{sid}-{datetime.now(timezone.utc):%Y%m%d%H%M%S%f}.json")
                with backup.open("x", encoding="utf-8") as stream:
                    json.dump(item, stream, ensure_ascii=False, default=str)
                current = chain.subscription_repository.get(sid)
                if not current or _snapshot(current) != item["before"]:
                    raise ValueError(f"#{sid} 已变化，请重新预览")

                def checked(latest):
                    if _snapshot(latest) != item["before"]:
                        raise ValueError(f"#{sid} 状态发生变化")
                    return item["patch"]

                result = chain._SubscribeChain__apply_subscribe_update(
                    current, item["patch"], scene="progress", rebase=checked)
                if any(getattr(result, k) != v for k, v in item["patch"].items()):
                    raise RuntimeError(f"#{sid} 写入核对失败")
            summary.append(message)
            logger.info(("已修复 " if apply else "待复核 ") + message)
        self.save_data("last_report", ("已修复" if apply else "预览") + " · " +
                       ("；".join(summary) or "未发现符合条件的普通订阅"))

    def get_state(self):
        return bool(self._hooks and self._hooks.live)

    def stop_service(self):
        if self._hooks:
            self._hooks.stop()
            self._hooks = None

    def get_api(self):
        return []

    def get_form(self):
        def control(component, key, label, **props):
            return {"component": component, "props": {"model": key, "label": label, **props}}
        controls = [
            control("VSwitch", "enabled", "启用订阅路径屏蔽", color="primary"),
            control("VTextarea", "paths", "屏蔽目录 · 每行一个绝对路径", rows=4,
                    placeholder="/media/virtual/target", autoGrow=True),
            {"component": "VAlert", "props": {"type": "info", "variant": "tonal"},
             "text": "只影响订阅。请填写整理目标目录，保留本地和网盘实体库。手动检查仅针对普通剧集订阅。"},
            control("VTextField", "ids", "历史检查 · 订阅 ID，以逗号分隔"),
            control("VSwitch", "preview", "保存后预览一次，在插件详情核对集号"),
            control("VSwitch", "apply", "执行已预览的修复，可能触发后续自动补集", color="warning"),
        ]
        return [{"component": "VForm", "content": controls}], {
            "enabled": False, "paths": "", "ids": "", "preview": False, "apply": False}

    def get_page(self):
        return [
            {"component": "VAlert",
             "props": {"type": "warning" if self._error else "success" if self.get_state() else "info"},
             "text": self._error or ("订阅路径屏蔽已生效" if self.get_state() else "未启用")},
            {"component": "VCardText", "text": self.get_data("last_report") or "暂无历史检查记录"},
        ]
