import json
import re

import httpx
import pytest
from httpx import ASGITransport

from bot.models.note import Note
from bot.services.crm_service import CRMError, CRMService, parse_agent_bindings
from mock_crm.app import create_app

KEY = "test-api-key-do-not-use-12345"
VIEW = "test-view-password-987654321"
AGENT = "79991234567"
CLIENT = "79990000000"


@pytest.fixture
def app():
    return create_app(api_key=KEY, view_password=VIEW)


def _note(lead=CLIENT, topic="Встреча", description="Текст"):
    return Note(lead=lead, topic=topic, description=description)


@pytest.mark.asyncio
async def test_save_and_view_requires_separate_password(app):
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://mock-crm") as client:
        payload = {"key": KEY, "note": "Тема: Встреча\n\nОписание: Договорились", "user_phone": AGENT, "client_phone": CLIENT}
        saved = await client.post("/public/client/add-note", json=payload)
        assert saved.status_code == 201
        assert saved.json() == {
            "status": "success",
            "data": {
                "status": "success",
                "agent": {"id": 123, "company_id": 456, "full_name": "Тестовый Агент"},
                "client_id": 789,
                "message": "Заметка добавлена!",
            },
        }
        assert (await client.get("/api/notes")).status_code == 401
        assert (await client.get("/notes", auth=("viewer", "bad"))).status_code == 401
        notes = await client.get("/api/notes", auth=("viewer", VIEW))
        assert notes.status_code == 200
        assert notes.json()["notes"][0]["type"] == "public"
        assert notes.json()["notes"][0]["client_full_name"] == "Тестовый Клиент"
        assert notes.json()["notes"][0]["agent_full_name"] == "Тестовый Агент"
        assert "Договорились" in notes.json()["notes"][0]["note"]
        assert notes.headers["Cache-Control"] == "no-store"
        page = await client.get("/notes", auth=("viewer", VIEW))
        assert page.status_code == 200
        assert "<th>Тип</th>" not in page.text
        assert "<th>Клиент</th>" in page.text
        assert "<th>Агент</th>" in page.text
        assert "Тестовый Клиент" in page.text
        assert "Тестовый Агент" in page.text
        assert re.search(r"\d{2}\.\d{2}\.\d{4}, \d{2}:\d{2} UTC", page.text)


@pytest.mark.asyncio
async def test_mock_rejects_and_does_not_store_invalid_requests(app):
    p = {"key": KEY, "note": "Привет", "user_phone": AGENT, "client_phone": CLIENT}
    cases = [
        ({**p, "key": ""}, 403, "no_key"),
        ({**p, "key": "wrong"}, 400, "bad_key"),
        ({**p, "note": ""}, 400, "empty_note"),
        ({**p, "client_phone": ""}, 400, "niether_phone_nor_address"),
        ({**p, "client_phone": "", "client_address": {"street_name": "Тест", "house_number": "1"}}, 501, "not_implemented"),
        ({**p, "user_phone": "79991110000"}, 404, "no_user_by_phone"),
        ({**p, "client_phone": "79990000001"}, 404, "no_client_by_phone"),
        ({**p, "client_phone": "79998887766"}, 409, "redundant_client_by_phone"),
    ]
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://mock-crm") as client:
        for body, code, error in cases:
            response = await client.post("/public/client/add-note", json=body)
            assert response.status_code == code
            body = response.json()
            assert body["status"] == "error"
            assert body["error"]["status"] == "error"
            assert body["error"]["error_code"] == error
            assert isinstance(body["error"]["message"], str)
            assert body["message"] == body["error"]
        response = await client.get("/api/notes", auth=("viewer", VIEW))
        assert response.json()["notes"] == []


@pytest.mark.asyncio
async def test_dashboard_escapes_html(app):
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://mock-crm") as client:
        r = await client.post("/public/client/add-note", json={"key": KEY, "note": "<script>alert(1)</script>", "user_phone": AGENT, "client_phone": CLIENT})
        assert r.status_code == 201
        page = await client.get("/notes", auth=("viewer", VIEW))
        assert "&lt;script&gt;" in page.text
        assert "<script>" not in page.text


