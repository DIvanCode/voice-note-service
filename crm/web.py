"""Server-rendered monochrome UI. Mutations share the API domain layer."""
import os
import secrets
from pathlib import Path
from urllib.parse import parse_qs
from fastapi import APIRouter, Request, HTTPException, Depends
from fastapi.responses import HTMLResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.concurrency import run_in_threadpool
from crm import domain
from crm.database import connect
from crm.security import COOKIE, identity, login, csrf_check, digest, admin

router=APIRouter()
templates=Environment(loader=FileSystemLoader(Path(__file__).with_name("templates")),
                      autoescape=select_autoescape(("html",)))
templates.filters["date"]=lambda d: d.strftime("%d.%m.%Y, %H:%M UTC") if d else "—"


def render(page,user=None,status=200,**data):
    return HTMLResponse(templates.get_template(page+".html").render(user=user,**data),status_code=status)


def redirect(path):
    return RedirectResponse(path,status_code=303)


def secure_cookie():
    return os.getenv("CRM_COOKIE_SECURE","true").lower()!="false"


def current(request: Request):
    return identity(request)


async def form(request):
    if request.headers.get("content-type","").split(";",1)[0].strip().lower()!="application/x-www-form-urlencoded":
        raise HTTPException(415,"Ожидается HTML-форма")
    body=bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body)>32768:
            raise HTTPException(413,"Слишком большой запрос")
    try:
        values=parse_qs(body.decode(),keep_blank_values=True,max_num_fields=30)
    except (ValueError,UnicodeError):
        raise HTTPException(400,"Некорректная форма") from None
    if any(len(v)!=1 for v in values.values()):
        raise HTTPException(400,"Повторяющиеся поля")
    return {k:v[0] for k,v in values.items()}


async def authorized_form(request,user):
    data=await form(request)
    csrf_check(user,data.pop("csrf",None))
    return data


@router.get("/")
def home():
    return redirect("/clients")


@router.get("/notes")
def old_notes():
    return redirect("/clients")


@router.get("/login")
def login_page():
    token=secrets.token_urlsafe(32)
    response=render("login",login_csrf=token)
    response.set_cookie("crm_login_csrf",token,max_age=600,httponly=True,secure=secure_cookie(),samesite="strict")
    return response


@router.post("/login")
async def login_submit(request: Request):
    data=await form(request)
    token=request.cookies.get("crm_login_csrf","")
    supplied=data.get("csrf","")
    if not token or not secrets.compare_digest(token.encode(),supplied.encode()):
        raise HTTPException(403,"Обновите страницу входа")
    try:
        name=domain.required(data.get("login"),"Логин",100)
        session,_=await run_in_threadpool(login,name,data.get("password"),request.client.host if request.client else "")
    except HTTPException as exc:
        return render("login",status=exc.status_code,login_csrf=token,error=exc.detail)
    response=redirect("/clients")
    response.set_cookie(COOKIE,session,max_age=43200,httponly=True,secure=secure_cookie(),samesite="strict")
    response.delete_cookie("crm_login_csrf")
    return response


@router.post("/logout")
async def logout(request: Request,user=Depends(current)):
    await authorized_form(request,user)
    def revoke():
        with connect() as db:
            db.execute("DELETE FROM sessions WHERE token_hash=%s",(digest(request.cookies[COOKIE]),))
    await run_in_threadpool(revoke)
    response=redirect("/login")
    response.delete_cookie(COOKIE)
    return response


@router.get("/clients")
def client_list(q: str="",agent_id: str="",user=Depends(current)):
    agent_id=domain.positive(agent_id,"Ответственный агент",True)
    rows=domain.clients(user,agent_id=agent_id)
    if q.strip():
        term=q.strip().casefold()
        number="".join(c for c in term if c.isdigit())
        rows=[r for r in rows if term in r["full_name"].casefold() or (number and number in r["phone"])]
    options=domain.agents(user) if user["role"]=="admin" else []
    return render("clients",user,rows=rows,q=q,options=options,agent_id=agent_id,archive=False)


@router.get("/archive")
def archive(user=Depends(current)):
    admin(user)
    return render("clients",user,rows=domain.clients(user,True),q="",options=[],agent_id=None,archive=True)


def client_form(user,row=None,error=None,status=200):
    options=domain.agents(user) if user["role"]=="admin" else []
    return render("client_form",user,status=status,row=row or {},options=options,error=error)


@router.get("/clients/new")
def new_client(user=Depends(current)):
    return client_form(user)


@router.post("/clients/new")
async def create_client(request: Request,user=Depends(current)):
    data=await authorized_form(request,user)
    try:
        row=await run_in_threadpool(domain.save_client,user,data)
    except HTTPException as exc:
        return await run_in_threadpool(client_form,user,data,exc.detail,exc.status_code)
    return redirect("/clients/"+str(row["id"]))


@router.get("/clients/{entity_id}")
def client_detail(entity_id: int,user=Depends(current)):
    row=domain.client(user,entity_id)
    return render("client",user,row=row,notes=domain.notes(user,entity_id))


