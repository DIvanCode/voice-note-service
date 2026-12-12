"""Shared CRUD operations for the administrative API and HTML forms."""
import os
import psycopg
from fastapi import HTTPException
from crm.database import connect
from crm.security import admin, password_hash, verify


def company_id():
    return int(os.getenv("CRM_COMPANY_ID", "456"))


def phone(value):
    if not isinstance(value, str) or any(c not in "+0123456789 ()-" for c in value):
        return ""
    digits = "".join(c for c in value if c.isdigit())
    return digits if 6 <= len(digits) <= 18 else ""


def required(value, label, maximum=300):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum:
        raise HTTPException(422, f"Некорректное поле: {label}")
    return value.strip()


def positive(value, label, nullable=False):
    if value in ("", None) and nullable:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise HTTPException(422, f"Некорректное поле: {label}")
    try:
        n = int(value)
        if not 0 < n < 2**63:
            raise ValueError()
        return n
    except ValueError:
        raise HTTPException(422, f"Некорректное поле: {label}") from None


def audit(db, user, action, entity, entity_id):
    db.execute("INSERT INTO audit_events(actor_id,action,entity,entity_id) VALUES (%s,%s,%s,%s)",
               (user["id"], action, entity, entity_id))


AGENT_SELECT = """SELECT a.id,a.user_id,a.company_id,a.full_name,a.phone,a.telegram_id,
 a.created_at,a.updated_at,u.login,u.active FROM agents a JOIN users u ON a.user_id=u.id"""
CLIENT_SELECT = """SELECT c.*,a.full_name AS agent_name,
 (SELECT count(*) FROM notes n WHERE n.client_id=c.id) AS note_count
 FROM clients c JOIN agents a ON a.id=c.agent_id"""


def agents(user):
    admin(user)
    with connect() as db:
        return db.execute(AGENT_SELECT + " ORDER BY a.full_name,a.id").fetchall()


