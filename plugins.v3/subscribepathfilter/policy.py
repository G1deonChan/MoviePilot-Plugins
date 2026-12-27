"""Path rules and conservative, per-episode history reconciliation. No MP imports."""
import posixpath
from dataclasses import dataclass, field


def field_of(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def canonical(path):
    path = str(path or "")
    if not path.startswith("/") or "\x00" in path:
        return ""
    return posixpath.normpath("/" + path.lstrip("/"))


class Rules:
    def __init__(self, paths):
        roots = []
        for raw in paths.splitlines():
            raw = raw.strip()
            if not raw or raw.startswith("#"):
                continue
            root = canonical(raw)
            if not root or root == "/" or ".." in raw.split("/") or "*" in raw:
                raise ValueError("请填写绝对目录，禁止根目录、通配符和上级目录")
            if root not in roots:
                roots.append(root)
        if not roots:
            raise ValueError("请填写至少一个屏蔽目录")
        self.roots = tuple(roots)

    def blocked(self, path):
        path = canonical(path)
        return any(path == root or path.startswith(root + "/") for root in self.roots)

    def ignore_transfer(self, data):
        # The actual destination wins when a file is moved out of a blocked tree.
        info = data.get("transferinfo")
        dest = field_of(field_of(info, "target_item"), "path")
        if dest:
            return self.blocked(dest)
        directory = field_of(field_of(info, "target_diritem"), "path")
        return self.blocked(directory or field_of(data.get("fileitem"), "path"))

    def ignore_item(self, item):
        # Emby can merge multiple physical versions into a single item.
        paths = [item.get("Path")]
        sources = item.get("MediaSources") or []
        paths.extend(field_of(src, "Path") for src in sources)
        if any(canonical(path) and not self.blocked(path) for path in paths):
            return False
        if not any(canonical(path) for path in paths):
            raise ValueError("缺少可验证的 Emby 文件路径")
        if any(not canonical(p) for p in paths[1:]):
            raise ValueError("Emby 版本路径不完整")
        return True


@dataclass
class Scope:
    # Local to one subscription operation. Never cache evidence across requests.
    removed: set = field(default_factory=set)
    ids: dict = field(default_factory=dict)
    failed: bool = False


def inspected_progress(sub, episodes, rules):
    """Identify uncorroborated note entries. A missing item alone is never evidence."""
    if sub.best_version or sub.type != "电视剧" or not sub.total_episode:
        return []
    protected = sub.episode_priority or {}
    candidates = []
    for number in sub.note or []:
        if not str(number).isdigit():
            continue
        ep = int(number)
        if not (int(sub.start_episode or 1) <= ep <= int(sub.total_episode)):
            continue
        if int(protected.get(str(ep), protected.get(ep, 0)) or 0) > 0:
            continue
        bucket = episodes.get(ep) or episodes.get(str(ep))
        if not bucket or field_of(bucket, "download"):
            continue
        files = field_of(bucket, "library") or []
        if files and all(not field_of(f, "server") and
                         rules.blocked(field_of(f, "file_path")) for f in files):
            candidates.append(ep)
    return sorted(set(candidates))


def progress_patch(sub, remove):
    remove = set(remove)
    remaining = [n for n in sub.note or [] if int(n) not in remove]
    if len(remaining) == len(sub.note or []):
        return {}
    target = int(sub.total_episode) - int(sub.start_episode or 1) + 1
    missing = int(sub.lack_episode or 0)
    if target <= 0 or not 0 <= missing <= target:
        raise ValueError("订阅集数不一致")
    return {"note": remaining, "lack_episode": min(target, missing + len(remove))}
