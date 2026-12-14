import re
import threading
import time
import uuid

from fastapi import APIRouter, BackgroundTasks
from pydantic import BaseModel

from app.services import chat_history

from app.services.chat_service import chat as chat_service
from app.services.vector_store import VectorStoreManager
from app.utils.logger import get_logger
from app.utils.response import ResponseWrapper as R

logger = get_logger(__name__)

router = APIRouter()

# 索引状态追踪: task_id -> "indexing" | "indexed" | "failed"
_index_status: dict[str, str] = {}


class IndexRequest(BaseModel):
    task_id: str


class ChatMessage(BaseModel):
    role: str
    content: str


TASK_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class ClearRequest(BaseModel):
    task_id: str


class AskRequest(BaseModel):
    task_id: str
    question: str
    history: list[ChatMessage] = []
    provider_id: str
    model_name: str


def _do_index(task_id: str):
    """后台执行索引任务。"""
    try:
        _index_status[task_id] = "indexing"
        store = VectorStoreManager()
        store.index_task(task_id)
        _index_status[task_id] = "indexed"
        logger.info(f"索引完成: {task_id}")
    except Exception as e:
        _index_status[task_id] = "failed"
        logger.error(f"索引失败: {task_id}, {e}")


@router.post("/chat/index")
def index_task(data: IndexRequest, background_tasks: BackgroundTasks):
    """触发后台索引，立即返回。"""
    if _index_status.get(data.task_id) == "indexing":
        return R.success(msg="正在索引中")

    # 如果已经索引过，直接返回
    store = VectorStoreManager()
    if store.is_indexed(data.task_id):
        _index_status[data.task_id] = "indexed"
        return R.success(msg="已完成索引")

    _index_status[data.task_id] = "indexing"
    background_tasks.add_task(_do_index, data.task_id)
    return R.success(msg="开始索引")


@router.get("/chat/status")
def chat_status(task_id: str):
    """返回索引状态：idle / indexing / indexed / failed。"""
    try:
        # 优先检查内存状态
        status = _index_status.get(task_id)
        if status:
            return R.success(data={"status": status, "indexed": status == "indexed"})

        # 内存没有记录，检查持久化
        store = VectorStoreManager()
        indexed = store.is_indexed(task_id)
        if indexed:
            _index_status[task_id] = "indexed"
        return R.success(data={"status": "indexed" if indexed else "idle", "indexed": indexed})
    except Exception as e:
        logger.error(f"查询索引状态失败: {e}")
        return R.success(data={"status": "idle", "indexed": False})


def _answer(task_id: str, answer_id: str, question: str, history: list[dict], provider_id: str, model_name: str):
    """在独立线程里生成回答并写回记录。和发起提问的 HTTP 连接无关：浏览器断开它也照样跑完、保存。"""
    started = time.time()
    try:
        result = chat_service(
            task_id=task_id,
            question=question,
            history=history,
            provider_id=provider_id,
            model_name=model_name,
        )
        usage = result.get("usage") or {}
        chat_history.update(
            task_id, answer_id,
            status="done", content=result["answer"], sources=result.get("sources", []),
            usage=usage, seconds=round(time.time() - started, 1), finished_at=chat_history.now_iso(),
        )
        logger.info(f"Chat done: task_id={task_id}, model={model_name}, {time.time() - started:.1f}s, "
                    f"calls={usage.get('calls')}, in={usage.get('prompt_tokens')}, out={usage.get('completion_tokens')}")
    except Exception as e:
        logger.error(f"Chat 问答失败: {e}", exc_info=True)
        chat_history.update(
            task_id, answer_id,
            status="failed", error=str(e), seconds=round(time.time() - started, 1),
            finished_at=chat_history.now_iso(),
        )
    finally:
        chat_history.mark_done(answer_id)


@router.get("/chat/history")
def get_history(task_id: str):
    """服务端保存的问答记录（含还在生成的 pending 回答）。"""
    if not TASK_ID.match(task_id):
        return R.error(msg="非法的 task_id", code=400)
    return R.success(data={"messages": chat_history.load(task_id)})


@router.post("/chat/clear")
def clear_history(data: ClearRequest):
    if not TASK_ID.match(data.task_id):
        return R.error(msg="非法的 task_id", code=400)
    chat_history.clear(data.task_id)
    return R.success(data={"task_id": data.task_id})


@router.post("/chat/ask")
def ask_question(data: AskRequest):
    """基于笔记内容的 RAG 问答。

    问题和一条 pending 回答先写进服务端记录，回答在独立线程里生成；这个请求只是等它做完再返回。
    浏览器中途断开不影响生成和保存，重新拉 /chat/history 就能看到。
    """
    if not TASK_ID.match(data.task_id):
        return R.error(msg="非法的 task_id", code=400)

    stored = [m for m in chat_history.load(data.task_id) if m.get("status", "done") == "done"]
    if stored:
        history = [{"role": m["role"], "content": m["content"]} for m in stored]
    else:
        # 服务端还没有记录（这个功能上线前的对话只在浏览器里）：用浏览器带来的历史当上下文
        history = [{"role": m.role, "content": m.content} for m in data.history]

    now = chat_history.now_iso()
    question = {"id": uuid.uuid4().hex, "role": "user", "content": data.question, "status": "done", "created_at": now}
    answer = {"id": uuid.uuid4().hex, "role": "assistant", "content": "", "status": "pending",
              "provider_id": data.provider_id, "model_name": data.model_name, "created_at": now}
    if not stored and data.history:
        # 把浏览器里的旧对话一并存到服务端，之后任何设备都能看到
        legacy = [{"id": uuid.uuid4().hex, "role": m.role, "content": m.content, "status": "done", "created_at": now}
                  for m in data.history]
        chat_history.append(data.task_id, *legacy, question, answer)
    else:
        chat_history.append(data.task_id, question, answer)

    chat_history.mark_running(answer["id"])
    worker = threading.Thread(
        target=_answer, name=f"chat-{answer['id'][:8]}", daemon=True,
        args=(data.task_id, answer["id"], data.question, history, data.provider_id, data.model_name),
    )
    worker.start()
    worker.join()

    messages = chat_history.load(data.task_id)
    final = next((m for m in messages if m.get("id") == answer["id"]), None)
    if final and final.get("status") == "failed":
        return R.error(msg=f"问答失败: {final.get('error')}", data={"messages": messages})
    return R.success(data={"message": final, "messages": messages})
