"""Persistent CRM, retaining the public add-note wire format."""
from contextlib import asynccontextmanager
import json
import os
import secrets
import psycopg
from fastapi import FastAPI, Request, HTTPException, Depends
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from crm.database import connect,migrate
from crm.security import COOKIE,login,identity,csrf_check,digest
from crm import domain

MAX_REQUEST_BYTES=32768
MAX_NOTE_CHARS=10000


def error(status,code,message):
    detail={"status":"error","error_code":code,"message":message}
    return JSONResponse(status_code=status,content={"status":"error","error":detail,"message":detail})


def safe_equal(a,b):
    return isinstance(a,str) and secrets.compare_digest(a.encode(),b.encode())


def save_note(payload,api_key):
    key=payload.get("key")
    if not isinstance(key,str) or not key:
        return error(403,"no_key","Ключ не указан")
    if not safe_equal(key,api_key):
        return error(400,"bad_key","Ключ не найден")
    note=payload.get("note")
    if not isinstance(note,str) or not note.strip():
        return error(400,"empty_note","Заметка не указана")
    if len(note)>MAX_NOTE_CHARS:
        return error(400,"invalid_request","Заметка слишком длинная")
    client_phone=domain.phone(payload.get("client_phone"))
    address=payload.get("client_address")
    has_address=isinstance(address,dict) and bool(address.get("street_name") and address.get("house_number"))
    if not client_phone and not has_address:
        return error(400,"niether_phone_nor_address","Не указан ни телефон клиента ни адрес")
    with connect() as db:
        agent=db.execute("""SELECT a.id,a.company_id,a.full_name FROM agents a JOIN users u ON u.id=a.user_id
                          WHERE a.phone=%s AND u.active FOR SHARE OF a,u""",
                          (domain.phone(payload.get("user_phone")),)).fetchone()
        if agent is None:
            return error(404,"no_user_by_phone","Не найден активный сотрудник с таким телефоном.")
        if not client_phone:
            return error(501,"not_implemented","Поиск по адресу еще не реализован полноценно")
        matches=db.execute("""SELECT id FROM clients WHERE phone=%s AND company_id=%s
                     AND agent_id=%s AND deleted_at IS NULL FOR UPDATE""",
                     (client_phone,agent["company_id"],agent["id"])).fetchall()
        if not matches:
            return error(404,"no_client_by_phone","Не найден клиент с таким телефоном")
        if len(matches)>1:
            return error(409,"redundant_client_by_phone","Найдено более одного клиента с таким телефоном")
        client_id=matches[0]["id"]
        db.execute("INSERT INTO notes(client_id,agent_id,agent_full_name,note) VALUES (%s,%s,%s,%s)",
                   (client_id,agent["id"],agent["full_name"],note.strip()))
    # Respond only after the transaction commits.
    return JSONResponse(status_code=201,content={"status":"success","data":{
        "status":"success","agent":agent,"client_id":client_id,"message":"Заметка добавлена!"}})


async def json_body(request):
    if request.headers.get("content-type","").split(";",1)[0].strip().lower()!="application/json":
        raise HTTPException(415,"Ожидается application/json")
    try:
        content_length=int(request.headers.get("content-length") or 0)
    except ValueError:
        raise HTTPException(400,"Некорректный Content-Length") from None
    if content_length>MAX_REQUEST_BYTES:
        raise HTTPException(413,"Слишком большой запрос")
    raw=bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw)>MAX_REQUEST_BYTES:
            raise HTTPException(413,"Слишком большой запрос")
    try:
        data=json.loads(raw)
    except (ValueError,UnicodeError):
        raise HTTPException(400,"Некорректный JSON") from None
    if not isinstance(data,dict):
        raise HTTPException(400,"Ожидается JSON-объект")
    return data


def write_identity(request: Request,user=Depends(identity)):
    csrf_check(user,request.headers.get("X-CSRF-Token"))
    return user


def issue_cookie(response,token):
    response.set_cookie(COOKIE,token,max_age=43200,httponly=True,
                        secure=os.getenv("CRM_COOKIE_SECURE","true").lower()!="false",samesite="strict")


