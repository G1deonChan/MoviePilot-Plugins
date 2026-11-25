"""MoviePilot 插件弹窗（配置页 `get_form` 与详情页 `get_page`）UI 构建器。

本模块仅生成纯数据结构的 Vuetify 3 JSON 配置，不依赖 MoviePilot 宿主运行时，
便于在单元测试中直接校验渲染契约：

- **配置页（FormRender.vue）**：
  - 仅使用 Vuetify 全局注册组件（不混用原始 HTML 标签，避免 Vue `resolveComponent` 警告）；
  - 节点不混用 `text` 与 `content`（FormRender 中二者互斥）；
  - 事件处理器统一用 Vue 3 标准的 `onClick`（而非小写 `onclick`）；
  - 字符串 prop 不与 `model` 键名重名（避免被 FormRender 静默绑定为 model 字段）。
- **详情页（PageRender.vue）**：
  - 卡片标题通过 `content` / 顶层 `text` 渲染（Vuetify 3 的 `VCardTitle` 无 `props.text`）；
  - 按钮动作统一通过 `events.click` 调用插件 API（PageRender 不执行 `props.onclick` 字符串），
    自动享有 MoviePilot 原生进度弹窗与页内无刷新重载；
  - 危险删除动作（清理失效项、清空全部 STRM）全部采用页内两步确认，无需依赖浏览器 `confirm()`。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from .scanner import DEFAULT_WORKERS, parse_rules
from .strmutil import (
    DEFAULT_DOWNLOAD_EXT,
    DEFAULT_SKIP_DIRS,
    DEFAULT_SKIP_FILES,
    DEFAULT_VIDEO_EXT,
)
from .tasks import TaskConfig

PLUGIN_API_PREFIX = "plugin/OpenListStrm"

_MONOSPACE_FONT = (
    "font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;"
)


# ------------------------------------------------------------------ 通用构建辅助
def _col(md: int, content: List[dict], *, cols: int = 12, extra_props: Optional[dict] = None) -> dict:
    props: Dict[str, Any] = {"cols": cols, "md": md}
    if extra_props:
        props.update(extra_props)
    return {"component": "VCol", "props": props, "content": content}


def _form_title_label(text: str) -> dict:
    """在 FormRender 中呈现高对比度标题文字（仅用 Vuetify 注册组件）。"""
    return {
        "component": "VLabel",
        "props": {
            "style": "opacity: 1; color: inherit; font-weight: 600; cursor: pointer;",
        },
        "text": text,
    }


def _form_api_click(method: str, path: str, *, confirm_msg: str = "", default_msg: str = "操作完成") -> str:
    """生成 FormRender `onClick` 处理器（调用 MoviePilotAPI）。"""
    api_path = f"{PLUGIN_API_PREFIX}/{path.lstrip('/')}"
    call = (
        f"window.MoviePilotAPI.get('{api_path}')"
        if method.upper() == "GET"
        else f"window.MoviePilotAPI.post('{api_path}', {{}})"
    )
    guard = f"if (!confirm('{confirm_msg}')) return; " if confirm_msg else ""
    return (
        "function(e) { "
        + guard
        + call
        + f".then(function(r) {{ alert(r && r.message ? r.message : '{default_msg}') }})"
        + ".catch(function(err) { console.error(err); alert('请求失败，请查看日志') }) }"
    )


def _page_btn(
    text: str,
    *,
    api: str,
    method: str = "POST",
    params: Optional[dict] = None,
    color: str = "primary",
    variant: str = "tonal",
    icon: str = "",
    size: str = "default",
    block: bool = False,
    disabled: bool = False,
) -> dict:
    """构造 PageRender 按钮（通过 `events.click` 触发原生加载与页内刷新）。"""
    props: Dict[str, Any] = {
        "color": color,
        "variant": variant,
        "size": size,
    }
    if icon:
        props["prepend-icon"] = icon
    if block:
        props["block"] = True
    if disabled:
        props["disabled"] = True

    node: Dict[str, Any] = {
        "component": "VBtn",
        "props": props,
        "text": text,
    }
    if not disabled and api:
        node["events"] = {
            "click": {
                "api": f"{PLUGIN_API_PREFIX}/{api.lstrip('/')}",
                "method": method.upper(),
                "params": params or {},
            }
        }
    return node


def _page_card(
    title: str,
    body: List[dict],
    *,
    icon: str = "",
    icon_color: str = "primary",
    badge_text: str = "",
    badge_color: str = "secondary",
    actions: Optional[List[dict]] = None,
    variant: str = "outlined",
) -> dict:
    """构造详情页卡片，保证标题在 Vuetify 3 中正确可见。"""
    title_content: List[dict] = []
    if icon:
        title_content.append({
            "component": "VIcon",
            "props": {"icon": icon, "size": "small", "color": icon_color, "class": "me-2"},
        })
    title_content.append({"component": "span", "text": title})
    if badge_text:
        title_content.append({"component": "VSpacer"})
        title_content.append({
            "component": "VChip",
            "props": {"size": "small", "variant": "tonal", "color": badge_color},
            "text": badge_text,
        })

    card_body: List[dict] = list(body) or [
        {"component": "div", "props": {"class": "text-body-2 text-medium-emphasis py-2"}, "text": "暂无数据"}
    ]
    if actions:
        card_body.append({"component": "VDivider", "props": {"class": "my-3"}})
        card_body.append({
            "component": "VRow",
            "props": {"dense": True},
            "content": actions,
        })

    return {
        "component": "VCard",
        "props": {"variant": variant, "class": "mb-4"},
        "content": [
            {
                "component": "VCardTitle",
                "props": {"class": "d-flex align-center text-subtitle-1 font-weight-bold pb-2"},
                "content": title_content,
            },
            {"component": "VCardText", "content": card_body},
        ],
    }


def _stat_card(title: str, value: str, subtitle: str, *, icon: str, color: str) -> dict:
    """详情页顶部 KPI 概览小卡。"""
    return _col(
        3,
        [
            {
                "component": "VCard",
                "props": {"variant": "tonal", "color": color, "class": "h-100"},
                "content": [
                    {
                        "component": "VCardText",
                        "props": {"class": "pa-3"},
                        "content": [
                            {
                                "component": "div",
                                "props": {"class": "d-flex align-center justify-space-between mb-1"},
                                "content": [
                                    {
                                        "component": "span",
                                        "props": {"class": "text-caption text-medium-emphasis"},
                                        "text": title,
                                    },
                                    {
                                        "component": "VIcon",
                                        "props": {"icon": icon, "size": "small", "color": color},
                                    },
                                ],
                            },
                            {
                                "component": "div",
                                "props": {"class": "text-h6 font-weight-bold"},
                                "text": value,
                            },
                            {
                                "component": "div",
                                "props": {"class": "text-caption text-medium-emphasis mt-1 text-truncate"},
                                "text": subtitle,
                            },
                        ],
                    }
                ],
            }
        ],
        cols=6,
    )


def _display_host(url: str) -> str:
    if not url:
        return "未配置地址"
    parsed = urlsplit(url)
    return parsed.netloc or url


# ------------------------------------------------------------------ 配置页（get_form）
def build_form(
    *,
    tasks: Sequence[TaskConfig] = (),
    download_enabled: bool = True,
    use_index: bool = True,
    workers: int = DEFAULT_WORKERS,
    cache_enabled: bool = True,
) -> Tuple[List[dict], Dict[str, Any]]:
    """构造 MoviePilot 配置弹窗（`get_form`）结构与默认值。"""
    enabled_count = sum(1 for t in tasks if t.enabled)
    task_badge = (
        f"已配置 {len(tasks)} 个（启用 {enabled_count}）"
        if tasks
        else "尚未配置任务"
    )
    task_badge_color = "primary" if enabled_count > 0 else "secondary"

    download_badge = "字幕下载已开启" if download_enabled else "仅生成 STRM"
    perf_mode = "索引优先" if use_index else "并发遍历"
    cache_tag = " · 缓存开" if cache_enabled else ""
    perf_badge = f"{perf_mode} · {workers} 线程{cache_tag}"

    form: List[dict] = [
        {
            "component": "VForm",
            "content": [
                # ---------------- 基础开关栏 ----------------
                {
                    "component": "VCard",
                    "props": {"variant": "tonal", "class": "mb-4"},
                    "content": [
                        {
                            "component": "VCardText",
                            "props": {"class": "py-2"},
                            "content": [
                                {
                                    "component": "VRow",
                                    "props": {"dense": True, "align": "center"},
                                    "content": [
                                        _col(4, [{"component": "VSwitch", "props": {"model": "enabled", "label": "启用插件"}}]),
                                        _col(4, [{"component": "VSwitch", "props": {"model": "onlyonce", "label": "保存后立即运行一次"}}]),
                                        _col(4, [{"component": "VSwitch", "props": {"model": "notify", "label": "发送运行通知"}}]),
                                    ],
                                }
                            ],
                        }
                    ],
                },

                # ---------------- 任务列表（核心配置） ----------------
                {
                    "component": "VCard",
                    "props": {"variant": "outlined", "class": "mb-4"},
                    "content": [
                        {
                            "component": "VCardTitle",
                            "props": {"class": "d-flex align-center flex-wrap ga-2 pb-1"},
                            "content": [
                                {"component": "VIcon", "props": {"icon": "mdi-playlist-play", "size": "small", "color": "primary"}},
                                _form_title_label("任务列表"),
                                {"component": "VSpacer"},
                                {
                                    "component": "VChip",
                                    "props": {"size": "small", "variant": "tonal", "color": task_badge_color},
                                    "text": task_badge,
                                },
                            ],
                        },
                        {
                            "component": "VCardText",
                            "props": {"class": "pt-2"},
                            "content": [
                                {
                                    "component": "VRow",
                                    "props": {"dense": True},
                                    "content": [
                                        _col(12, [{
                                            "component": "VTextarea",
                                            "props": {
                                                "model": "tasks",
                                                "label": "每行一个任务（| 分隔，# 开头为注释）",
                                                "rows": 7,
                                                "auto-grow": True,
                                                "max-rows": 14,
                                                "style": _MONOSPACE_FONT,
                                                "placeholder": (
                                                    "电影 | https://openlist.example.com | openlist-xxxx | /EmbyCloud/电影#/volume1/video/strm | 30 4 * * *\n"
                                                    "动漫 | https://ani.example.com | admin:密码 | /Ani#/volume1/video/anistrm | * * * * * | detect"
                                                ),
                                                "hint": "格式：任务名 | OpenList地址 | Token或账号:密码 | 远端路径#本地目录 | 执行周期 | 选项(force,detect,off)",
                                                "persistent-hint": True,
                                            },
                                        }]),
                                    ],
                                },
                                {
                                    "component": "VRow",
                                    "props": {"dense": True, "class": "mt-2"},
                                    "content": [
                                        _col(4, [{
                                            "component": "VBtn",
                                            "props": {
                                                "color": "primary",
                                                "variant": "tonal",
                                                "prepend-icon": "mdi-play",
                                                "block": True,
                                                "onClick": _form_api_click("GET", "run", default_msg="已触发全部任务执行"),
                                            },
                                            "text": "立即执行全部任务",
                                        }]),
                                        _col(4, [{
                                            "component": "VBtn",
                                            "props": {
                                                "color": "info",
                                                "variant": "tonal",
                                                "prepend-icon": "mdi-lan-connect",
                                                "block": True,
                                                "onClick": _form_api_click("GET", "test", default_msg="连接测试完成"),
                                            },
                                            "text": "测试连接",
                                        }]),
                                        _col(4, [{
                                            "component": "VBtn",
                                            "props": {
                                                "color": "secondary",
                                                "variant": "tonal",
                                                "prepend-icon": "mdi-magnify-scan",
                                                "block": True,
                                                "onClick": _form_api_click(
                                                    "POST",
                                                    "broken/scan",
                                                    default_msg="检测完成，请点击左下角「查看数据」查看清单",
                                                ),
                                            },
                                            "text": "检测失效 STRM",
                                        }]),
                                    ],
                                },
                                {
                                    "component": "VExpansionPanels",
                                    "props": {"variant": "accordion", "class": "mt-3"},
                                    "content": [
                                        {
                                            "component": "VExpansionPanel",
                                            "content": [
                                                {
                                                    "component": "VExpansionPanelTitle",
                                                    "content": [
                                                        {"component": "VIcon", "props": {"icon": "mdi-help-circle-outline", "size": "small", "class": "me-2", "color": "info"}},
                                                        _form_title_label("查看任务语法与选项说明"),
                                                    ],
                                                },
                                                {
                                                    "component": "VExpansionPanelText",
                                                    "content": [
                                                        {
                                                            "component": "VAlert",
                                                            "props": {
                                                                "type": "info",
                                                                "variant": "tonal",
                                                                "density": "compact",
                                                                "style": "white-space: pre-line;",
                                                                "text": (
                                                                    "任务名 | OpenList地址 | Token或账号:密码 | 扫描规则 | 执行周期 | 选项\n"
                                                                    "· 前 4 段必填，后 2 段可省略（默认每天 04:30）\n"
                                                                    "· 扫描规则：OpenList路径#本地输出目录[#包含正则[#排除正则]]，多条用 ; 分隔\n"
                                                                    "· 执行周期：支持标准 5 段（* * * * *）或 6 段 crontab，各任务独立调度\n"
                                                                    "· 可选选项（逗号分隔）：force 强制覆盖、detect 完成后检测失效、off 暂不启用\n"
                                                                    "· 支持多实例：每行可填写不同的 OpenList 地址与凭据；# 开头为注释"
                                                                ),
                                                            },
                                                        }
                                                    ],
                                                },
                                            ],
                                        }
                                    ],
                                },
                            ],
                        },
                    ],
                },

                # ---------------- 进阶配置（按主题折叠） ----------------
                {
                    "component": "VExpansionPanels",
                    "props": {"variant": "accordion", "multiple": True},
                    "content": [
                        # 1. 文件处理与过滤规则
                        {
                            "component": "VExpansionPanel",
                            "content": [
                                {
                                    "component": "VExpansionPanelTitle",
                                    "content": [
                                        {"component": "VIcon", "props": {"icon": "mdi-file-cog-outline", "size": "small", "class": "me-2", "color": "primary"}},
                                        _form_title_label("文件处理与过滤规则"),
                                        {"component": "VSpacer"},
                                        {
                                            "component": "VChip",
                                            "props": {"size": "x-small", "variant": "tonal", "color": "info", "class": "me-2"},
                                            "text": download_badge,
                                        },
                                    ],
                                },
                                {
                                    "component": "VExpansionPanelText",
                                    "content": [
                                        {
                                            "component": "VAlert",
                                            "props": {
                                                "type": "info",
                                                "variant": "tonal",
                                                "density": "compact",
                                                "class": "mb-4",
                                                "text": "视频扩展名生成 .strm（指向云盘直链）；下载扩展名保存为本地文件（默认仅下载字幕，避免覆盖 MoviePilot 刮削的 NFO/封面）；其余自动忽略。",
                                            },
                                        },
                                        {
                                            "component": "VRow",
                                            "props": {"align": "center"},
                                            "content": [
                                                _col(6, [{"component": "VSwitch", "props": {"model": "download_enabled", "label": "启用附属文件下载（字幕等）"}}]),
                                                _col(6, [{
                                                    "component": "VTextField",
                                                    "props": {
                                                        "model": "download_max_files",
                                                        "label": "单次最多下载文件数",
                                                        "type": "number",
                                                        "min": 0,
                                                        "placeholder": "0",
                                                        "disabled": "{{ !download_enabled }}",
                                                        "hint": "0 表示不限；首次全量下载较多时可设 500 分批完成",
                                                        "persistent-hint": True,
                                                    },
                                                }]),
                                            ],
                                        },
                                        {
                                            "component": "VRow",
                                            "content": [
                                                _col(6, [{
                                                    "component": "VTextField",
                                                    "props": {
                                                        "model": "video_ext",
                                                        "label": "生成 STRM 的扩展名",
                                                        "placeholder": ".mp4,.mkv,.ts,.iso",
                                                        "hint": f"留空使用内置默认（{len(DEFAULT_VIDEO_EXT)} 种视频格式）",
                                                        "persistent-hint": True,
                                                    },
                                                }]),
                                                _col(6, [{
                                                    "component": "VTextField",
                                                    "props": {
                                                        "model": "download_ext",
                                                        "label": "下载为本地文件的扩展名",
                                                        "placeholder": ".srt,.ass,.ssa,.sub,.vtt",
                                                        "disabled": "{{ !download_enabled }}",
                                                        "hint": f"留空使用内置默认（{len(DEFAULT_DOWNLOAD_EXT)} 种字幕格式）",
                                                        "persistent-hint": True,
                                                    },
                                                }]),
                                            ],
                                        },
                                        {
                                            "component": "VRow",
                                            "content": [
                                                _col(6, [{
                                                    "component": "VTextarea",
                                                    "props": {
                                                        "model": "skip_dirs",
                                                        "label": "额外跳过的目录名（可选）",
                                                        "rows": 2,
                                                        "placeholder": "我的备份目录\n临时下载",
                                                        "hint": f"一行一个或逗号分隔。已内置跳过 {len(DEFAULT_SKIP_DIRS)} 类垃圾目录与隐藏目录",
                                                        "persistent-hint": True,
                                                    },
                                                }]),
                                                _col(6, [{
                                                    "component": "VTextarea",
                                                    "props": {
                                                        "model": "skip_files",
                                                        "label": "额外跳过的文件名（可选，支持 * ?）",
                                                        "rows": 2,
                                                        "placeholder": "*广告*\n*.txt\nsample.*",
                                                        "hint": f"已内置跳过 {len(DEFAULT_SKIP_FILES)} 类临时文件、广告与推广文件",
                                                        "persistent-hint": True,
                                                    },
                                                }]),
                                            ],
                                        },
                                    ],
                                },
                            ],
                        },

                        # 2. 性能加速与目录树缓存
                        {
                            "component": "VExpansionPanel",
                            "content": [
                                {
                                    "component": "VExpansionPanelTitle",
                                    "content": [
                                        {"component": "VIcon", "props": {"icon": "mdi-speedometer", "size": "small", "class": "me-2", "color": "success"}},
                                        _form_title_label("性能加速与目录树缓存"),
                                        {"component": "VSpacer"},
                                        {
                                            "component": "VChip",
                                            "props": {"size": "x-small", "variant": "tonal", "color": "success", "class": "me-2"},
                                            "text": perf_badge,
                                        },
                                    ],
                                },
                                {
                                    "component": "VExpansionPanelText",
                                    "content": [
                                        {
                                            "component": "VAlert",
                                            "props": {
                                                "type": "info",
                                                "variant": "tonal",
                                                "density": "compact",
                                                "class": "mb-4",
                                                "text": "优先查询 OpenList 搜索索引（一次获取整棵子树），索引未就绪时自动回退至并发遍历与按 mtime 持久化的目录树缓存。",
                                            },
                                        },
                                        {
                                            "component": "VRow",
                                            "props": {"align": "center"},
                                            "content": [
                                                _col(6, [{"component": "VSwitch", "props": {"model": "use_index", "label": "优先使用 OpenList 搜索索引"}}]),
                                                _col(6, [{
                                                    "component": "VTextField",
                                                    "props": {
                                                        "model": "workers",
                                                        "label": "并发线程数（1–32）",
                                                        "type": "number",
                                                        "min": 1,
                                                        "max": 32,
                                                        "placeholder": str(DEFAULT_WORKERS),
                                                        "hint": f"默认 {DEFAULT_WORKERS}。控制远端遍历与本地 STRM 按目录写入并发；填 1 退回串行",
                                                        "persistent-hint": True,
                                                    },
                                                }]),
                                            ],
                                        },
                                        {
                                            "component": "VRow",
                                            "props": {"align": "center"},
                                            "content": [
                                                _col(4, [{"component": "VSwitch", "props": {"model": "cache_enabled", "label": "启用目录树缓存"}}]),
                                                _col(5, [{
                                                    "component": "VTextField",
                                                    "props": {
                                                        "model": "cache_ttl_hours",
                                                        "label": "缓存最长有效时长（小时）",
                                                        "type": "number",
                                                        "min": 0,
                                                        "placeholder": "0",
                                                        "disabled": "{{ !cache_enabled }}",
                                                        "hint": "仅遍历回退路径生效；0 表示只依赖目录 mtime",
                                                        "persistent-hint": True,
                                                    },
                                                }]),
                                                _col(3, [{
                                                    "component": "VBtn",
                                                    "props": {
                                                        "color": "warning",
                                                        "variant": "tonal",
                                                        "prepend-icon": "mdi-database-remove",
                                                        "block": True,
                                                        "onClick": _form_api_click(
                                                            "POST",
                                                            "cache/clear",
                                                            confirm_msg="确定清空目录树缓存？下次走遍历路径时将重新扫描。",
                                                            default_msg="目录树缓存已清空",
                                                        ),
                                                    },
                                                    "text": "清空缓存",
                                                }]),
                                            ],
                                        },
                                    ],
                                },
                            ],
                        },

                        # 3. 失效 STRM 清理策略
                        {
                            "component": "VExpansionPanel",
                            "content": [
                                {
                                    "component": "VExpansionPanelTitle",
                                    "content": [
                                        {"component": "VIcon", "props": {"icon": "mdi-broom", "size": "small", "class": "me-2", "color": "warning"}},
                                        _form_title_label("失效 STRM 清理策略"),
                                        {"component": "VSpacer"},
                                        {
                                            "component": "VChip",
                                            "props": {"size": "x-small", "variant": "tonal", "color": "warning", "class": "me-2"},
                                            "text": "安全模式",
                                        },
                                    ],
                                },
                                {
                                    "component": "VExpansionPanelText",
                                    "content": [
                                        {
                                            "component": "VAlert",
                                            "props": {
                                                "type": "warning",
                                                "variant": "tonal",
                                                "density": "compact",
                                                "class": "mb-4",
                                                "text": "安全模式：保存配置与定时任务均不会删除任何文件。以下开关仅在「查看数据」详情页手动确认清理时生效。",
                                            },
                                        },
                                        {
                                            "component": "VRow",
                                            "content": [
                                                _col(4, [{"component": "VSwitch", "props": {"model": "cleanup_delete_strm", "label": "删除失效 STRM"}}]),
                                                _col(4, [{"component": "VSwitch", "props": {"model": "cleanup_delete_hardlinks", "label": "同时删除硬链接"}}]),
                                                _col(4, [{"component": "VSwitch", "props": {"model": "cleanup_delete_records", "label": "同时删除转移记录"}}]),
                                            ],
                                        },
                                    ],
                                },
                            ],
                        },
                    ],
                },
            ],
        }
    ]

    default_model: Dict[str, Any] = {
        "enabled": False,
        "onlyonce": False,
        "notify": False,
        "video_ext": "",
        "download_ext": "",
        "skip_dirs": "",
        "skip_files": "",
        "download_enabled": True,
        "download_max_files": 0,
        "workers": DEFAULT_WORKERS,
        "use_index": True,
        "cache_enabled": True,
        "cache_ttl_hours": 0,
        "tasks": "",
        "cleanup_delete_strm": True,
        "cleanup_delete_hardlinks": False,
        "cleanup_delete_records": False,
    }
    return form, default_model


# ------------------------------------------------------------------ 详情页（get_page）
def build_page(
    *,
    enabled: bool,
    use_index: bool,
    workers: int,
    cache_enabled: bool,
    tasks: Sequence[TaskConfig],
    cache_stats_by_task: Dict[str, dict],
    broken_items: Sequence[dict],
    broken_display_limit: int = 50,
    cleanup_delete_strm: bool = True,
    cleanup_delete_hardlinks: bool = False,
    cleanup_delete_records: bool = False,
    last_run_stats: Optional[Dict[str, dict]] = None,
    last_action_notice: Optional[Tuple[str, str, str]] = None,
    pending_confirm: str = "",
    strm_preview: Optional[dict] = None,
) -> List[dict]:
    """构造 MoviePilot 详情弹窗（`get_page`）结构。"""
    last_run_stats = last_run_stats or {}
    elements: List[dict] = []

    # 1. 最近一次页内操作反馈提示条
    if last_action_notice:
        notice_type, notice_text, notice_time = last_action_notice
        prefix = f"[{notice_time}] " if notice_time else ""
        elements.append({
            "component": "VAlert",
            "props": {
                "type": notice_type if notice_type in ("success", "info", "warning", "error") else "info",
                "variant": "tonal",
                "density": "compact",
                "class": "mb-4",
                "text": f"{prefix}{notice_text}",
            },
        })

    # 2. 顶部 4 张状态概览卡
    enabled_tasks = sum(1 for t in tasks if t.enabled)
    total_rules = sum(len(parse_rules(t.rules)[0]) for t in tasks)
    total_dirs = sum(int(cache_stats_by_task.get(t.id, {}).get("dirs", 0)) for t in tasks)
    total_entries = sum(int(cache_stats_by_task.get(t.id, {}).get("entries", 0)) for t in tasks)
    total_kb = round(sum(float(cache_stats_by_task.get(t.id, {}).get("size_kb", 0.0)) for t in tasks), 1)
    broken_count = len(broken_items)

    cleanup_scopes: List[str] = []
    if cleanup_delete_strm:
        cleanup_scopes.append("STRM")
    if cleanup_delete_hardlinks:
        cleanup_scopes.append("硬链接")
    if cleanup_delete_records:
        cleanup_scopes.append("转移记录")
    scope_summary = "清理范围：" + (" / ".join(cleanup_scopes) if cleanup_scopes else "仅检测不删除")

    elements.append({
        "component": "VRow",
        "props": {"dense": True, "class": "mb-4"},
        "content": [
            _stat_card(
                "运行状态",
                "已启用" if enabled else "已停用",
                f"{'索引优先' if use_index else '并发遍历'} · {workers} 线程",
                icon="mdi-power",
                color="success" if enabled else "secondary",
            ),
            _stat_card(
                "任务数量",
                f"{enabled_tasks} / {len(tasks)}",
                f"共 {total_rules} 条扫描规则",
                icon="mdi-playlist-check",
                color="primary",
            ),
            _stat_card(
                "目录树缓存",
                f"{total_dirs} 目录",
                f"{total_entries} 条目 · {total_kb} KB" if cache_enabled else "缓存已关闭",
                icon="mdi-database-outline",
                color="info",
            ),
            _stat_card(
                "待处理失效项",
                f"{broken_count} 项",
                scope_summary,
                icon="mdi-alert-circle-outline" if broken_count else "mdi-check-circle-outline",
                color="warning" if broken_count else "success",
            ),
        ],
    })

    # 3. 任务概览卡片
    elements.append(
        _page_card(
            "任务概览",
            _build_task_table(tasks, last_run_stats),
            icon="mdi-playlist-play",
            icon_color="primary",
            badge_text=f"{enabled_tasks} 个运行中",
            badge_color="primary" if enabled_tasks else "secondary",
            actions=[
                _col(6, [
                    _page_btn(
                        "立即执行全部任务",
                        api="run",
                        method="GET",
                        color="primary",
                        icon="mdi-play",
                        block=True,
                        disabled=enabled_tasks == 0,
                    )
                ]),
                _col(6, [
                    _page_btn(
                        "测试默认任务连接",
                        api="test",
                        method="GET",
                        color="info",
                        icon="mdi-lan-connect",
                        block=True,
                        disabled=enabled_tasks == 0,
                    )
                ]),
            ],
        )
    )

    # 4. 目录树缓存卡片
    elements.append(
        _page_card(
            "目录树缓存",
            _build_cache_table(tasks, cache_stats_by_task, cache_enabled=cache_enabled),
            icon="mdi-database-outline",
            icon_color="info",
            badge_text="已启用" if cache_enabled else "已关闭",
            badge_color="info" if cache_enabled else "secondary",
            actions=[
                _col(12, [
                    _page_btn(
                        "清空全部目录树缓存",
                        api="cache/clear",
                        method="POST",
                        color="warning",
                        icon="mdi-database-remove",
                        block=True,
                        disabled=not tasks,
                    )
                ]),
            ],
        )
    )

    # 5. 失效 STRM 检测与清理卡片
    broken_body = _build_broken_section(
        broken_items,
        limit=broken_display_limit,
        delete_strm=cleanup_delete_strm,
        delete_hardlinks=cleanup_delete_hardlinks,
        delete_records=cleanup_delete_records,
        confirming=pending_confirm == "broken_cleanup" and broken_count > 0,
        scope_summary=scope_summary,
    )
    if pending_confirm == "broken_cleanup" and broken_count > 0:
        broken_actions = [
            _col(6, [
                _page_btn(
                    f"确认清理全部 {broken_count} 个失效项（不可撤销）",
                    api="broken/cleanup",
                    method="POST",
                    color="error",
                    variant="flat",
                    icon="mdi-delete-sweep",
                    block=True,
                )
            ]),
            _col(6, [
                _page_btn(
                    "取消清理",
                    api="page/confirm/cancel",
                    method="POST",
                    color="secondary",
                    variant="tonal",
                    icon="mdi-close",
                    block=True,
                )
            ]),
        ]
    else:
        broken_actions = [
            _col(6, [
                _page_btn(
                    "① 检测失效 STRM",
                    api="broken/scan",
                    method="POST",
                    color="info",
                    icon="mdi-magnify-scan",
                    block=True,
                    disabled=not tasks,
                )
            ]),
            _col(6, [
                _page_btn(
                    f"② 清理失效项（共 {broken_count} 项）" if broken_count else "② 清理失效项（请先检测）",
                    api="page/confirm/broken_cleanup",
                    method="POST",
                    color="error",
                    icon="mdi-delete-sweep",
                    block=True,
                    disabled=broken_count == 0,
                )
            ]),
        ]

    elements.append(
        _page_card(
            "失效 STRM 检测与清理",
            broken_body,
            icon="mdi-broom",
            icon_color="warning",
            badge_text=f"发现 {broken_count} 项" if broken_count else "无失效项",
            badge_color="warning" if broken_count else "success",
            actions=broken_actions,
        )
    )

    # 6. 危险操作（清空全部 STRM，强制先预览再确认）
    preview_count = int(strm_preview.get("count", 0)) if isinstance(strm_preview, dict) else 0
    danger_body = _build_danger_section(strm_preview)
    if isinstance(strm_preview, dict) and preview_count > 0:
        danger_actions = [
            _col(4, [
                _page_btn(
                    "重新预览清单",
                    api="strm/preview",
                    method="GET",
                    color="info",
                    icon="mdi-format-list-bulleted",
                    block=True,
                )
            ]),
            _col(5, [
                _page_btn(
                    f"② 确认清空全部 {preview_count} 个 STRM（不可撤销）",
                    api="strm/clear",
                    method="POST",
                    color="error",
                    variant="flat",
                    icon="mdi-delete-forever",
                    block=True,
                )
            ]),
            _col(3, [
                _page_btn(
                    "取消",
                    api="page/confirm/cancel",
                    method="POST",
                    color="secondary",
                    variant="tonal",
                    icon="mdi-close",
                    block=True,
                )
            ]),
        ]
    else:
        danger_actions = [
            _col(6, [
                _page_btn(
                    "① 预览将被清空的 STRM",
                    api="strm/preview",
                    method="GET",
                    color="info",
                    icon="mdi-format-list-bulleted",
                    block=True,
                    disabled=not tasks,
                )
            ]),
            _col(6, [
                _page_btn(
                    "② 清空全部 STRM（请先预览）",
                    api="",
                    method="POST",
                    color="error",
                    icon="mdi-delete-forever",
                    block=True,
                    disabled=True,
                )
            ]),
        ]

    elements.append(
        _page_card(
            "危险操作",
            danger_body,
            icon="mdi-alert-outline",
            icon_color="error",
            badge_text="需先预览",
            badge_color="error",
            actions=danger_actions,
        )
    )

    return elements


def _build_task_table(tasks: Sequence[TaskConfig], last_run_stats: Dict[str, dict]) -> List[dict]:
    if not tasks:
        return [
            {
                "component": "div",
                "props": {"class": "text-body-2 text-medium-emphasis py-2"},
                "text": "尚未配置任务，请点击右下角设置按钮添加任务列表。",
            }
        ]

    body_rows: List[dict] = []
    for task in tasks:
        rules, _ = parse_rules(task.rules)
        option_chips: List[dict] = [
            {
                "component": "VChip",
                "props": {"size": "x-small", "variant": "tonal", "color": "primary", "class": "me-1"},
                "text": f"{len(rules)} 条规则",
            }
        ]
        if task.force_overwrite:
            option_chips.append({
                "component": "VChip",
                "props": {"size": "x-small", "variant": "tonal", "color": "warning", "class": "me-1"},
                "text": "强制覆盖",
            })
        if task.detect_broken:
            option_chips.append({
                "component": "VChip",
                "props": {"size": "x-small", "variant": "tonal", "color": "info", "class": "me-1"},
                "text": "自动检测",
            })

        run_info = last_run_stats.get(task.id)
        if run_info:
            last_run_text = (
                f"新增 {run_info.get('created', 0)} / 跳过 {run_info.get('skipped', 0)} · "
                f"{run_info.get('elapsed', 0)}s ({run_info.get('at', '')})"
            )
        else:
            last_run_text = "本次启动后未运行"

        body_rows.append({
            "component": "tr",
            "content": [
                {
                    "component": "td",
                    "content": [
                        {"component": "div", "props": {"class": "font-weight-medium"}, "text": task.display_name},
                        {
                            "component": "div",
                            "props": {"class": "text-caption text-medium-emphasis"},
                            "text": _display_host(task.openlist_url),
                        },
                    ],
                },
                {
                    "component": "td",
                    "content": [{
                        "component": "VChip",
                        "props": {
                            "size": "small",
                            "variant": "tonal",
                            "color": "success" if task.enabled else "secondary",
                        },
                        "text": "启用" if task.enabled else "停用",
                    }],
                },
                {
                    "component": "td",
                    "content": [{
                        "component": "code",
                        "props": {"class": "text-caption", "style": _MONOSPACE_FONT},
                        "text": task.cron or "30 4 * * * (默认)",
                    }],
                },
                {
                    "component": "td",
                    "content": option_chips,
                },
                {
                    "component": "td",
                    "props": {"class": "text-caption text-medium-emphasis"},
                    "text": last_run_text,
                },
                {
                    "component": "td",
                    "props": {"class": "text-no-wrap"},
                    "content": [
                        _page_btn(
                            "运行",
                            api=f"run/{task.id}",
                            method="GET",
                            color="primary",
                            variant="text",
                            icon="mdi-play",
                            size="small",
                            disabled=not task.enabled,
                        ),
                        _page_btn(
                            "测试",
                            api="test",
                            method="GET",
                            params={"task_id": task.id},
                            color="info",
                            variant="text",
                            icon="mdi-lan-connect",
                            size="small",
                            disabled=not task.enabled,
                        ),
                    ],
                },
            ],
        })

    return [{
        "component": "VTable",
        "props": {"density": "comfortable", "hover": True},
        "content": [
            {
                "component": "thead",
                "content": [{
                    "component": "tr",
                    "content": [
                        {"component": "th", "text": "任务 / 实例"},
                        {"component": "th", "text": "状态"},
                        {"component": "th", "text": "执行周期"},
                        {"component": "th", "text": "规则与选项"},
                        {"component": "th", "text": "最近运行"},
                        {"component": "th", "text": "操作"},
                    ],
                }],
            },
            {"component": "tbody", "content": body_rows},
        ],
    }]


def _build_cache_table(
    tasks: Sequence[TaskConfig],
    cache_stats_by_task: Dict[str, dict],
    *,
    cache_enabled: bool,
) -> List[dict]:
    if not tasks:
        return [
            {
                "component": "div",
                "props": {"class": "text-body-2 text-medium-emphasis py-2"},
                "text": "暂无缓存数据。",
            }
        ]

    rows: List[dict] = []
    for task in tasks:
        stats = cache_stats_by_task.get(task.id, {})
        rows.append({
            "component": "tr",
            "content": [
                {"component": "td", "props": {"class": "font-weight-medium"}, "text": task.display_name},
                {"component": "td", "text": f"{stats.get('dirs', 0)} 个"},
                {"component": "td", "text": f"{stats.get('entries', 0)} 条"},
                {"component": "td", "text": f"{stats.get('size_kb', 0.0)} KB"},
                {
                    "component": "td",
                    "content": [{
                        "component": "VChip",
                        "props": {
                            "size": "x-small",
                            "variant": "tonal",
                            "color": "info" if cache_enabled else "secondary",
                        },
                        "text": "按 mtime 复用" if cache_enabled else "已停用",
                    }],
                },
            ],
        })

    return [{
        "component": "VTable",
        "props": {"density": "compact", "hover": True},
        "content": [
            {
                "component": "thead",
                "content": [{
                    "component": "tr",
                    "content": [
                        {"component": "th", "text": "任务"},
                        {"component": "th", "text": "缓存目录"},
                        {"component": "th", "text": "缓存条目"},
                        {"component": "th", "text": "占用空间"},
                        {"component": "th", "text": "策略"},
                    ],
                }],
            },
            {"component": "tbody", "content": rows},
        ],
    }]


def _build_broken_section(
    broken_items: Sequence[dict],
    *,
    limit: int,
    delete_strm: bool,
    delete_hardlinks: bool,
    delete_records: bool,
    confirming: bool,
    scope_summary: str,
) -> List[dict]:
    rows: List[dict] = [
        {
            "component": "div",
            "props": {"class": "d-flex align-center flex-wrap ga-2 mb-3"},
            "content": [
                {"component": "span", "props": {"class": "text-caption text-medium-emphasis"}, "text": "当前清理范围："},
                {
                    "component": "VChip",
                    "props": {"size": "x-small", "variant": "tonal", "color": "error" if delete_strm else "secondary"},
                    "text": "删除 STRM" if delete_strm else "保留 STRM",
                },
                {
                    "component": "VChip",
                    "props": {"size": "x-small", "variant": "tonal", "color": "warning" if delete_hardlinks else "secondary"},
                    "text": "联动删硬链接" if delete_hardlinks else "保留硬链接",
                },
                {
                    "component": "VChip",
                    "props": {"size": "x-small", "variant": "tonal", "color": "warning" if delete_records else "secondary"},
                    "text": "联动删转移记录" if delete_records else "保留转移记录",
                },
            ],
        }
    ]

    if not broken_items:
        rows.append({
            "component": "div",
            "props": {"class": "text-body-2 text-medium-emphasis py-1"},
            "text": "暂无失效记录，可点击下方「① 检测失效 STRM」扫描各任务输出目录。",
        })
        return rows

    total = len(broken_items)
    shown = broken_items[:limit]
    rows.append({
        "component": "VAlert",
        "props": {
            "type": "error" if confirming else "warning",
            "variant": "tonal",
            "density": "compact",
            "class": "mb-3",
            "text": (
                f"二次确认：即将按当前策略（{scope_summary}）清理全部 {total} 个失效项，此操作不可撤销。"
                if confirming
                else (
                    f"共检测到 {total} 个失效项"
                    + (f"，下表仅展示前 {len(shown)} 项（清理时会处理全部 {total} 项）" if total > len(shown) else "")
                )
            ),
        },
    })

    table_rows: List[dict] = []
    for item in shown:
        extra: List[str] = []
        if item.get("task"):
            extra.append(str(item["task"]))
        if item.get("hardlinks"):
            extra.append(f"硬链接 {len(item['hardlinks'])}")
        if item.get("records"):
            extra.append(f"记录 {len(item['records'])}")
        table_rows.append({
            "component": "tr",
            "content": [
                {
                    "component": "td",
                    "props": {"class": "text-caption", "style": f"{_MONOSPACE_FONT} word-break: break-all;"},
                    "text": str(item.get("remote") or item.get("strm") or ""),
                },
                {
                    "component": "td",
                    "content": [{
                        "component": "VChip",
                        "props": {"size": "x-small", "variant": "tonal", "color": "warning"},
                        "text": str(item.get("reason") or "已失效"),
                    }],
                },
                {
                    "component": "td",
                    "props": {"class": "text-caption text-medium-emphasis text-no-wrap"},
                    "text": " · ".join(extra) if extra else "—",
                },
            ],
        })

    rows.append({
        "component": "VTable",
        "props": {"density": "compact", "hover": True},
        "content": [
            {
                "component": "thead",
                "content": [{
                    "component": "tr",
                    "content": [
                        {"component": "th", "text": "远端路径"},
                        {"component": "th", "text": "原因"},
                        {"component": "th", "text": "关联信息"},
                    ],
                }],
            },
            {"component": "tbody", "content": table_rows},
        ],
    })
    return rows


def _build_danger_section(strm_preview: Optional[dict]) -> List[dict]:
    body: List[dict] = [
        {
            "component": "VAlert",
            "props": {
                "type": "warning",
                "variant": "tonal",
                "density": "compact",
                "class": "mb-3",
                "text": "清空全部 STRM 会删除所有任务输出目录下的 .strm 文件（不会触碰云盘原文件）。请先预览清单确认无误后再执行。",
            },
        }
    ]
    if not isinstance(strm_preview, dict):
        return body

    count = int(strm_preview.get("count", 0))
    files = list(strm_preview.get("files") or [])[:15]
    if count == 0:
        body.append({
            "component": "VAlert",
            "props": {
                "type": "info",
                "variant": "tonal",
                "density": "compact",
                "text": "预览结果：当前输出目录下没有可清空的 .strm 文件。",
            },
        })
        return body

    body.append({
        "component": "VAlert",
        "props": {
            "type": "error",
            "variant": "tonal",
            "density": "compact",
            "class": "mb-2",
            "text": (
                f"预览结果：共 {count} 个 .strm 文件将被永久删除"
                + (f"（下方抽样显示前 {len(files)} 条）" if count > len(files) else "")
                + "。确认无误后点击下方红色按钮执行。"
            ),
        },
    })
    if files:
        body.append({
            "component": "VTable",
            "props": {"density": "compact"},
            "content": [
                {
                    "component": "tbody",
                    "content": [
                        {
                            "component": "tr",
                            "content": [{
                                "component": "td",
                                "props": {"class": "text-caption", "style": f"{_MONOSPACE_FONT} word-break: break-all;"},
                                "text": path,
                            }],
                        }
                        for path in files
                    ],
                }
            ],
        })
    return body
