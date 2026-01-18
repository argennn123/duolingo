from typing import Dict, Set, List, Optional, Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query
from jose import jwt, JWTError
from sqlalchemy.orm import Session
from sqlalchemy import func

from mysite.database.db import SessionLocal
from mysite.database.models import UserProfile, Chat, ChatMember, Message, Language, TypeChoices
from mysite.config import SECRET_KEY, ALGORITHM

chat_router = APIRouter(tags=["Chat WS"])


def _extract_token(websocket: WebSocket, token_q: Optional[str]) -> Optional[str]:
    if token_q:
        return token_q

    auth = websocket.headers.get("authorization")
    if not auth:
        return None

    parts = auth.split()
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1]
    return None


def get_user_from_token(db: Session, token: str) -> UserProfile:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username = payload.get("sub")
        if not username:
            raise JWTError("no sub")
    except JWTError:
        raise ValueError("Invalid token")

    user = db.query(UserProfile).filter(UserProfile.username == username).first()
    if not user:
        raise ValueError("User not found")
    return user


class ConnectionManager:
    def __init__(self) -> None:
        self._connections: Dict[int, Set[WebSocket]] = {}

    async def connect(self, user_id: int, websocket: WebSocket) -> None:
        # ✅ accept делаем ТОЛЬКО в chat_ws
        self._connections.setdefault(user_id, set()).add(websocket)

    def disconnect(self, user_id: int, websocket: WebSocket) -> None:
        if user_id in self._connections:
            self._connections[user_id].discard(websocket)
            if not self._connections[user_id]:
                self._connections.pop(user_id, None)

    async def send_to_user(self, user_id: int, payload: dict) -> None:
        conns = list(self._connections.get(user_id, []))
        dead: List[WebSocket] = []
        for ws in conns:
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)

        for ws in dead:
            self.disconnect(user_id, ws)

    async def broadcast_to_users(self, user_ids: List[int], payload: dict) -> None:
        for uid in set(user_ids):
            await self.send_to_user(uid, payload)


manager = ConnectionManager()


# -------- helpers --------

def get_chat(db: Session, chat_id: int) -> Optional[Chat]:
    return db.query(Chat).filter(Chat.id == chat_id).first()


def is_member(db: Session, chat_id: int, user_id: int) -> bool:
    return db.query(ChatMember).filter(
        ChatMember.chat_id == chat_id,
        ChatMember.user_id == user_id
    ).first() is not None


def get_member_row(db: Session, chat_id: int, user_id: int) -> Optional[ChatMember]:
    return db.query(ChatMember).filter(
        ChatMember.chat_id == chat_id,
        ChatMember.user_id == user_id
    ).first()


def chat_member_user_ids(db: Session, chat_id: int) -> List[int]:
    rows = db.query(ChatMember.user_id).filter(ChatMember.chat_id == chat_id).all()
    return [r[0] for r in rows]


def chat_to_dict(c: Chat) -> dict:
    return {
        "id": c.id,
        "type": c.type.value if hasattr(c.type, "value") else str(c.type),
        "language_id": c.language_id,
        "create_at": c.create_at.isoformat() if c.create_at else None,
    }


def msg_to_dict(m: Message) -> dict:
    return {
        "id": m.id,
        "chat_id": m.chat_id,
        "sender_id": m.sender_id,  # ChatMember.id
        "content": m.content,
        "created_at": m.created_at.isoformat() if m.created_at else None,
        "is_read": m.is_read,
    }


async def _reject(websocket: WebSocket, detail: str, code: int = 1008) -> None:
    # чтобы отправить json — нужно accept
    await websocket.accept()
    await websocket.send_json({"event": "error", "detail": detail})
    await websocket.close(code=code)