def agent(user, entity_id):
    admin(user)
    with connect() as db:
        row = db.execute(AGENT_SELECT + " WHERE a.id=%s", (entity_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Агент не найден")
        return row


def save_agent(user, data, entity_id=None):
    admin(user)
    try:
        with connect() as db:
            old = None
            if entity_id is not None:
                old = db.execute(AGENT_SELECT + " WHERE a.id=%s FOR UPDATE OF a,u", (entity_id,)).fetchone()
                if not old:
                    raise HTTPException(404, "Агент не найден")
            def val(key, default=None):
                return data.get(key, old.get(key, default) if old else default)
            full_name = required(val("full_name"), "ФИО")
            number = phone(val("phone"))
            if not number:
                raise HTTPException(422, "Некорректный телефон")
            login_name = required(val("login"), "Логин", 100)
            telegram_id = positive(val("telegram_id"), "Telegram ID", True)
            active = val("active", True)
            if type(active) is not bool:
                raise HTTPException(422, "Некорректный статус")
            pwd = data.get("password")
            if old:
                uid = old["user_id"]
                db.execute("UPDATE users SET login=%s,active=%s WHERE id=%s", (login_name,active,uid))
                if pwd:
                    db.execute("UPDATE users SET password_hash=%s WHERE id=%s", (password_hash(pwd),uid))
                if not active or pwd:
                    db.execute("DELETE FROM sessions WHERE user_id=%s", (uid,))
                db.execute("""UPDATE agents SET full_name=%s,phone=%s,telegram_id=%s,updated_at=now()
                              WHERE id=%s""", (full_name,number,telegram_id,entity_id))
            else:
                uid = db.execute("INSERT INTO users(login,password_hash,role,active) VALUES (%s,%s,'agent',%s) RETURNING id",
                                 (login_name,password_hash(pwd),active)).fetchone()["id"]
                entity_id = db.execute("""INSERT INTO agents(user_id,company_id,full_name,phone,telegram_id)
                      VALUES (%s,%s,%s,%s,%s) RETURNING id""",
                      (uid,company_id(),full_name,number,telegram_id)).fetchone()["id"]
            audit(db,user,"update" if old else "create","agent",entity_id)
            return db.execute(AGENT_SELECT + " WHERE a.id=%s", (entity_id,)).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "Логин, телефон или Telegram ID уже используется") from None


def clients(user, archive=False, agent_id=None):
    if archive:
        admin(user)
    args = []
    filters = ["c.deleted_at IS NOT NULL" if archive else "c.deleted_at IS NULL"]
    if user["role"] != "admin":
        filters.append("c.agent_id=%s")
        args.append(user["agent_id"])
    elif agent_id is not None:
        filters.append("c.agent_id=%s")
        args.append(agent_id)
    with connect() as db:
        return db.execute(CLIENT_SELECT + " WHERE " + " AND ".join(filters) + " ORDER BY c.full_name,c.id", args).fetchall()


def get_client(db, user, entity_id, lock=False):
    row = db.execute(CLIENT_SELECT + " WHERE c.id=%s" + (" FOR UPDATE OF c" if lock else ""), (entity_id,)).fetchone()
    if not row or (user["role"] != "admin" and (row["agent_id"] != user["agent_id"] or row["deleted_at"])):
        raise HTTPException(404, "Клиент не найден")
    return row


def client(user, entity_id):
    with connect() as db:
        return get_client(db,user,entity_id)


def notes(user, entity_id):
    with connect() as db:
        row = get_client(db,user,entity_id,lock=True)
        return db.execute("""SELECT id,client_id,agent_id,agent_full_name,note,type,created_at
                FROM notes WHERE client_id=%s ORDER BY created_at DESC,id DESC""", (row["id"],)).fetchall()


def save_client(user, data, entity_id=None):
    try:
        with connect() as db:
            old = get_client(db,user,entity_id,True) if entity_id is not None else None
            if old and old["deleted_at"]:
                raise HTTPException(409,"Сначала восстановите клиента")
            def val(key, default=None):
                return data.get(key,old.get(key,default) if old else default)
            full_name = required(val("full_name"), "ФИО")
            number = phone(val("phone"))
            if not number:
                raise HTTPException(422,"Некорректный телефон")
            if user["role"] == "admin":
                owner = positive(val("agent_id"),"Ответственный агент")
            else:
                owner = user["agent_id"]
                if "agent_id" in data and positive(data["agent_id"],"Ответственный агент") != owner:
                    raise HTTPException(403,"Нельзя менять ответственного агента")
            if not old or owner != old["agent_id"]:
                assigned = db.execute("""SELECT a.id FROM agents a JOIN users u ON u.id=a.user_id
                            WHERE a.id=%s AND u.active AND a.company_id=%s FOR SHARE OF a,u""",
                            (owner,company_id())).fetchone()
                if not assigned:
                    raise HTTPException(422,"Выберите активного агента")
            if old:
                db.execute("UPDATE clients SET full_name=%s,phone=%s,agent_id=%s,updated_at=now() WHERE id=%s",
                           (full_name,number,owner,entity_id))
            else:
                entity_id = db.execute("""INSERT INTO clients(agent_id,company_id,full_name,phone)
                           VALUES (%s,%s,%s,%s) RETURNING id""",
                           (owner,company_id(),full_name,number)).fetchone()["id"]
            audit(db,user,"update" if old else "create","client",entity_id)
            return get_client(db,user,entity_id)
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409,"Телефон клиента уже используется, в том числе в архиве") from None


def archive_client(user, entity_id, restore=False):
    if restore:
        admin(user)
    with connect() as db:
        row = get_client(db,user,entity_id,True)
        if restore and row["deleted_at"]:
            # An archived client may still belong to an inactive agent.
            # Admin can reassign it after restoration.
            db.execute("UPDATE clients SET deleted_at=NULL,updated_at=now() WHERE id=%s",(entity_id,))
        elif not restore and not row["deleted_at"]:
            db.execute("UPDATE clients SET deleted_at=now(),updated_at=now() WHERE id=%s",(entity_id,))
        audit(db,user,"restore" if restore else "archive","client",entity_id)


def change_password(user, current, new):
    with connect() as db:
        row = db.execute("SELECT password_hash FROM users WHERE id=%s FOR UPDATE",(user["id"],)).fetchone()
        if not row or not verify(row["password_hash"],current):
            raise HTTPException(400,"Неверный текущий пароль")
        db.execute("UPDATE users SET password_hash=%s WHERE id=%s",(password_hash(new),user["id"]))
        db.execute("DELETE FROM sessions WHERE user_id=%s",(user["id"],))
        audit(db,user,"password_change","user",user["id"])
