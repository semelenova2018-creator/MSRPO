import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field

log = logging.getLogger("msrpo")
POOL = AsyncConnectionPool(os.getenv("DATABASE_URL", "postgresql://chat:chat@localhost:5432/chat"),
                           min_size=1, max_size=12, kwargs={"row_factory": dict_row}, open=False)
ES = os.getenv("ELASTIC_URL", "").rstrip("/")
EMBED = os.getenv("EMBEDDING_URL", "").rstrip("/")
INDEX = "msrpo-messages"
MESSAGE = """SELECT m.id,m.channel_id,m.user_id,m.body,m.created_at,
                        u.username,u.display_name
             FROM messages m JOIN users u ON u.id=m.user_id"""
listeners = set()


async def rows(sql, params=()):
    async with POOL.connection() as conn:
        return await (await conn.execute(sql, params)).fetchall()


def broadcast(channel_id, message_id):
    for channel, queue in tuple(listeners):
        if channel == channel_id:
            try:
                queue.put_nowait(message_id)
            except asyncio.QueueFull:
                pass  # The latest queued notification triggers a history reconciliation.


async def index_setup(client):
    response = await client.put(f"{ES}/{INDEX}", json={"mappings": {"properties": {
        "body": {"type": "text", "analyzer": "russian"}, "channel_id": {"type": "long"}
    }}})
    if response.status_code == 400 and response.json().get("error", {}).get("type") == "resource_already_exists_exception":
        return
    response.raise_for_status()
    await rows("UPDATE messages SET indexed=false WHERE indexed RETURNING id")


async def class_vector(client, text):
    response = await client.post(f"{EMBED}/embed", json={"inputs": [text]}, timeout=30)
    response.raise_for_status()
    vector = response.json()[0]
    if len(vector) != 384:
        raise ValueError("Unexpected embedding dimensions")
    return json.dumps([float(v) for v in vector])


async def search_worker():
    ready = False
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        while True:
            try:
                if ES and not ready:
                    await index_setup(client)
                    ready = True
                if ES:
                    pending = await rows("SELECT id,channel_id,body FROM messages WHERE NOT indexed ORDER BY id LIMIT 100")
                    if pending:
                        bulk = "".join(json.dumps({"index": {"_index": INDEX, "_id": str(m["id"])}}) + "\n"
                                       + json.dumps({"channel_id": m["channel_id"], "body": m["body"]}) + "\n"
                                       for m in pending)
                        res = await client.post(f"{ES}/_bulk", content=bulk, headers={"Content-Type": "application/x-ndjson"})
                        res.raise_for_status()
                        if res.json()["errors"]:
                            raise RuntimeError("Elasticsearch bulk indexing returned errors")
                        await rows("UPDATE messages SET indexed=true WHERE id=ANY(%s) RETURNING id",
                                   ([m["id"] for m in pending],))
            except (httpx.HTTPError, RuntimeError, ValueError):
                log.warning("Text indexing temporarily unavailable", exc_info=True)
                ready = False
            try:
                if EMBED:
                    pending = await rows("SELECT id,body FROM messages WHERE embedding IS NULL ORDER BY id LIMIT 32")
                    if pending:
                        res = await client.post(f"{EMBED}/embed", json={"inputs": [m["body"] for m in pending]}, timeout=30)
                        res.raise_for_status()
                        vectors = res.json()
                        if len(vectors) != len(pending) or any(len(v) != 384 for v in vectors):
                            raise ValueError("Unexpected embedding dimensions")
                        async with POOL.connection() as conn:
                            async with conn.cursor() as cur:
                                await cur.executemany("UPDATE messages SET embedding=%s::vector WHERE id=%s",
                                                      [(json.dumps(v), m["id"]) for m, v in zip(pending, vectors)])
            except (httpx.HTTPError, RuntimeError, ValueError):
                log.warning("Vector indexing temporarily unavailable", exc_info=True)
                await asyncio.sleep(5)
            await asyncio.sleep(1)


@asynccontextmanager
async def lifespan(_):
    await POOL.open(wait=True)
    async with POOL.connection() as conn:
        await conn.execute(Path(__file__).with_name("schema.sql").read_text())
    worker = asyncio.create_task(search_worker())
    try:
        yield
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker
        await POOL.close()


