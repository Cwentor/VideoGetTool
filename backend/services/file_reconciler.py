"""已完成文件与磁盘状态自动核对（替代手动“校验文件”按钮）。

周期性检查数据库中状态为 ``completed`` 的任务项在本地的产物是否仍然存在：
- 视频/单文件：路径必须是普通文件且大小 > 0；
- 图集：``local_path`` 指向下载目录，按目录存在且内部至少有一个非空文件判断
  （修复旧手动校验把图集目录误判为“文件不存在”的问题）。

对缺失项：
- 自动重置为 ``failed`` 并写入中文原因，方便用户直接通过“重试 / 全部失败重试”重新下载；
- 同步父任务的完成数与状态（不触发下载完成/失败通知回调）；
- 通过 WebSocket 发送 ``progress`` 类型的状态更新，前端即时刷新列表且不弹失败通知音。

后台循环仅在事件循环线程读写数据库，磁盘 stat 放到线程池执行，避免阻塞事件循环或跨线程使用连接。
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime
from typing import Any

from app.logger import get_logger
from app.models import TaskItemStatus

log = get_logger(__name__)

MISSING_FILE_REASON = "本地文件不存在或已被移动/删除，可点击重试重新下载"
EMPTY_IMAGE_DIR_REASON = "图集文件夹不存在或内容为空，可点击重试重新下载"

# 后台循环参数：启动后延迟 5 秒首跑，之后每 60 秒检查一次
INITIAL_DELAY_SECONDS: float = 5.0
INTERVAL_SECONDS: float = 60.0


def _check_one_on_disk(path: str | None, item_type: str | None) -> str | None:
    """检查单个产物是否存在，返回 None 表示正常，否则返回中文缺失原因。"""
    if not path or not path.strip():
        return MISSING_FILE_REASON
    normalized = os.path.normpath(os.path.abspath(path.strip()))
    try:
        if item_type == "image_set":
            if not os.path.isdir(normalized):
                return EMPTY_IMAGE_DIR_REASON
            with os.scandir(normalized) as it:
                for entry in it:
                    if entry.is_file() and entry.stat().st_size > 0:
                        return None
            return EMPTY_IMAGE_DIR_REASON
        if not os.path.isfile(normalized) or os.path.getsize(normalized) <= 0:
            return MISSING_FILE_REASON
    except OSError:
        return MISSING_FILE_REASON
    return None


def _sync_parent_task_stats(task_id: int) -> None:
    """同步父任务完成计数与状态（不发回调、不触发通知音）。"""
    from backend.state import ctx

    if ctx.task_repo is None or ctx.task_item_repo is None:
        return
    items = ctx.task_item_repo.get_by_task(task_id)
    if not items:
        return
    completed_count = sum(1 for it in items if it.status == "completed")
    failed_count = sum(1 for it in items if it.status == "failed")
    active_count = sum(1 for it in items if it.status in ("pending", "downloading", "paused"))

    ctx.task_repo.update_progress(
        task_id, completed_items=completed_count, total_items=len(items)
    )
    task = ctx.task_repo.get(task_id)
    old_status = task.status if task else None
    if completed_count == len(items):
        new_status = "completed"
    elif active_count == 0 and failed_count > 0:
        new_status = "failed"
    elif active_count > 0:
        new_status = "downloading"
    else:
        new_status = old_status
    if new_status and new_status != old_status:
        ctx.task_repo.update_status(task_id, new_status)


async def reconcile_completed_files(*, broadcast: bool = True) -> dict[str, Any]:
    """执行一轮已完成文件核对，返回与原 ``/download/verify`` 一致结构的结果。"""
    from backend.state import ctx

    result: dict[str, Any] = {
        "verified_count": 0,
        "missing_count": 0,
        "missing_items": [],
    }
    if ctx.task_item_repo is None:
        return result

    completed_items = [
        item
        for item in ctx.task_item_repo.get_by_status(TaskItemStatus.COMPLETED.value)
        if item.id is not None
    ]
    snapshot = [(it.id, it.local_path, it.type) for it in completed_items]

    # 磁盘 I/O 放线程池，数据库读写在当前事件循环线程执行
    reasons = await asyncio.to_thread(
        lambda: [_check_one_on_disk(p, t) for _, p, t in snapshot]
    )

    missing_updates: list[dict[str, Any]] = []
    affected_tasks: set[int] = set()
    missing_items: list[dict[str, Any]] = []
    verified_count = 0

    for (item_id, local_path, _), item, reason in zip(
        snapshot, completed_items, reasons, strict=True
    ):
        verified_count += 1
        if reason is None:
            continue
        ctx.task_item_repo.update_status(
            item_id, TaskItemStatus.FAILED.value, fail_reason=reason
        )
        affected_tasks.add(item.task_id)
        missing_items.append(
            {
                "id": item_id,
                "aweme_id": item.aweme_id,
                "title": item.title,
                "local_path": local_path,
            }
        )
        missing_updates.append(
            {
                "task_item_id": item_id,
                "downloaded_bytes": item.downloaded_bytes,
                "total_bytes": item.total_bytes,
                "progress": 0.0,
                "status": "failed",
                "aweme_id": item.aweme_id,
                "fail_reason": reason,
            }
        )
        log.warning("自动文件核对发现缺失 item_id=%s path=%r: %s", item_id, local_path, reason)

    for task_id in affected_tasks:
        _sync_parent_task_stats(task_id)

    result.update(
        {
            "verified_count": verified_count,
            "missing_count": len(missing_items),
            "missing_items": missing_items,
        }
    )

    if broadcast and missing_updates:
        from backend.api import ws as ws_router

        try:
            await ws_router.manager.broadcast(
                {
                    "type": "progress",
                    "updates": missing_updates,
                    "timestamp": datetime.now().isoformat(),
                }
            )
        except Exception:
            log.exception("广播文件缺失状态更新失败")
    return result


async def file_reconcile_loop() -> None:
    """后台定期自动核对循环（随应用关闭由 ``ctx._bg_tasks`` 取消）。"""
    await asyncio.sleep(INITIAL_DELAY_SECONDS)
    while True:
        try:
            await reconcile_completed_files(broadcast=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("后台自动文件核对异常（忽略，下轮重试）")
        await asyncio.sleep(INTERVAL_SECONDS)