@pytest.mark.asyncio
async def test_descriptive_fields_sent_to_crm_and_successful_http_500_accepted():
    calls = []

    def handler(request):
        calls.append(request)
        assert request.url.path == "/public/client/add-note"
        payload = json.loads(request.content)
        assert payload == {
            "key": KEY,
            "note": "Тема: Встреча\n\nОписание: Текст\n\nСледующий шаг: Позвонить\n\nСрок: Завтра\n\nДополнительная информация: Договор",
            "user_phone": AGENT,
            "client_phone": CLIENT,
        }
        return httpx.Response(500, json={
            "status": "success",
            "data": {
                "status": "success",
                "agent": {"id": 123, "company_id": 456, "full_name": "Тестовый Агент"},
                "client_id": 789,
                "message": "Заметка добавлена!",
            },
        })

    crm = CRMService("http://mock-crm:8000/public/client/add-note", KEY, transport=httpx.MockTransport(handler))
    await crm.create_note(Note(
        lead="+" + CLIENT, topic="Встреча", description="Текст",
        next_step="Позвонить", deadline="Завтра", additional_info="Договор",
    ), user_phone=AGENT)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_errors_are_safe_and_no_retries():
    calls = []

    def handler(request):
        calls.append(request)
        detail = {"status": "error", "error_code": "internal_server_error", "message": "secret note"}
        return httpx.Response(500, json={"status": "error", "error": detail, "message": detail})

    crm = CRMService("http://mock-crm:8000/public/client/add-note", KEY, transport=httpx.MockTransport(handler))
    with pytest.raises(CRMError) as exc:
        await crm.create_note(_note(), user_phone=AGENT)
    assert exc.value.code == "unknown_result"
    assert "secret" not in str(exc.value)
    assert len(calls) == 1


def test_agent_bindings_and_https_policy():
    assert parse_agent_bindings('{"123456": "+7 (999) 123-45-67"}') == {123456: "79991234567"}
    for value in ['{"abc":"79991234567"}', '{"123":"bad"}', '{"123":"плюс 7, 999, 123, 45, 67"}', '[]', 'garbage']:
        with pytest.raises(ValueError):
            parse_agent_bindings(value)
    with pytest.raises(ValueError):
        CRMService("http://example.com/public/client/add-note", KEY)
    with pytest.raises(ValueError):
        CRMService("https://example.com/public/client/add-note?key=secret", KEY)


@pytest.mark.asyncio
async def test_http_client_to_mock_end_to_end(app):
    crm = CRMService("http://mock-crm:8000/public/client/add-note", KEY, transport=ASGITransport(app=app))
    await crm.create_note(Note(lead=CLIENT, topic="Сделка", description="Обсудили цену"), user_phone=AGENT)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://mock-crm") as client:
        resp = await client.get("/api/notes", auth=("viewer", VIEW))
    assert len(resp.json()["notes"]) == 1
    assert "Лид:" not in resp.json()["notes"][0]["note"]
    assert "Тема: Сделка" in resp.json()["notes"][0]["note"]
    assert "Описание: Обсудили цену" in resp.json()["notes"][0]["note"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("lead", "client_id"), [
    ("плюс 7-999-765-4321", 790),
    ("«плюс 7» «999» «000» «0000»", 789),
    ("плюс 7, 999, 765, 43, 21", 790),
    ("плюс 7, 999, 000, 00, 00", 789),
    ("+7, 999, 000, 00, 00", 789),
    ('"+7" "999" "765" "43" "21"', 790),
    ("Телефон клиента: плюс семь девять девять девять семь шесть пять четыре три два один", 790),
    ("плюс семь, девять девять девять, семь шесть пять, четыре три, два один", 790),
    ("семь девять девять девять ноль нуль ноль ноль ноль ноль ноль", 789),
])
async def test_transcribed_client_number_is_normalized_before_crm_lookup(app, lead, client_id):
    transport = ASGITransport(app=app)
    crm = CRMService("http://mock-crm:8000/public/client/add-note", KEY, transport=transport)

    await crm.create_note(_note(lead=lead), user_phone=AGENT)

    async with httpx.AsyncClient(transport=transport, base_url="http://mock-crm") as client:
        response = await client.get("/api/notes", auth=("viewer", VIEW))
    assert [note["client_id"] for note in response.json()["notes"]] == [client_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("lead", [
    "79990000000",
    "89990000000",
    "+7 (999) 000-00-00",
    "+79990000000",
    "«плюс 7» «999» «000» «0000»",
    "плюс 7, 999, 000, 00, 00",
    "телефон клиента плюс семь девять девять девять ноль ноль ноль ноль ноль ноль ноль",
])
async def test_synthetic_phone_not_sent_to_production_even_if_fields_change(lead):
    calls = []
    crm = CRMService(
        "https://your-crm.example/public/client/add-note",
        KEY,
        transport=httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(201)),
    )
    with pytest.raises(CRMError) as exc:
        await crm.create_note(Note(lead=lead, topic="Новая тема", description="Исправлено"), user_phone=AGENT)
    assert exc.value.code == "test_data"
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("lead", [
    "ул. Лесная, дом 10",
    "+89997654321",
    "69997654321",
    "9997654321",
    "799976543210",
    "плюс 7, 999, 765",
    "плюс 7, 999, 765, 43, 21 или плюс 7, 999, 000, 00, 00",
    "+79997654321 +79990000000",
    "плюс 7, «999, 765, 43, 21",
    "квартира 79997654321",
    "плюс семь девять девять девять семь шесть пять четыре три два",
    "семь девять девять девять семь шесть пять четыре три два один или семь девять девять девять ноль ноль ноль ноль ноль ноль ноль",
    "семь девять девять девять семь шесть пять четыре три два один семь девять девять девять ноль ноль ноль ноль ноль ноль ноль",
    "квартира семь девять девять девять семь шесть пять четыре три два один",
])
async def test_invalid_client_lead_does_not_reach_crm(lead):
    calls = []
    crm = CRMService(
        "http://mock-crm:8000/public/client/add-note",
        KEY,
        transport=httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(201)),
    )
    with pytest.raises(CRMError) as exc:
        await crm.create_note(_note(lead=lead), user_phone=AGENT)
    assert exc.value.code == "not_implemented"
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("lead", ["+79997654321", "79997654321", "89997654321", "8 (999) 765-43-21"])
async def test_non_placeholder_phone_sends_to_real_crm(lead):
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(201, json={
            "status": "success",
            "data": {
                "status": "success",
                "agent": {"id": 123, "company_id": 456, "full_name": "Тестовый Агент"},
                "client_id": 790,
                "message": "Заметка добавлена!",
            },
        })

    crm = CRMService("https://your-crm.example/public/client/add-note", KEY, transport=httpx.MockTransport(handler))
    await crm.create_note(_note(lead=lead), user_phone=AGENT)
    assert len(sent) == 1
    assert sent[0]["client_phone"] == "79997654321"


