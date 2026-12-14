"""AI 问答记录存在服务端：NOTE_OUTPUT_DIR/<task_id>_chat.json。

原来问答记录只存在浏览器的 localStorage，服务端算完回答直接返回、不保存：
浏览器断开（iOS 切到后台、锁屏）回答就丢了，模型费用照付；无痕窗口、换设备也看不到记录。
现在服务端是唯一来源：提问先落盘（用户消息 + 一条 pending 的回答），回答在独立线程里生成，
和 HTTP 连接无关，生成完写回同一条消息。浏览器只要重新拉一次记录就能看到。

删除笔记（/api/delete_note 删 <task_id>*）会一起删掉这个文件。
"""
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

NOTE_OUTPUT_DIR = Path(os.getenv("NOTE_OUTPUT_DIR", "note_results"))

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
# 本进程里正在生成的回答 id。文件里是 pending、但不在这里的，说明生成它的进程已经没了（容器重启）
_running: set[str] = set()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _lock(task_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(task_id, threading.Lock())


def _path(task_id: str) -> Path:
    return NOTE_OUTPUT_DIR / f"{task_id}_chat.json"


def _read(task_id: str) -> list[dict]:
    try:
        data = json.loads(_path(task_id).read_text(encoding="utf-8"))
        return data.get("messages", []) if isinstance(data, dict) else []
    except FileNotFoundError:
        return []
    except Exception:
        return []


def _write(task_id: str, messages: list[dict]) -> None:
    path = _path(task_id)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"version": 1, "messages": messages}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load(task_id: str) -> list[dict]:
    """读取记录；进程重启前没生成完的回答标成 failed。"""
    with _lock(task_id):
        messages = _read(task_id)
        changed = False
        for m in messages:
            if m.get("status") == "pending" and m.get("id") not in _running:
                m["status"] = "failed"
                m["error"] = "服务重启，回答生成被中断"
                m["finished_at"] = now_iso()
                changed = True
        if changed:
            _write(task_id, messages)
        return messages


def append(task_id: str, *new_messages: dict) -> list[dict]:
    with _lock(task_id):
        messages = _read(task_id)
        messages.extend(new_messages)
        _write(task_id, messages)
        return messages


def update(task_id: str, message_id: str, **fields) -> Optional[dict]:
    """更新一条消息；记录已被清空（找不到这条）时什么也不做。"""
    with _lock(task_id):
        messages = _read(task_id)
        for m in messages:
            if m.get("id") == message_id:
                m.update(fields)
                _write(task_id, messages)
                return m
        return None


def clear(task_id: str) -> None:
    with _lock(task_id):
        _path(task_id).unlink(missing_ok=True)


def mark_running(message_id: str) -> None:
    _running.add(message_id)


def mark_done(message_id: str) -> None:
    _running.discard(message_id)