app = FastAPI(title="MSRPO Chat", lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")
app.add_middleware(CORSMiddleware, allow_origins=os.getenv(
    "CORS_ORIGINS", "http://localhost:5173,http://localhost,https://localhost,capacitor://localhost"
).split(","), allow_methods=["GET", "POST", "PATCH"], allow_headers=["Authorization", "Content-Type"])


class Credentials(BaseModel):
    username: str = Field(pattern=r"^[a-zA-Z0-9_]{3,30}$")
    password: str = Field(min_length=8, max_length=128)


class Profile(BaseModel):
    display_name: str = Field(min_length=1, max_length=60)
    bio: str = Field(default="", max_length=300)


class Channel(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class Message(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


def clean(text):
    text = text.strip()
    if not text:
        raise HTTPException(422, "Поле не может быть пустым")
    return text


def hash_pw(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1).hex()


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


async def issue(user_id):
    token = secrets.token_urlsafe(32)
    await rows("INSERT INTO sessions(token_hash,user_id) VALUES (%s,%s) RETURNING user_id",
               (token_hash(token), user_id))
    return {"token": token}


async def find_user(token):
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    data = await rows("""SELECT u.id,u.username,u.display_name,u.bio FROM sessions s JOIN users u ON u.id=s.user_id
                         WHERE token_hash=%s AND expires_at>now()""", (token_hash(token),))
    return data[0] if data else None


async def auth(authorization: Annotated[str | None, Header()] = None):
    user = await find_user(authorization[7:] if authorization and authorization.startswith("Bearer ") else None)
    if not user:
        raise HTTPException(401, "Войдите в чат")
    return user


User = Annotated[dict, Depends(auth)]


@app.get("/api/health")
async def health():
    await rows("SELECT 1")
    return {"status": "ok"}


@app.post("/api/register", status_code=201)
async def register(data: Credentials):
    name = data.username.lower()
    salt = secrets.token_bytes(16)
    hashed = await asyncio.to_thread(hash_pw, data.password, salt)
    try:
        [user] = await rows("INSERT INTO users(username,password_hash,display_name) VALUES (%s,%s,%s) RETURNING id",
                            (name, f"{salt.hex()}:{hashed}", name))
    except UniqueViolation:
        raise HTTPException(409, "Логин уже занят")
    return await issue(user["id"])


@app.post("/api/login")
async def login(data: Credentials):
    users = await rows("SELECT id,password_hash FROM users WHERE username=%s", (data.username.lower(),))
    salt, expected = users[0]["password_hash"].split(":") if users else ("00" * 16, "0" * 128)
    actual = await asyncio.to_thread(hash_pw, data.password, bytes.fromhex(salt))
    if not users or not hmac.compare_digest(actual, expected):
        raise HTTPException(401, "Неверный логин или пароль")
    return await issue(users[0]["id"])


@app.post("/api/logout")
async def logout(user: User, authorization: Annotated[str, Header()]):
    await rows("DELETE FROM sessions WHERE token_hash=%s AND user_id=%s RETURNING user_id",
               (token_hash(authorization[7:]), user["id"]))
    return {"ok": True}


@app.get("/api/me")
async def me(user: User):
    return user


@app.patch("/api/me")
async def update_profile(data: Profile, user: User):
    return (await rows("UPDATE users SET display_name=%s,bio=%s WHERE id=%s RETURNING id,username,display_name,bio",
                       (clean(data.display_name), data.bio.strip(), user["id"])))[0]


@app.get("/api/channels")
async def channels(user: User):
    return await rows("SELECT id,name,slug FROM channels ORDER BY id")


@app.post("/api/channels", status_code=201)
async def add_channel(data: Channel, user: User):
    return (await rows("INSERT INTO channels(name,slug) VALUES (%s,%s) RETURNING id,name,slug",
                       (clean(data.name), secrets.token_hex(8))))[0]


@app.get("/api/channels/{channel_id}/messages")
async def history(channel_id: int, user: User,
                  before: Annotated[int | None, Query(ge=1)] = None,
                  after: Annotated[int | None, Query(ge=0)] = None,
                  limit: Annotated[int, Query(ge=1, le=100)] = 50):
    where = "WHERE m.channel_id=%s"
    args = [channel_id]
    if before is not None and after is not None:
        raise HTTPException(422, "Выберите before или after")
    if after is not None:
        return await rows(f"{MESSAGE} {where} AND m.id>%s ORDER BY m.id LIMIT %s", (channel_id, after, limit))
    if before is not None:
        where += " AND m.id<%s"
        args.append(before)
    return list(reversed(await rows(f"{MESSAGE} {where} ORDER BY m.id DESC LIMIT %s", (*args, limit))))


@app.post("/api/channels/{channel_id}/messages", status_code=201)
async def send(channel_id: int, data: Message, user: User):
    body = clean(data.body)
    async with POOL.connection() as conn:
        # Keep commit order consistent with cursor order within each channel.
        if not await (await conn.execute("SELECT id FROM channels WHERE id=%s FOR UPDATE", (channel_id,))).fetchone():
            raise HTTPException(404, "Канал не найден")
        created = await (await conn.execute("""INSERT INTO messages(channel_id,user_id,body) VALUES (%s,%s,%s)
                                                RETURNING id,channel_id,user_id,body,created_at""",
                                             (channel_id, user["id"], body))).fetchone()
    broadcast(channel_id, created["id"])
    return {**created, "username": user["username"], "display_name": user["display_name"]}


@app.websocket("/api/ws/{channel_id}")
async def ws(websocket: WebSocket, channel_id: int):
    origin = websocket.headers.get("origin")
    allowed = set(os.getenv("CORS_ORIGINS", "http://localhost:5173,http://localhost,https://localhost,capacitor://localhost").split(","))
    host = websocket.headers.get("host")
    if origin and origin not in allowed and origin not in {f"http://{host}", f"https://{host}"}:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    listener = None
    tasks = set()
    try:
        token = await asyncio.wait_for(websocket.receive_text(), 5)
        if not await find_user(token) or not await rows("SELECT id FROM channels WHERE id=%s", (channel_id,)):
            await websocket.close(code=1008)
            return
        queue = asyncio.Queue(maxsize=1)
        listener = (channel_id, queue)
        listeners.add(listener)
        await websocket.send_json({"type": "ready"})
        # The client refreshes after each notification and periodically reconciles missed events.
        receive = asyncio.create_task(websocket.receive())
        notify = asyncio.create_task(queue.get())
        tasks = {receive, notify}
        loop = asyncio.get_running_loop()
        check_at = loop.time() + 30
        while True:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED,
                                         timeout=max(0, check_at - loop.time()))
            if receive in done:
                if receive.result()["type"] == "websocket.disconnect":
                    break
                tasks.discard(receive)
                receive = asyncio.create_task(websocket.receive())
                tasks.add(receive)
            if notify in done:
                await websocket.send_json({"type": "message"})
                tasks.discard(notify)
                notify = asyncio.create_task(queue.get())
                tasks.add(notify)
            if loop.time() >= check_at:
                check_at = loop.time() + 30
                if not await find_user(token):
                    await websocket.close(code=1008)
                    break
                await websocket.send_json({"type": "ping"})
    except (WebSocketDisconnect, TimeoutError, RuntimeError):
        pass
    finally:
        if listener:
            listeners.discard(listener)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


@app.get("/api/search")
async def search(user: User, q: Annotated[str, Query(min_length=1, max_length=300)],
                 channel_id: Annotated[int, Query(ge=1)],
                 mode: Annotated[str, Query(pattern="^(text|semantic)$")] = "text"):
    q = clean(q)
    if mode == "semantic":
        if not EMBED:
            raise HTTPException(503, "Семантический поиск не включён")
        try:
            async with httpx.AsyncClient(trust_env=False) as client:
                vector = await class_vector(client, q)
        except (httpx.HTTPError, ValueError, IndexError):
            raise HTTPException(503, "Сервис векторного поиска пока недоступен")
        return {"engine": "pgvector", "items": await rows(
            f"{MESSAGE} WHERE m.channel_id=%s AND m.embedding IS NOT NULL ORDER BY m.embedding <=> %s::vector LIMIT 30",
            (channel_id, vector))}
    if ES:
        try:
            async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
                response = await client.post(f"{ES}/{INDEX}/_search", json={"size": 30, "query": {"bool": {
                    "filter": [{"term": {"channel_id": channel_id}}], "must": [{"match": {"body": q}}]
                }}})
                response.raise_for_status()
                ids = [int(hit["_id"]) for hit in response.json()["hits"]["hits"]]
                if ids:
                    matches = await rows(f"{MESSAGE} WHERE m.channel_id=%s AND m.id=ANY(%s)", (channel_id, ids))
                    found = {m["id"]: m for m in matches}
                    return {"engine": "elasticsearch", "items": [found[i] for i in ids if i in found]}
        except httpx.HTTPError:
            pass
    return {"engine": "postgresql", "items": await rows(
        f"{MESSAGE} WHERE m.channel_id=%s AND strpos(lower(m.body), lower(%s))>0 ORDER BY m.id DESC LIMIT 30",
        (channel_id, q))}
