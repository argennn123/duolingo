import json
from typing import Dict, Set

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session

from mysite.database.db import SessionLocal
from mysite.database.models import ChatMember, Message

ws_router = APIRouter(tags=["WebSocket Chat"])


# chat_id -> set(WebSocket)
rooms: Dict[int, Set[WebSocket]] = {}


def get_db_sync() -> Session:
    db = SessionLocal()
    try:
        return db
    finally:
        # закрывать будем вручную в нужном месте
        pass


async def broadcast(chat_id: int, payload: dict):
    """Отправка всем подключенным к комнате chat_id"""
    if chat_id not in rooms:
        return

    dead = []
    data = json.dumps(payload, ensure_ascii=False)

    for ws in rooms[chat_id]:
        try:
            await ws.send_text(data)
        except Exception:
            dead.append(ws)

    for ws in dead:
        rooms[chat_id].discard(ws)


@ws_router.websocket("/ws/chats/{chat_id}")
async def chat_ws(websocket: WebSocket, chat_id: int):
    """
    Клиент подключается к конкретному чату:
    ws://localhost:8000/ws/chats/1?user_id=5

    user_id нужен, чтобы:
    - проверить что он участник чата
    - найти chat_member.id (sender_id)
    """
    await websocket.accept()

    # 1) берём user_id из query параметров
    # (пока просто, позже заменишь на JWT token)
    user_id_str = websocket.query_params.get("user_id")
    if not user_id_str:
        await websocket.close(code=1008)
        return

    try:
        user_id = int(user_id_str)
    except ValueError:
        await websocket.close(code=1008)
        return

    db = SessionLocal()
    try:
        # 2) проверяем что пользователь участник чата
        member = (
            db.query(ChatMember)
            .filter(ChatMember.chat_id == chat_id, ChatMember.user_id == user_id)
            .first()
        )
        if not member:
            await websocket.close(code=1008)
            return

        # 3) добавляем соединение в комнату
        rooms.setdefault(chat_id, set()).add(websocket)

        await broadcast(chat_id, {
            "type": "system",
            "text": f"user {user_id} joined chat {chat_id}"
        })

        # 4) основной цикл: получаем -> сохраняем -> рассылаем
        while True:
            raw_text = await websocket.receive_text()

            # ожидаем JSON: {"content":"hello"}
            try:
                data = json.loads(raw_text)
                content = (data.get("content") or "").strip()
            except Exception:
                content = raw_text.strip()

            if not content:
                continue

            # 4.1) сохраняем в БД (sender_id = ChatMember.id)
            msg = Message(
                chat_id=chat_id,
                sender_id=member.id,
                content=content,
                is_read=False
            )
            db.add(msg)
            db.commit()
            db.refresh(msg)

            # 4.2) рассылаем всем
            await broadcast(chat_id, {
                "type": "message",
                "id": msg.id,
                "chat_id": msg.chat_id,
                "sender_id": msg.sender_id,
                "sender_user_id": user_id,
                "content": msg.content,
                "is_read": msg.is_read,
                "created_at": msg.created_at.isoformat(),
            })

    except WebSocketDisconnect:
        # 5) если вышел — убираем сокет
        rooms.get(chat_id, set()).discard(websocket)
        await broadcast(chat_id, {
            "type": "system",
            "text": f"user {user_id} left chat {chat_id}"
        })
    finally:
        db.close()