@chat_router.websocket("/ws/chat")
async def chat_ws(websocket: WebSocket, token: Optional[str] = Query(default=None)):
    db = SessionLocal()
    user: Optional[UserProfile] = None

    try:
        tok = _extract_token(websocket, token)
        if not tok:
            await _reject(websocket, "Missing token")
            return

        try:
            user = get_user_from_token(db, tok)
        except ValueError as e:
            await _reject(websocket, str(e))
            return

        # ✅ accept ТОЛЬКО здесь (один раз)
        await websocket.accept()
        await manager.connect(user.id, websocket)
        await websocket.send_json({"event": "connected", "user_id": user.id, "username": user.username})

        while True:
            data: Dict[str, Any] = await websocket.receive_json()
            action = data.get("action")

            # 1) PRIVATE чат
            if action == "create_private":
                language_id = data.get("language_id")
                peer_user_id = data.get("peer_user_id")

                if not isinstance(language_id, int) or not isinstance(peer_user_id, int):
                    await websocket.send_json({"event": "error", "action": action, "detail": "language_id and peer_user_id must be int"})
                    continue
                if peer_user_id == user.id:
                    await websocket.send_json({"event": "error", "action": action, "detail": "peer_user_id cannot be yourself"})
                    continue

                lang_exists = db.query(Language.id).filter(Language.id == language_id).first()
                peer_exists = db.query(UserProfile.id).filter(UserProfile.id == peer_user_id).first()
                if not lang_exists or not peer_exists:
                    await websocket.send_json({"event": "error", "action": action, "detail": "language or peer user not found"})
                    continue

                existing = (
                    db.query(Chat)
                    .join(ChatMember, ChatMember.chat_id == Chat.id)
                    .filter(Chat.type == TypeChoices.private)
                    .filter(Chat.language_id == language_id)
                    .filter(ChatMember.user_id.in_([user.id, peer_user_id]))
                    .group_by(Chat.id)
                    .having(func.count(ChatMember.id) == 2)  # ✅ FIX
                    .first()
                )
                if existing:
                    await websocket.send_json({"event": "chat_exists", "chat": chat_to_dict(existing)})
                    continue

                c = Chat(type=TypeChoices.private, language_id=language_id)
                db.add(c)
                db.commit()
                db.refresh(c)

                db.add_all([
                    ChatMember(chat_id=c.id, user_id=user.id),
                    ChatMember(chat_id=c.id, user_id=peer_user_id),
                ])
                db.commit()

                member_ids = chat_member_user_ids(db, c.id)
                await manager.broadcast_to_users(member_ids, {"event": "chat_created", "chat": chat_to_dict(c)})
                continue

            # 2) GROUP чат
            if action == "create_group":
                language_id = data.get("language_id")
                user_ids = data.get("user_ids") or []

                if not isinstance(language_id, int):
                    await websocket.send_json({"event": "error", "action": action, "detail": "language_id must be int"})
                    continue
                if not isinstance(user_ids, list):
                    await websocket.send_json({"event": "error", "action": action, "detail": "user_ids must be list[int]"})
                    continue

                lang_exists = db.query(Language.id).filter(Language.id == language_id).first()
                if not lang_exists:
                    await websocket.send_json({"event": "error", "action": action, "detail": "language not found"})
                    continue

                clean_ids: List[int] = []
                for uid in user_ids:
                    if isinstance(uid, int) and uid > 0 and uid != user.id:
                        clean_ids.append(uid)
                all_ids = list(dict.fromkeys([user.id] + clean_ids))

                c = Chat(type=TypeChoices.group, language_id=language_id)
                db.add(c)
                db.commit()
                db.refresh(c)

                existing_users = set([r[0] for r in db.query(UserProfile.id).filter(UserProfile.id.in_(all_ids)).all()])
                members_to_add = [ChatMember(chat_id=c.id, user_id=uid) for uid in all_ids if uid in existing_users]

                db.add_all(members_to_add)
                db.commit()

                member_ids = chat_member_user_ids(db, c.id)
                await manager.broadcast_to_users(member_ids, {"event": "chat_created", "chat": chat_to_dict(c)})
                continue

            # 3) list_chats
            if action == "list_chats":
                chats = (
                    db.query(Chat)
                    .join(ChatMember, ChatMember.chat_id == Chat.id)
                    .filter(ChatMember.user_id == user.id)
                    .order_by(Chat.id.desc())
                    .all()
                )
                await websocket.send_json({"event": "chats", "items": [chat_to_dict(c) for c in chats]})
                continue

            # 4) add_members
            if action == "add_members":
                chat_id = data.get("chat_id")
                user_ids = data.get("user_ids") or []

                if not isinstance(chat_id, int) or not isinstance(user_ids, list) or not user_ids:
                    await websocket.send_json({"event": "error", "action": action, "detail": "chat_id(int) and user_ids(list[int]) required"})
                    continue

                c = get_chat(db, chat_id)
                if not c:
                    await websocket.send_json({"event": "error", "action": action, "detail": "chat not found"})
                    continue
                if c.type != TypeChoices.group:
                    await websocket.send_json({"event": "error", "action": action, "detail": "can add members only to group chat"})
                    continue
                if not is_member(db, chat_id, user.id):
                    await websocket.send_json({"event": "error", "action": action, "detail": "not a member"})
                    continue

                added: List[int] = []
                for uid in user_ids:
                    if not isinstance(uid, int) or uid <= 0:
                        continue

                    exists_user = db.query(UserProfile.id).filter(UserProfile.id == uid).first()
                    if not exists_user:
                        continue

                    already = db.query(ChatMember.id).filter(
                        ChatMember.chat_id == chat_id,
                        ChatMember.user_id == uid
                    ).first()
                    if already:
                        continue

                    db.add(ChatMember(chat_id=chat_id, user_id=uid))
                    added.append(uid)

                db.commit()

                members = chat_member_user_ids(db, chat_id)
                await manager.broadcast_to_users(members, {"event": "members_added", "chat_id": chat_id, "added_user_ids": added})
                continue

            # 5) send_message
            if action == "send_message":
                chat_id = data.get("chat_id")
                content = (data.get("content") or "").strip()

                if not isinstance(chat_id, int) or not content:
                    await websocket.send_json({"event": "error", "action": action, "detail": "chat_id(int) and content required"})
                    continue

                member = get_member_row(db, chat_id, user.id)
                if not member:
                    await websocket.send_json({"event": "error", "action": action, "detail": "not a member"})
                    continue

                m = Message(chat_id=chat_id, sender_id=member.id, content=content)
                db.add(m)
                db.commit()
                db.refresh(m)

                members = chat_member_user_ids(db, chat_id)
                await manager.broadcast_to_users(members, {"event": "message", "message": msg_to_dict(m)})
                continue

            # 6) fetch_messages
            if action == "fetch_messages":
                chat_id = data.get("chat_id")
                limit = int(data.get("limit") or 50)
                before_id = data.get("before_id")

                if not isinstance(chat_id, int):
                    await websocket.send_json({"event": "error", "action": action, "detail": "chat_id(int) required"})
                    continue

                if not is_member(db, chat_id, user.id):
                    await websocket.send_json({"event": "error", "action": action, "detail": "not a member"})
                    continue

                q = db.query(Message).filter(Message.chat_id == chat_id)
                if before_id is not None:
                    try:
                        q = q.filter(Message.id < int(before_id))
                    except Exception:
                        pass

                msgs = q.order_by(Message.id.desc()).limit(min(limit, 200)).all()
                msgs = list(reversed(msgs))

                await websocket.send_json({"event": "messages", "chat_id": chat_id, "items": [msg_to_dict(x) for x in msgs]})
                continue

            await websocket.send_json({"event": "error", "detail": f"Unknown action: {action}"})

    except WebSocketDisconnect:
        pass
    finally:
        if user is not None:
            manager.disconnect(user.id, websocket)
        db.close()