@router.get("/clients/{entity_id}/edit")
def edit_client(entity_id: int,user=Depends(current)):
    row=domain.client(user,entity_id)
    if row["deleted_at"]:
        raise HTTPException(409,"Сначала восстановите клиента")
    return client_form(user,row)


@router.post("/clients/{entity_id}/edit")
async def update_client(entity_id: int,request: Request,user=Depends(current)):
    data=await authorized_form(request,user)
    try:
        row=await run_in_threadpool(domain.save_client,user,data,entity_id)
    except HTTPException as exc:
        if exc.status_code in (403,404):
            raise
        return await run_in_threadpool(client_form,user,{**data,"id":entity_id},exc.detail,exc.status_code)
    return redirect("/clients/"+str(row["id"]))


@router.get("/clients/{entity_id}/delete")
def confirm_client(entity_id: int,user=Depends(current)):
    row=domain.client(user,entity_id)
    return render("confirm",user,title="Удалить клиента?",name=row["full_name"],
                  message="Клиент переместится в архив. Все заметки сохранятся.",
                  action=f"/clients/{entity_id}/delete",back=f"/clients/{entity_id}",button="Удалить")


@router.post("/clients/{entity_id}/delete")
async def delete_client(entity_id: int,request: Request,user=Depends(current)):
    await authorized_form(request,user)
    await run_in_threadpool(domain.archive_client,user,entity_id)
    return redirect("/clients")


@router.post("/clients/{entity_id}/restore")
async def restore_client(entity_id: int,request: Request,user=Depends(current)):
    await authorized_form(request,user)
    await run_in_threadpool(domain.archive_client,user,entity_id,True)
    return redirect("/clients/"+str(entity_id))


@router.get("/agents")
def agent_list(q: str="",user=Depends(current)):
    rows=domain.agents(user)
    if q.strip():
        term=q.strip().casefold()
        rows=[r for r in rows if term in r["full_name"].casefold() or term in r["phone"] or term in r["login"].casefold()]
    return render("agents",user,rows=rows,q=q)


@router.get("/agents/new")
def new_agent(user=Depends(current)):
    admin(user)
    return render("agent_form",user,row={"active":True})


def agent_form_data(data):
    data["active"]=data.get("active")=="true"
    return data


@router.post("/agents/new")
async def create_agent(request: Request,user=Depends(current)):
    admin(user)
    data=agent_form_data(await authorized_form(request,user))
    try:
        row=await run_in_threadpool(domain.save_agent,user,data)
    except HTTPException as exc:
        data.pop("password",None)
        return render("agent_form",user,status=exc.status_code,row=data,error=exc.detail)
    return redirect("/agents/"+str(row["id"]))


@router.get("/agents/{entity_id}")
def agent_detail(entity_id: int,user=Depends(current)):
    row=domain.agent(user,entity_id)
    return render("agent",user,row=row,clients=domain.clients(user,agent_id=entity_id))


@router.get("/agents/{entity_id}/edit")
def edit_agent(entity_id: int,user=Depends(current)):
    return render("agent_form",user,row=domain.agent(user,entity_id))


@router.post("/agents/{entity_id}/edit")
async def update_agent(entity_id: int,request: Request,user=Depends(current)):
    admin(user)
    data=agent_form_data(await authorized_form(request,user))
    try:
        row=await run_in_threadpool(domain.save_agent,user,data,entity_id)
    except HTTPException as exc:
        if exc.status_code in (403,404):
            raise
        data.pop("password",None)
        return render("agent_form",user,status=exc.status_code,row={**data,"id":entity_id},error=exc.detail)
    return redirect("/agents/"+str(row["id"]))


@router.get("/agents/{entity_id}/delete")
def confirm_agent(entity_id: int,user=Depends(current)):
    row=domain.agent(user,entity_id)
    return render("confirm",user,title="Деактивировать агента?",name=row["full_name"],
                  message="Вход в CRM и доступ к боту будут закрыты. Клиенты и заметки сохранятся.",
                  action=f"/agents/{entity_id}/delete",back=f"/agents/{entity_id}",button="Деактивировать")


@router.post("/agents/{entity_id}/delete")
async def deactivate_agent(entity_id: int,request: Request,user=Depends(current)):
    await authorized_form(request,user)
    await run_in_threadpool(domain.save_agent,user,{"active":False},entity_id)
    return redirect("/agents/"+str(entity_id))


@router.get("/profile")
def profile(user=Depends(current)):
    details={}
    if user["agent_id"]:
        with connect() as db:
            details=db.execute("SELECT full_name,phone,telegram_id FROM agents WHERE id=%s",(user["agent_id"],)).fetchone()
    return render("profile",user,details=details)


@router.post("/profile")
async def password_change(request: Request,user=Depends(current)):
    data=await authorized_form(request,user)
    if data.get("new")!=data.get("repeat"):
        raise HTTPException(422,"Пароли не совпадают")
    await run_in_threadpool(domain.change_password,user,data.get("current"),data.get("new"))
    response=redirect("/login")
    response.delete_cookie(COOKIE)
    return response
