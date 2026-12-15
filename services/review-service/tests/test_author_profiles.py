from types import SimpleNamespace
import json
import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, select

from cinema_platform.events import MessagingBase, OutboxRecord
from review_service.config import Settings
from review_service.main import create_app
from review_service.models import Base, Review
from review_service.read_client import ReadClient


def test_author_uses_public_name_and_avatar_without_exposing_profile_fields():
    def respond(request):
        if request.url.path.endswith('/profiles'):
            return httpx.Response(200, json=[{'id': 7, 'username': 'login-name', 'full_name': 'Nguyễn An',
                'avatar': 'https://example.org/avatar.png', 'email': 'private@example.org'}])
        return httpx.Response(200, json=[{'user_id': 7, 'film_id': 1, 'verified_purchase': True}])
    settings = Settings(database_url='sqlite://', service_key='isolated-test-service-key-at-least-32', direct_reads_enabled=True)
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        author = ReadClient(http, settings).authors([SimpleNamespace(user_id=7, film_id=1)])[(7, 1)]
    assert author.author == 'Nguyễn An'
    assert author.author_avatar == 'https://example.org/avatar.png'
    assert author.verified_purchase and 'email' not in author.model_dump()


def test_verified_purchase_direct_mode_only_calls_booking_and_validates_payload():
    paths = []

    def respond(request):
        paths.append(request.url.path)
        item = json.loads(request.content)['items'][0]
        if item['film_id'] == 1:
            return httpx.Response(200, json=[{'user_id': 7, 'film_id': 1, 'verified_purchase': True}])
        if item['film_id'] == 2:
            return httpx.Response(200, json=[{'user_id': 7, 'film_id': 2, 'verified_purchase': False}])
        if item['film_id'] == 3:
            return httpx.Response(200, json=[{'user_id': 7, 'film_id': 3, 'verified_purchase': 'yes'}])
        return httpx.Response(200, json=[])

    settings = Settings(database_url='sqlite://', service_key='isolated-test-service-key-at-least-32', direct_reads_enabled=True)
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        client = ReadClient(http, settings)
        assert client.verified_purchase(7, 1) is True
        assert client.verified_purchase(7, 2) is False
        for bad_film_id in (3, 4):
            with pytest.raises(HTTPException) as exc:
                client.verified_purchase(7, bad_film_id)
            assert exc.value.status_code == 503
    assert paths == ['/internal/v1/booking-read/verified'] * 4


def test_review_create_and_eligibility_require_verified_purchase():
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    MessagingBase.metadata.create_all(engine)
    purchased = {(1, 1)}
    fail_booking = {'value': False}

    def reads(request):
        if request.url.path.endswith('/films/batch'):
            ids = json.loads(request.content)['ids']
            return httpx.Response(200, json=[{'id': i, 'title': f'Phim {i}', 'image': None} for i in ids if i != 999])
        if request.url.path.endswith('/booking-read/verified'):
            if fail_booking['value']:
                raise httpx.ConnectError('booking down', request=request)
            items = json.loads(request.content)['items']
            return httpx.Response(200, json=[r | {'verified_purchase': (r['user_id'], r['film_id']) in purchased} for r in items])
        if request.url.path.endswith('/users/profiles'):
            ids = json.loads(request.content)['user_ids']
            return httpx.Response(200, json=[{'id': i, 'username': f'user{i}', 'full_name': f'User {i}', 'avatar': None} for i in ids])
        return httpx.Response(404)

    identity = {'user_id': 2, 'role': 'USER', 'is_active': True, 'permissions': []}
    settings = Settings(
        database_url='sqlite://',
        service_key='isolated-test-service-key-at-least-32',
        direct_reads_enabled=True,
        writes_enabled=True,
    )
    app = create_app(
        settings,
        engine=engine,
        auth_transport=httpx.MockTransport(lambda req: httpx.Response(200, json=identity)),
        read_transport=httpx.MockTransport(reads),
    )
    headers = {'Authorization': 'Bearer test-only'}
    with TestClient(app) as client:
        assert client.get('/films/1/reviews/eligibility').status_code == 401
        assert client.get('/films/999/reviews/eligibility', headers=headers).status_code == 404
        assert client.get('/films/1/reviews/eligibility', headers=headers).json() == {'eligible': False}
        denied = client.post('/films/1/reviews', headers=headers, json={'content': 'Chưa mua vé vẫn gửi'})
        assert denied.status_code == 403

        identity['user_id'] = 1
        assert client.get('/films/1/reviews/eligibility', headers=headers).json() == {'eligible': True}
        fail_booking['value'] = True
        assert client.get('/films/1/reviews/eligibility', headers=headers).status_code == 503
        assert client.post('/films/1/reviews', headers=headers, json={'content': 'Booking đang lỗi'}).status_code == 503
        fail_booking['value'] = False

        created = client.post('/films/1/reviews', headers=headers, json={'content': 'Đã mua vé và phim rất hay'})
        assert created.status_code == 201 and created.json()['verified_purchase'] is True
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Review)) == 1
        assert db.scalar(select(func.count()).select_from(OutboxRecord)) == 1
    engine.dispose()
