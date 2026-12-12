"""Integration tests against an isolated schema in a real test PostgreSQL."""
import os
import uuid
import pytest
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from fastapi.testclient import TestClient
from crm.app import create_app
from crm.database import connect,migrate
from crm.security import password_hash

KEY="local-test-key-123456789"
AUTH="agent-test-key-987654321"
PASSWORD="test-password-12345"


@pytest.fixture
def database(monkeypatch):
    url=os.getenv("CRM_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set CRM_TEST_DATABASE_URL to run PostgreSQL integration tests")
    schema="crm_test_"+uuid.uuid4().hex
    with psycopg.connect(url,autocommit=True) as db:
        db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    monkeypatch.setenv("DATABASE_URL",make_conninfo(url,options="-c search_path="+schema))
    monkeypatch.setenv("CRM_API_KEY",KEY)
    monkeypatch.setenv("CRM_AUTH_API_KEY",AUTH)
    monkeypatch.setenv("CRM_COOKIE_SECURE","true")
    monkeypatch.setenv("CRM_COMPANY_ID","456")
    try:
        migrate()
        with connect() as db:
            db.execute("INSERT INTO users(login,password_hash,role) VALUES (%s,%s,'admin')",
                       ("admin",password_hash(PASSWORD)))
        yield
    finally:
        with psycopg.connect(url,autocommit=True) as db:
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def sign_in(client,name):
    r=client.post("/api/login",json={"login":name,"password":PASSWORD})
    assert r.status_code==200,r.text
    return {"X-CSRF-Token":r.json()["csrf_token"]}


def create_agent(client,headers,name,phone,telegram):
    r=client.post("/api/agents",headers=headers,json={
        "login":name,"full_name":name,"phone":phone,"telegram_id":telegram,"password":PASSWORD,
    })
    assert r.status_code==201,r.text
    return r.json()


def create_client(client,headers,phone,agent_id=None):
    data={"full_name":"<script>Тест</script>","phone":phone}
    if agent_id is not None:
        data["agent_id"]=agent_id
    r=client.post("/api/clients",headers=headers,json=data)
    assert r.status_code==201,r.text
    return r.json()


def send(client,agent,phone,note="Тема: Встреча"):
    return client.post("/public/client/add-note",json={
        "key":KEY,"user_phone":agent,"client_phone":phone,"note":note,
    })


def test_crud_scope_archive_and_persistence(database):
    with TestClient(create_app(),base_url="https://testserver") as admin:
        assert admin.get("/api/clients").status_code==401
        h=sign_in(admin,"admin")
        assert admin.post("/api/agents",json={}).status_code==403
        a=create_agent(admin,h,"Agent A","79991234567",100001)
        b=create_agent(admin,h,"Agent B","79991110000",None)
        assert admin.get("/api/agents/by-telegram/100001").status_code==401
        assert admin.get("/api/agents/by-telegram/100001",headers={"Authorization":"Bearer "+AUTH}).json()["phone"]==a["phone"]
        assert admin.patch(f"/api/agents/{b['id']}",headers=h,json={"telegram_id":100001}).status_code==409
        c=create_client(admin,h,"79990000000",a["id"])
        other=create_client(admin,h,"79997654321",b["id"])
        assert admin.get("/clients",params={"agent_id":""}).status_code==200
        assert admin.post("/api/clients",headers=h,json={"full_name":"Duplicate","phone":"+7 (999) 000-00-00","agent_id":a["id"]}).status_code==409
        with TestClient(create_app(),base_url="https://testserver") as agent:
            ah=sign_in(agent,"Agent A")
            assert agent.get("/api/agents").status_code==403
            assert [x["id"] for x in agent.get("/api/clients").json()["clients"]]==[c["id"]]
            assert agent.get(f"/api/clients/{other['id']}").status_code==404
            assert agent.patch(f"/api/clients/{c['id']}",headers=ah,json={"agent_id":b["id"]}).status_code==403
            new=create_client(agent,ah,"79990000001")
            assert new["agent_id"]==a["id"]
            wrong=send(agent,a["phone"],other["phone"])
            assert wrong.status_code==404
            assert wrong.json()["error"]["error_code"]=="no_client_by_phone"
            saved=send(agent,a["phone"],c["phone"],"<script>alert(1)</script>")
            assert saved.status_code==201,saved.text
            assert saved.json()=={"status":"success","data":{"status":"success","agent":{
                "id":a["id"],"company_id":456,"full_name":"Agent A"},
                "client_id":c["id"],"message":"Заметка добавлена!"}}
            page=agent.get(f"/clients/{c['id']}")
            assert "&lt;script&gt;" in page.text and "<script>" not in page.text
            assert agent.delete(f"/api/clients/{c['id']}",headers=ah).status_code==204
            assert agent.get(f"/api/clients/{c['id']}").status_code==404
            assert send(agent,a["phone"],c["phone"]).status_code==404
            assert admin.get(f"/api/clients/{c['id']}/notes").json()["notes"][0]["agent_id"]==a["id"]
            assert admin.post(f"/api/clients/{c['id']}/restore",headers=h).status_code==204
            assert admin.patch(f"/api/clients/{c['id']}",headers=h,json={"agent_id":b["id"]}).status_code==200
            assert agent.get(f"/api/clients/{c['id']}").status_code==404
            assert admin.delete(f"/api/agents/{a['id']}",headers=h).status_code==204
            assert agent.get("/api/me").status_code==401
            assert admin.get("/api/agents/by-telegram/100001",headers={"Authorization":"Bearer "+AUTH}).status_code==404
    with TestClient(create_app(),base_url="https://testserver") as restarted:
        sign_in(restarted,"admin")
        notes=restarted.get(f"/api/clients/{c['id']}/notes").json()["notes"]
        assert len(notes)==1 and notes[0]["agent_full_name"]=="Agent A"
        assert restarted.get(f"/api/clients/{c['id']}").json()["agent_id"]==b["id"]
        assert restarted.get(f"/api/agents/{a['id']}").json()["active"] is False


def test_legacy_errors(database):
    with TestClient(create_app(),base_url="https://testserver") as client:
        for body,status,code in [
            ({},403,"no_key"),
            ({"key":"wrong"},400,"bad_key"),
            ({"key":KEY},400,"empty_note"),
            ({"key":KEY,"note":"x"},400,"niether_phone_nor_address"),
            ({"key":KEY,"note":"x","client_phone":"79990000000"},404,"no_user_by_phone"),
        ]:
            r=client.post("/public/client/add-note",json=body)
            assert r.status_code==status
            assert r.json()["error"]["error_code"]==code
            assert r.json()["error"]==r.json()["message"]
