"""OpenList Strm 插件 MoviePilot 弹窗 UI 契约测试（配置页 / 详情页 / 卡片元数据）。"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import sys
import types
from pathlib import Path
from typing import Any, Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
PLUGIN_DIR = REPO_ROOT / "plugins.v3" / "openliststrm"
PKG_NAME = "mp_plugin_openliststrm"

# MoviePilot FormRender.vue 使用 resolveComponent，仅允许 Vuetify 注册组件
ALLOWED_FORM_COMPONENTS = {
    "VForm",
    "VCard",
    "VCardTitle",
    "VCardSubtitle",
    "VCardText",
    "VRow",
    "VCol",
    "VSwitch",
    "VTextField",
    "VTextarea",
    "VBtn",
    "VAlert",
    "VChip",
    "VIcon",
    "VDivider",
    "VSpacer",
    "VLabel",
    "VExpansionPanels",
    "VExpansionPanel",
    "VExpansionPanelTitle",
    "VExpansionPanelText",
}


def _load_ui():
    if PKG_NAME not in sys.modules:
        pkg = types.ModuleType(PKG_NAME)
        pkg.__path__ = [str(PLUGIN_DIR)]
        sys.modules[PKG_NAME] = pkg
    for sub in ("strmutil", "openlist", "treecache", "scanner", "tasks", "ui"):
        name = f"{PKG_NAME}.{sub}"
        if name in sys.modules:
            continue
        spec = importlib.util.spec_from_file_location(name, PLUGIN_DIR / f"{sub}.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)


_load_ui()

from mp_plugin_openliststrm.tasks import TaskConfig  # noqa: E402
from mp_plugin_openliststrm.ui import PLUGIN_API_PREFIX, build_form, build_page  # noqa: E402


def _walk_nodes(tree: Any) -> Iterator[dict]:
    if isinstance(tree, list):
        for item in tree:
            yield from _walk_nodes(item)
    elif isinstance(tree, dict):
        if "component" in tree:
            yield tree
        for child in tree.get("content") or []:
            yield from _walk_nodes(child)
        for slot in (tree.get("slots") or {}).values():
            yield from _walk_nodes(slot)


def _sample_tasks() -> list[TaskConfig]:
    return [
        TaskConfig(
            id="t_movie",
            name="电影",
            enabled=True,
            openlist_url="https://openlist.example.com",
            openlist_token="tok-123",
            rules="/Movies#/vol/strm/movies;/TV#/vol/strm/tv",
            cron="30 4 * * *",
            force_overwrite=True,
            detect_broken=True,
        ),
        TaskConfig(
            id="t_ani",
            name="动漫",
            enabled=False,
            openlist_url="https://ani.example.com",
            openlist_username="admin",
            openlist_password="secret",
            rules="/Ani#/vol/strm/ani",
            cron="* * * * *",
        ),
    ]


def _extract_registered_api_routes() -> set[tuple[str, str]]:
    """从 __init__.py 的 get_api() 静态提取所有已注册的 (METHOD, path) 路由。"""
    source = (PLUGIN_DIR / "__init__.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    routes: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "get_api":
            for sub in ast.walk(node):
                if isinstance(sub, ast.Dict):
                    kv = {}
                    for k, v in zip(sub.keys, sub.values):
                        if isinstance(k, ast.Constant) and isinstance(k.value, str):
                            kv[k.value] = v
                    if "path" in kv and "methods" in kv:
                        path_val = kv["path"].value
                        methods = [e.value.upper() for e in kv["methods"].elts if isinstance(e, ast.Constant)]
                        for m in methods:
                            routes.add((m, path_val))
    return routes


def _matches_route(api_path: str, method: str, routes: set[tuple[str, str]]) -> bool:
    assert api_path.startswith(PLUGIN_API_PREFIX + "/")
    rel = "/" + api_path[len(PLUGIN_API_PREFIX) + 1 :]
    for reg_method, reg_path in routes:
        if reg_method != method.upper():
            continue
        pattern = "^" + re.sub(r"\{[^/]+\}", r"[^/]+", reg_path) + "$"
        if re.match(pattern, rel):
            return True
    return False


# ------------------------------------------------------------------ 配置页（FormRender）测试
class TestBuildForm:
    def test_form_uses_only_registered_vuetify_components(self):
        form, _ = build_form(tasks=_sample_tasks())
        components = {node["component"] for node in _walk_nodes(form)}
        unknown = components - ALLOWED_FORM_COMPONENTS
        assert not unknown, f"FormRender 中存在未注册或原始 HTML 组件：{unknown}"

    def test_form_never_mixes_text_and_content_on_same_node(self):
        form, _ = build_form(tasks=_sample_tasks())
        for node in _walk_nodes(form):
            assert not (node.get("text") and node.get("content")), (
                f"FormRender 中 text 与 content 互斥：{node}"
            )

    def test_form_models_match_defaults_and_no_prop_collision(self):
        form, defaults = build_form(tasks=_sample_tasks())
        bound_models = set()
        for node in _walk_nodes(form):
            props = node.get("props") or {}
            for key, val in props.items():
                if key in ("model", "v-model"):
                    assert val in defaults, f"表单绑定了未在默认 model 中声明的字段：{val}"
                    bound_models.add(val)
                elif key.startswith("on"):
                    # 必须使用 Vue 3 标准的 camelCase 事件名（如 onClick），避免小写 onclick
                    assert key == "onClick", f"事件属性名应为 onClick：{key}"
                elif isinstance(val, str) and not (val.startswith("{{") and val.endswith("}}")):
                    assert val not in defaults, (
                        f"prop {key}={val!r} 与 model 键名冲突，会被 FormRender 误绑定为模型值"
                    )

        # 所有 17 个配置键都必须在表单中有对应控件
        assert bound_models == set(defaults.keys())

    def test_form_has_no_duplicate_action_buttons(self):
        form, _ = build_form(tasks=_sample_tasks())
        btn_texts = [n.get("text") for n in _walk_nodes(form) if n["component"] == "VBtn"]
        assert len(btn_texts) == len(set(btn_texts)), f"配置页存在重复操作按钮：{btn_texts}"
        assert "测试连接" in btn_texts
        assert "清空缓存" in btn_texts

    def test_form_has_reactive_disabled_expressions(self):
        form, _ = build_form(tasks=_sample_tasks())
        disabled_by_model = {
            (n.get("props") or {}).get("model"): (n.get("props") or {}).get("disabled")
            for n in _walk_nodes(form)
            if (n.get("props") or {}).get("model")
        }
        assert disabled_by_model["download_ext"] == "{{ !download_enabled }}"
        assert disabled_by_model["download_max_files"] == "{{ !download_enabled }}"
        assert disabled_by_model["cache_ttl_hours"] == "{{ !cache_enabled }}"


# ------------------------------------------------------------------ 详情页（PageRender）测试
class TestBuildPage:
    def test_page_card_titles_are_visible_not_props_text(self):
        page = build_page(
            enabled=True,
            use_index=True,
            workers=8,
            cache_enabled=True,
            tasks=_sample_tasks(),
            cache_stats_by_task={
                "t_movie": {"dirs": 12, "entries": 340, "size_kb": 18.5},
                "t_ani": {"dirs": 3, "entries": 80, "size_kb": 4.2},
            },
            broken_items=[],
        )
        titles = [n for n in _walk_nodes(page) if n["component"] == "VCardTitle"]
        assert len(titles) == 4
        for title_node in titles:
            props = title_node.get("props") or {}
            assert "text" not in props, "Vuetify 3 VCardTitle 不支持 props.text，会导致标题空白"
            assert title_node.get("text") or title_node.get("content")

    def test_page_buttons_use_events_not_onclick_and_match_registered_api(self):
        routes = _extract_registered_api_routes()
        page = build_page(
            enabled=True,
            use_index=True,
            workers=8,
            cache_enabled=True,
            tasks=_sample_tasks(),
            cache_stats_by_task={"t_movie": {"dirs": 1, "entries": 2, "size_kb": 0.5}},
            broken_items=[{"remote": "/Movies/a.mkv", "reason": "远端已删除", "task": "电影"}],
            pending_confirm="",
            strm_preview={"count": 5, "files": ["/vol/a.strm"], "truncated": False},
        )
        btns = [n for n in _walk_nodes(page) if n["component"] == "VBtn"]
        assert btns
        for btn in btns:
            props = btn.get("props") or {}
            assert "onclick" not in props and "onClick" not in props, (
                f"PageRender 不执行 props.onclick/onClick：{btn}"
            )
            if not props.get("disabled"):
                click = (btn.get("events") or {}).get("click")
                assert click and click.get("api") and click.get("method"), (
                    f"启用态详情页按钮必须绑定 events.click：{btn}"
                )
                assert _matches_route(click["api"], click["method"], routes), (
                    f"按钮事件路由未在 get_api() 注册：{click}"
                )

    def test_broken_cleanup_requires_two_step_confirmation(self):
        broken = [{"remote": "/Movies/missing.mkv", "reason": "远端不存在", "task": "电影"}]
        # 第一步：尚未进入确认态，清理按钮只能切到 page/confirm/broken_cleanup，不能直接删除
        page_step1 = build_page(
            enabled=True,
            use_index=True,
            workers=8,
            cache_enabled=True,
            tasks=_sample_tasks(),
            cache_stats_by_task={},
            broken_items=broken,
            pending_confirm="",
        )
        apis_step1 = [
            (n.get("events") or {}).get("click", {}).get("api")
            for n in _walk_nodes(page_step1)
            if n["component"] == "VBtn"
        ]
        assert f"{PLUGIN_API_PREFIX}/broken/cleanup" not in apis_step1
        assert f"{PLUGIN_API_PREFIX}/page/confirm/broken_cleanup" in apis_step1

        # 第二步：进入确认态后，展示确认删除按钮与取消按钮
        page_step2 = build_page(
            enabled=True,
            use_index=True,
            workers=8,
            cache_enabled=True,
            tasks=_sample_tasks(),
            cache_stats_by_task={},
            broken_items=broken,
            pending_confirm="broken_cleanup",
        )
        apis_step2 = [
            (n.get("events") or {}).get("click", {}).get("api")
            for n in _walk_nodes(page_step2)
            if n["component"] == "VBtn"
        ]
        assert f"{PLUGIN_API_PREFIX}/broken/cleanup" in apis_step2
        assert f"{PLUGIN_API_PREFIX}/page/confirm/cancel" in apis_step2

    def test_strm_clear_requires_preview_first(self):
        # 未预览时不允许直接触发 strm/clear
        page_no_preview = build_page(
            enabled=True,
            use_index=True,
            workers=8,
            cache_enabled=True,
            tasks=_sample_tasks(),
            cache_stats_by_task={},
            broken_items=[],
            strm_preview=None,
        )
        apis_before = [
            (n.get("events") or {}).get("click", {}).get("api")
            for n in _walk_nodes(page_no_preview)
            if n["component"] == "VBtn"
        ]
        assert f"{PLUGIN_API_PREFIX}/strm/preview" in apis_before
        assert f"{PLUGIN_API_PREFIX}/strm/clear" not in apis_before

        # 预览有结果后开放确认清空与取消按钮
        page_with_preview = build_page(
            enabled=True,
            use_index=True,
            workers=8,
            cache_enabled=True,
            tasks=_sample_tasks(),
            cache_stats_by_task={},
            broken_items=[],
            strm_preview={"count": 3, "files": ["/a.strm", "/b.strm", "/c.strm"], "truncated": False},
        )
        apis_after = [
            (n.get("events") or {}).get("click", {}).get("api")
            for n in _walk_nodes(page_with_preview)
            if n["component"] == "VBtn"
        ]
        assert f"{PLUGIN_API_PREFIX}/strm/clear" in apis_after
        assert f"{PLUGIN_API_PREFIX}/page/confirm/cancel" in apis_after

    def test_action_notice_and_last_run_stats_render(self):
        page = build_page(
            enabled=True,
            use_index=True,
            workers=8,
            cache_enabled=True,
            tasks=_sample_tasks(),
            cache_stats_by_task={},
            broken_items=[],
            last_run_stats={"t_movie": {"created": 12, "skipped": 100, "elapsed": 3.4, "at": "23:10:00"}},
            last_action_notice=("success", "任务「电影」连接成功", "23:10:05"),
        )
        assert page[0]["component"] == "VAlert"
        assert "[23:10:05] 任务「电影」连接成功" == page[0]["props"]["text"]
        rendered_json = json.dumps(page, ensure_ascii=False)
        assert "新增 12 / 跳过 100 · 3.4s (23:10:00)" in rendered_json


# ------------------------------------------------------------------ 插件卡片元数据一致性
class TestPluginCardMetadata:
    def test_plugin_metadata_synced_with_package_v3_json(self):
        pkg = json.loads((REPO_ROOT / "package.v3.json").read_text(encoding="utf-8"))["OpenListStrm"]
        init_src = (PLUGIN_DIR / "__init__.py").read_text(encoding="utf-8")

        for field, pkg_key in (
            ("plugin_name", "name"),
            ("plugin_desc", "description"),
            ("plugin_icon", "icon"),
            ("plugin_version", "version"),
            ("plugin_author", "author"),
        ):
            match = re.search(rf'{field}\s*=\s*"([^"]+)"', init_src)
            assert match, f"未在 __init__.py 中找到 {field}"
            assert match.group(1) == pkg[pkg_key], (
                f"{field} 与 package.v3.json[{pkg_key!r}] 不一致：{match.group(1)!r} != {pkg[pkg_key]!r}"
            )
        assert "G1deonChan" in pkg["icon"]
        assert pkg["author"] == "G1deonChan"
        assert f"v{pkg['version']}" in pkg["history"]