@pytest.mark.asyncio
async def test_transport_errors_are_uncertain_and_not_retried():
    calls = []

    def broken(request):
        calls.append(request)
        raise httpx.ReadTimeout("sensitive upstream exception")

    crm = CRMService("http://mock-crm:8000/public/client/add-note", KEY, transport=httpx.MockTransport(broken))
    with pytest.raises(CRMError) as exc:
        await crm.create_note(_note(), user_phone=AGENT)
    assert exc.value.code == "unknown_result"
    assert "sensitive" not in str(exc.value)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_notes_ui_escapes_client_and_agent_names_from_fixtures():
    fixtures = {
        "agents": [
            {"id": 123, "company_id": 456, "full_name": "<b>Агент</b>", "phone": AGENT, "active": True}
        ],
        "clients": [
            {"id": 789, "company_id": 456, "full_name": "<script>alert(1)</script>", "phone": CLIENT}
        ],
    }
    app = create_app(api_key=KEY, view_password=VIEW, fixtures=fixtures)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://mock-crm") as client:
        saved = await client.post("/public/client/add-note", json={
            "key": KEY, "note": "Лид: " + CLIENT + "\n\nТема: Тест",
            "user_phone": AGENT, "client_phone": CLIENT,
        })
        assert saved.status_code == 201
        page = await client.get("/notes", auth=("viewer", VIEW))
        assert "&lt;b&gt;Агент&lt;/b&gt;" in page.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text
        assert "<script>alert(1)</script>" not in page.text
        assert "<b>Агент</b>" not in page.text


@pytest.mark.asyncio
@pytest.mark.parametrize(("fields", "expected"), [
    ({}, f"Лид: {CLIENT}"),
    ({"deadline": "завтра"}, "Срок: завтра"),
    ({"description": "Есть балкон"}, "Описание: Есть балкон"),
])
async def test_save_without_topic(app, fields, expected):
    transport = ASGITransport(app=app)
    crm = CRMService("http://mock-crm:8000/public/client/add-note", KEY, transport=transport)
    await crm.create_note(Note(lead="+" + CLIENT, **fields), user_phone=AGENT)
    async with httpx.AsyncClient(transport=transport, base_url="http://mock-crm") as client:
        notes = (await client.get("/api/notes", auth=("viewer", VIEW))).json()["notes"]
    assert notes[0]["note"] == expected


