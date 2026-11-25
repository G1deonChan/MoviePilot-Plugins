"""按输出目录并发写入 STRM，同一目录遵循扫描计划的顺序。"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from threading import Lock
from typing import Callable
from uuid import uuid4


# 不同调度任务可能同时写同一目录，检查、写入和替换须一起串行化。
_DIR_LOCKS = tuple(Lock() for _ in range(256))


def _existing_names(parent: Path, count: int) -> set[str]:
    """成批识别已存在的普通条目。小批次或稀疏匹配时按文件检查。"""
    names = set()
    if count >= 8:
        try:
            with os.scandir(parent) as entries:
                for index, entry in enumerate(entries):
                    if index >= count * 2:
                        break
                    if not entry.is_symlink():
                        names.add(entry.name)
        except OSError:
            pass
    return names


def write_strm(planned: list[tuple[str, str]], *, force: bool, workers: int,
               log_error: Callable[[str], None]) -> tuple[int, int]:
    groups: dict[Path, list[tuple[str, str]]] = {}
    for target, content in planned:
        if content:
            parent, name = os.path.split(target)
            groups.setdefault(Path(parent), []).append((name, content))

    def write_directory(item):
        directory, files = item
        lock = _DIR_LOCKS[hash(os.path.abspath(directory).casefold()) % len(_DIR_LOCKS)]
        with lock:
            existing = set() if force else _existing_names(directory, len(files))
            created = skipped = 0
            tmp = None
            for name, content in files:
                if name in existing:
                    skipped += 1
                    continue
                path = directory / name
                try:
                    if not force and path.exists():
                        skipped += 1
                        continue
                    if tmp is None:
                        directory.mkdir(parents=True, exist_ok=True)
                        tmp = directory / f".openlist-{uuid4().hex}.tmp"
                    tmp.write_text(content, encoding="utf-8")
                    tmp.replace(path)
                    created += 1
                    if not force:
                        existing.add(name)
                except (OSError, ValueError) as err:
                    log_error(f"写入 strm 失败：{path} -> {err}")
                    if tmp is not None:
                        try:
                            tmp.unlink(missing_ok=True)
                        except OSError as cleanup_err:
                            log_error(f"清理 strm 临时文件失败：{tmp} -> {cleanup_err}")
                        tmp = None
            return created, skipped

    parallel = workers > 1 and len(groups) > 1
    with (ThreadPoolExecutor(max_workers=workers) if parallel else nullcontext()) as pool:
        counts = pool.map(write_directory, groups.items()) if pool else map(write_directory, groups.items())
        created = skipped = 0
        for writes, skips in counts:
            created += writes
            skipped += skips
        return created, skipped