def create_app():
    api_key=os.environ.get("CRM_API_KEY","")
    auth_key=os.environ.get("CRM_AUTH_API_KEY","")
    if min(len(api_key),len(auth_key))<16 or safe_equal(api_key,auth_key):
        raise RuntimeError("Set distinct CRM_API_KEY and CRM_AUTH_API_KEY (min 16 characters)")
    @asynccontextmanager
    async def lifespan(app):
        await run_in_threadpool(migrate)
        yield
    app=FastAPI(title="CRM",lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)

    @app.middleware("http")
    async def secure_headers(request,call_next):
        response=await call_next(request)
        response.headers["Cache-Control"]="no-store"
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["Referrer-Policy"]="no-referrer"
        response.headers["Content-Security-Policy"]="default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        return response

    @app.get("/health")
    def health():
        with connect() as db:
            db.execute("SELECT 1")
        return {"status":"ok"}

    @app.post("/public/client/add-note")
    async def add_note(request: Request):
        try:
            body=await json_body(request)
        except HTTPException as exc:
            return error(exc.status_code,"invalid_request",exc.detail)
        return await run_in_threadpool(save_note,body,api_key)

    @app.get("/api/agents/by-telegram/{telegram_id}")
    def resolve_agent(telegram_id: int,request: Request):
        if not safe_equal(request.headers.get("Authorization"),"Bearer "+auth_key):
            raise HTTPException(401,"Unauthorized")
        with connect() as db:
            row=db.execute("""SELECT a.id,a.full_name,a.phone,u.active FROM agents a JOIN users u ON u.id=a.user_id
                              WHERE a.telegram_id=%s AND u.active""",(telegram_id,)).fetchone()
        if not row:
            raise HTTPException(404,"Agent not found")
        return row

    @app.post("/api/login")
    async def api_login(request: Request):
        # Requiring JSON prevents cross-origin HTML form login CSRF.
        data=await json_body(request)
        name=domain.required(data.get("login"),"Логин",100)
        token,csrf=await run_in_threadpool(login,name,data.get("password"),request.client.host if request.client else "")
        response=JSONResponse({"csrf_token":csrf})
        issue_cookie(response,token)
        return response

    @app.post("/api/logout")
    def logout(request: Request,user=Depends(write_identity)):
        with connect() as db:
            db.execute("DELETE FROM sessions WHERE token_hash=%s",(digest(request.cookies[COOKIE]),))
        response=JSONResponse({"status":"ok"})
        response.delete_cookie(COOKIE)
        return response

    @app.get("/api/me")
    def me(user=Depends(identity)):
        return user

    @app.get("/api/agents")
    def list_agents(user=Depends(identity)):
        return {"agents":domain.agents(user)}

    @app.post("/api/agents",status_code=201)
    async def create_agent(request: Request,user=Depends(write_identity)):
        return await run_in_threadpool(domain.save_agent,user,await json_body(request))

    @app.get("/api/agents/{entity_id}")
    def get_agent(entity_id: int,user=Depends(identity)):
        return domain.agent(user,entity_id)

    @app.patch("/api/agents/{entity_id}")
    async def patch_agent(entity_id: int,request: Request,user=Depends(write_identity)):
        return await run_in_threadpool(domain.save_agent,user,await json_body(request),entity_id)

    @app.delete("/api/agents/{entity_id}",status_code=204)
    def delete_agent(entity_id: int,user=Depends(write_identity)):
        domain.save_agent(user,{"active":False},entity_id)

    @app.get("/api/clients")
    def list_clients(archive: bool=False,agent_id: int|None=None,user=Depends(identity)):
        return {"clients":domain.clients(user,archive,agent_id)}

    @app.post("/api/clients",status_code=201)
    async def create_client(request: Request,user=Depends(write_identity)):
        return await run_in_threadpool(domain.save_client,user,await json_body(request))

    @app.get("/api/clients/{entity_id}")
    def get_client(entity_id: int,user=Depends(identity)):
        return domain.client(user,entity_id)

    @app.patch("/api/clients/{entity_id}")
    async def patch_client(entity_id: int,request: Request,user=Depends(write_identity)):
        return await run_in_threadpool(domain.save_client,user,await json_body(request),entity_id)

    @app.delete("/api/clients/{entity_id}",status_code=204)
    def delete_client(entity_id: int,user=Depends(write_identity)):
        domain.archive_client(user,entity_id)

    @app.post("/api/clients/{entity_id}/restore",status_code=204)
    def restore_client(entity_id: int,user=Depends(write_identity)):
        domain.archive_client(user,entity_id,True)

    @app.get("/api/clients/{entity_id}/notes")
    def client_notes(entity_id: int,user=Depends(identity)):
        return {"notes":domain.notes(user,entity_id)}

    from crm.web import router, render, redirect

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        if request.url.path.startswith(("/api/", "/public/")):
            return JSONResponse({"detail":exc.detail},status_code=exc.status_code,headers=exc.headers)
        if exc.status_code==401 and request.url.path!="/login":
            return redirect("/login")
        return render("error",status=exc.status_code,code=exc.status_code,message=exc.detail)

    @app.exception_handler(psycopg.Error)
    async def db_error(request, exc):
        if request.url.path == "/public/client/add-note":
            return error(503,"internal_server_error","CRM временно недоступна")
        if request.url.path.startswith("/api/") or request.url.path == "/health":
            return JSONResponse({"detail":"CRM временно недоступна"},status_code=503)
        return render("error",status=503,code=503,message="CRM временно недоступна")

    app.include_router(router)
    return app