@pytest.mark.asyncio
async def test_only_filled_descriptive_fields_are_included_without_lead(app):
    crm = CRMService("http://mock-crm:8000/public/client/add-note", KEY, transport=ASGITransport(app=app))
    await crm.create_note(
        Note(lead="+" + CLIENT, topic="Встреча", description="  Показ квартиры  ", next_step=None,
             deadline="  ", additional_info="Нужна парковка"),
        user_phone=AGENT,
    )
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://mock-crm") as client:
        data = (await client.get("/api/notes", auth=("viewer", VIEW))).json()
        note_text = data["notes"][0]["note"]
        assert note_text == ("Тема: Встреча"
                             + "\n\nОписание: Показ квартиры"
                             + "\n\nДополнительная информация: Нужна парковка")
        page = await client.get("/notes", auth=("viewer", VIEW))
        assert data["notes"][0]["client_id"] == 789
        assert "Лид:" not in note_text
        assert "Дополнительная информация: Нужна парковка" in page.text
        assert "Следующий шаг:" not in page.text
        assert "Срок:" not in page.text


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 201, 500])
async def test_nested_success_from_mock_saves_once(status):
    app = create_app(api_key=KEY, view_password=VIEW, success_status_code=status)
    crm = CRMService("http://mock-crm:8000/public/client/add-note", KEY, transport=ASGITransport(app=app))
    await crm.create_note(_note(), user_phone=AGENT)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://mock-crm") as client:
        notes = (await client.get("/api/notes", auth=("viewer", VIEW))).json()["notes"]
    assert len(notes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "code", "expected"), [
    (403, "no_key", "no_key"),
    (400, "bad_key", "bad_key"),
    (400, "empty_note", "empty_note"),
    (400, "niether_phone_nor_address", "niether_phone_nor_address"),
    (404, "no_user_by_phone", "no_user_by_phone"),
    (404, "no_client_by_phone", "no_client_by_phone"),
    (409, "redundant_client_by_phone", "redundant_client_by_phone"),
    (501, "not_implemented", "not_implemented"),
    (500, "internal_server_error", "unknown_result"),
    (500, "no_client_by_phone", "unknown_result"),
    (200, "no_client_by_phone", "unknown_result"),
    (400, ["malformed"], "unknown_result"),
])
async def test_nested_error_mapping(status, code, expected):
    detail = {"status": "error", "error_code": code, "message": "sensitive upstream message"}
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status, json={"status": "error", "error": detail, "message": detail})

    crm = CRMService("http://mock-crm:8000/public/client/add-note", KEY, transport=httpx.MockTransport(handler))
    with pytest.raises(CRMError) as exc:
        await crm.create_note(_note(), user_phone=AGENT)
    assert exc.value.code == expected
    assert "sensitive" not in exc.value.user_message
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {"status": "success", "agent": {"id": 123, "company_id": 456, "full_name": "Agent"}, "client_id": 789},
    {"status": "success", "data": None},
    {"status": "success", "data": {"status": "error", "agent": {"id": 123, "company_id": 456, "full_name": "Agent"}, "client_id": 789, "message": "x"}},
    {"status": "success", "data": {"status": "success", "agent": {"id": 123, "company_id": 456, "full_name": "Agent"}, "client_id": True, "message": "x"}},
    {"status": "success", "data": {"status": "success", "agent": {"id": 123, "company_id": 456, "full_name": "Agent"}, "client_id": 789}},
])
async def test_malformed_success_is_uncertain_even_with_500(payload):
    crm = CRMService("http://mock-crm:8000/public/client/add-note", KEY, transport=httpx.MockTransport(
        lambda request: httpx.Response(500, json=payload)))
    with pytest.raises(CRMError) as exc:
        await crm.create_note(_note(), user_phone=AGENT)
    assert exc.value.code == "unknown_result"


@pytest.mark.asyncio
async def test_mock_requires_new_path_and_checks_agent_before_address_search(app):
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://mock-crm") as client:
        payload = {"key": KEY, "note": "Тест", "user_phone": AGENT, "client_phone": CLIENT}
        assert (await client.post("/client/add-note", json=payload)).status_code == 404
        address_only = {**payload, "client_phone": "", "client_address": {"street_name": "Тест", "house_number": "1"}}
        response = await client.post("/public/client/add-note", json={**address_only, "user_phone": ""})
        assert response.status_code == 404
        assert response.json()["error"]["error_code"] == "no_user_by_phone"
        response = await client.post("/public/client/add-note", json=address_only)
        assert response.status_code == 501
        assert response.json()["error"]["error_code"] == "not_implemented"
        assert (await client.get("/api/notes", auth=("viewer", VIEW))).json()["notes"] == []


def test_old_endpoint_is_rejected():
    with pytest.raises(ValueError):
        CRMService("https://your-crm.example/client/add-note", KEY)
