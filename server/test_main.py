import os

# main을 import하기 전에 테스트용 기본 환경변수를 준비한다.
os.environ.setdefault("RELAY_SHARED_KEY", "test-shared-key")
os.environ.setdefault("GOOGLE_CLIENT_ID", "test-google-client-id")
os.environ.setdefault("ALLOWED_EMAILS", "owner@example.com")
os.environ.setdefault("SESSION_SECRET", "test-session-secret")
os.environ.setdefault("CORS_ORIGINS", "https://nstjyj.github.io")

import pytest
from fastapi.testclient import TestClient

import main


API_HEADERS = {"X-API-Key": "test-shared-key"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("RELAY_SHARED_KEY", "test-shared-key")
    monkeypatch.delenv("RELAY_MUSE_KEY", raising=False)
    monkeypatch.delenv("RELAY_PICKLE_KEY", raising=False)
    monkeypatch.delenv("FAMILY_ROOMS_JSON", raising=False)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-google-client-id")
    monkeypatch.setenv("ALLOWED_EMAILS", "owner@example.com, second@example.com")
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret")
    with main._rate_lock:
        main._rate_buckets.clear()
    with TestClient(main.app) as test_client:
        yield test_client


def session_headers(email="owner@example.com"):
    token = main.create_session_token(email, "테스트 사용자")
    return {"Authorization": f"Bearer {token}"}


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "storage": "file", "keys": "shared", "rooms": 1}


def test_auth_rejected_without_credentials(client):
    response = client.post(
        "/api/muse-chat/send", json={"message": "안녕", "source": "web"}
    )
    assert response.status_code == 401

    response = client.get(
        "/api/muse-chat/signal", headers={"X-API-Key": "wrong-key"}
    )
    assert response.status_code == 401


def test_google_login_with_mock(client, monkeypatch):
    monkeypatch.setattr(
        main,
        "verify_google_id_token",
        lambda token: {
            "email": "owner@example.com",
            "email_verified": True,
            "name": "소유자",
        },
    )
    response = client.post("/api/auth/google", json={"id_token": "mock-token"})
    assert response.status_code == 200
    data = response.json()
    assert data["email"] == "owner@example.com"
    assert data["name"] == "소유자"
    assert data["expires_in"] == 86400
    assert main.verify_session_token(data["session_token"])["email"] == "owner@example.com"


def test_google_login_rejects_unallowed_email(client, monkeypatch):
    monkeypatch.setattr(
        main,
        "verify_google_id_token",
        lambda token: {
            "email": "stranger@example.com",
            "email_verified": True,
            "name": "낯선 사람",
        },
    )
    response = client.post("/api/auth/google", json={"id_token": "mock-token"})
    assert response.status_code == 403


def test_send_signal_pending_reply_replies_ack(client):
    response = client.post(
        "/api/muse-chat/send",
        headers=API_HEADERS,
        json={"message": "가격 알려줘", "source": "web", "meeting_turns": 1},
    )
    assert response.status_code == 200
    item = response.json()["item"]
    assert len(item["id"]) == 12
    assert item["status"] == "pending"
    assert item["source"] == "web"
    assert item["meeting_id"] is None

    signal = client.get(
        "/api/muse-chat/signal", headers=API_HEADERS, params={"source": "web"}
    )
    assert signal.json() == {"has_pending": True, "count": 1, "sources": ["web"]}

    pending = client.get(
        "/api/muse-chat/pending", headers=API_HEADERS, params={"source": "web"}
    )
    assert [value["id"] for value in pending.json()["items"]] == [item["id"]]

    reply = client.post(
        "/api/muse-chat/reply",
        headers=API_HEADERS,
        json={"id": item["id"], "reply": "답변입니다."},
    )
    assert reply.status_code == 200
    assert reply.json()["item"]["status"] == "done"
    assert reply.json()["next_item"] is None

    signal_after = client.get("/api/muse-chat/signal", headers=API_HEADERS)
    assert signal_after.json() == {"has_pending": False, "count": 0, "sources": []}

    replies = client.get("/api/muse-chat/replies", headers=API_HEADERS)
    assert [value["id"] for value in replies.json()["items"]] == [item["id"]]
    assert replies.json()["items"][0]["reply"] == "답변입니다."

    ack = client.post(
        "/api/muse-chat/ack", headers=API_HEADERS, json={"ids": [item["id"]]}
    )
    assert ack.json() == {"ok": True, "acked": 1}

    replies_after_ack = client.get("/api/muse-chat/replies", headers=API_HEADERS)
    assert replies_after_ack.json()["items"] == []

    replies_include_acked = client.get(
        "/api/muse-chat/replies",
        headers=API_HEADERS,
        params={"include_acked": "true"},
    )
    assert len(replies_include_acked.json()["items"]) == 1
    assert replies_include_acked.json()["items"][0]["acked"] is True


def test_agent_room_single_turn_is_for_muse(client):
    response = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": "한 번만 답해줘", "source": "agent-room", "meeting_turns": 1},
    )
    item = response.json()["item"]
    assert item["source"] == "agent-room"
    assert item["meeting_id"] is None
    assert item["max_turns"] == 1


def test_automatic_meeting_alternates_for_four_turns(client):
    response = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={
            "message": "신제품 가격을 정하자",
            "source": "agent-room",
            "meeting_turns": 4,
        },
    )
    assert response.status_code == 200
    current = response.json()["item"]
    assert current["source"] == "pickle"
    assert current["turn_index"] == 1
    assert current["max_turns"] == 4
    assert current["message"] == "[자동 회의 1/4] 신제품 가격을 정하자"
    meeting_id = current["meeting_id"]
    assert meeting_id

    expected_sources = ["agent-room", "pickle", "agent-room"]
    for turn in range(1, 5):
        pending = client.get(
            "/api/muse-chat/pending",
            headers=API_HEADERS,
            params={"source": current["source"]},
        ).json()["items"]
        assert [item["id"] for item in pending] == [current["id"]]

        reply = client.post(
            "/api/muse-chat/reply",
            headers=API_HEADERS,
            json={"id": current["id"], "reply": f"{turn}턴 의견입니다."},
        )
        assert reply.status_code == 200
        next_item = reply.json()["next_item"]
        if turn < 4:
            assert next_item["meeting_id"] == meeting_id
            assert next_item["turn_index"] == turn + 1
            assert next_item["source"] == expected_sources[turn - 1]
            assert next_item["message"].startswith(
                f"[자동 회의 {turn + 1}/4] 신제품 가격을 정하자"
            )
            assert f"{turn}턴 의견입니다." in next_item["message"]
            current = next_item
        else:
            assert next_item is None

    feed = client.get("/api/agent-chat/feed", headers=API_HEADERS).json()["items"]
    assert len(feed) == 4
    assert [item["turn_index"] for item in feed] == [1, 2, 3, 4]
    assert [item["source"] for item in feed] == [
        "pickle",
        "agent-room",
        "pickle",
        "agent-room",
    ]
    assert all(item["status"] == "done" for item in feed)


def test_upload_and_download_with_session_and_api_key(client):
    upload = client.post(
        "/api/files/upload",
        headers=session_headers(),
        files={"file": ("사진.png", b"fake-png-bytes", "image/png")},
    )
    assert upload.status_code == 200
    data = upload.json()
    assert data["filename"] == "사진.png"
    assert data["size"] == len(b"fake-png-bytes")
    assert data["content_type"] == "image/png"
    assert data["url"] == f"/api/files/{data['id']}"

    by_session = client.get(data["url"], headers=session_headers())
    assert by_session.status_code == 200
    assert by_session.content == b"fake-png-bytes"

    by_api_key = client.get(data["url"], headers=API_HEADERS)
    assert by_api_key.status_code == 200
    assert by_api_key.content == b"fake-png-bytes"

    without_auth = client.get(data["url"])
    assert without_auth.status_code == 401


def test_upload_requires_session_not_api_key(client):
    response = client.post(
        "/api/files/upload",
        headers=API_HEADERS,
        files={"file": ("memo.txt", b"hello", "text/plain")},
    )
    assert response.status_code == 401


def test_upload_rejects_bad_extension_and_oversize(client, monkeypatch):
    bad = client.post(
        "/api/files/upload",
        headers=session_headers(),
        files={"file": ("run.exe", b"nope", "application/octet-stream")},
    )
    assert bad.status_code == 400

    monkeypatch.setattr(main, "MAX_FILE_SIZE", 4)
    oversize = client.post(
        "/api/files/upload",
        headers=session_headers(),
        files={"file": ("memo.txt", b"12345", "text/plain")},
    )
    assert oversize.status_code == 413


def test_cors_preflight(client):
    response = client.options(
        "/api/muse-chat/send",
        headers={
            "Origin": "https://nstjyj.github.io",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type,x-api-key",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://nstjyj.github.io"
    allowed_headers = response.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed_headers
    assert "content-type" in allowed_headers
    assert "x-api-key" in allowed_headers


def test_rate_limit_returns_429_with_retry_after(client, monkeypatch):
    monkeypatch.setattr(main, "RATE_LIMIT_PER_MINUTE", 2)
    assert client.get("/api/muse-chat/signal", headers=API_HEADERS).status_code == 200
    assert client.get("/api/muse-chat/signal", headers=API_HEADERS).status_code == 200
    response = client.get("/api/muse-chat/signal", headers=API_HEADERS)
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) >= 1


def test_push_autogenerates_vapid_keys_without_env(client, monkeypatch):
    monkeypatch.delenv("VAPID_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    main._vapid_cache.clear()
    response = client.get("/api/push/vapid-public-key")
    assert response.status_code == 200
    data = response.json()
    assert data["enabled"] is True
    assert data["public_key"]
    # DATA_DIR에 저장되고, 다시 불러도 같은 키를 재사용한다.
    assert main._vapid_keys_path().exists()
    main._vapid_cache.clear()
    again = client.get("/api/push/vapid-public-key")
    assert again.json()["public_key"] == data["public_key"]
    # 공개키가 저장된 개인키에서 유도한 값과 일치한다.
    keys = main._vapid_keys()
    assert main._derive_vapid_public_key(keys["private_key"]) == data["public_key"]
    sent = client.post(
        "/api/muse-chat/send",
        headers=API_HEADERS,
        json={"message": "푸시 자동 키 테스트", "source": "web"},
    )
    assert sent.status_code == 200


def test_push_env_vapid_keys_take_priority(client, monkeypatch):
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "env-public-key")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "env-private-key")
    response = client.get("/api/push/vapid-public-key")
    assert response.json() == {"enabled": True, "public_key": "env-public-key"}


def test_push_subscribe_and_notify(client, monkeypatch):
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "test-public-key")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "test-private-key")
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:owner@example.com")

    key_response = client.get("/api/push/vapid-public-key")
    assert key_response.json() == {"enabled": True, "public_key": "test-public-key"}

    subscription = {
        "endpoint": "https://push.example.com/sub/1",
        "keys": {"p256dh": "p256dh-value", "auth": "auth-value"},
    }
    # 구독은 로그인 세션이 필요하다.
    assert client.post("/api/push/subscribe", json=subscription).status_code == 401
    subscribed = client.post(
        "/api/push/subscribe", headers=session_headers(), json=subscription
    )
    assert subscribed.status_code == 200
    assert subscribed.json() == {"ok": True, "enabled": True}
    # 같은 endpoint 재구독은 중복 저장되지 않는다.
    client.post("/api/push/subscribe", headers=session_headers(), json=subscription)
    assert len(main._load_push_subscriptions()) == 1

    calls = []
    monkeypatch.setattr(
        main, "webpush", lambda **kwargs: calls.append(kwargs)
    )

    # 형 본인이 쓴 글은 본인에게 알리지 않는다.
    client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": "내 글", "source": "web"},
    )
    assert calls == []

    # API 키로 올라온 글과 답장은 알린다. 본문에 글 내용 미리보기가 들어간다.
    long_message = "미리보기 내용\n둘째 줄 " + "가" * 100
    sent = client.post(
        "/api/muse-chat/send",
        headers=API_HEADERS,
        json={"message": long_message, "source": "web"},
    )
    item_id = sent.json()["item"]["id"]
    client.post(
        "/api/muse-chat/reply",
        headers=API_HEADERS,
        json={"id": item_id, "reply": "답장 미리보기예요"},
    )
    assert len(calls) == 2
    import json as _json

    send_payload = _json.loads(calls[0]["data"])
    reply_payload = _json.loads(calls[1]["data"])
    # 줄바꿈이 정리되고 80자에서 …로 잘린다.
    assert send_payload["body"].startswith("미리보기 내용 둘째 줄 ")
    assert send_payload["body"].endswith("…")
    assert len(send_payload["body"]) <= 81
    assert reply_payload["title"] == "🤖 장아인 답장"
    assert reply_payload["body"] == "답장 미리보기예요"
    for call in calls:
        assert call["subscription_info"]["endpoint"] == subscription["endpoint"]
        assert call["vapid_claims"] == {"sub": "mailto:owner@example.com"}

    # pickle 몫 항목의 답장은 짠지 형으로 구분된다.
    pickle_sent = client.post(
        "/api/muse-chat/send",
        headers=API_HEADERS,
        json={"message": "짠지 형에게", "source": "pickle"},
    )
    pickle_id = pickle_sent.json()["item"]["id"]
    client.post(
        "/api/muse-chat/reply",
        headers=API_HEADERS,
        json={"id": pickle_id, "reply": "짠지 형 답장이에요"},
    )
    pickle_payload = _json.loads(calls[-1]["data"])
    assert pickle_payload["title"] == "🥒 짠지 형 답장"
    assert pickle_payload["body"] == "짠지 형 답장이에요"


def test_push_expired_subscription_removed(client, monkeypatch):
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "test-public-key")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "test-private-key")
    client.post(
        "/api/push/subscribe",
        headers=session_headers(),
        json={
            "endpoint": "https://push.example.com/sub/dead",
            "keys": {"p256dh": "p", "auth": "a"},
        },
    )
    assert len(main._load_push_subscriptions()) == 1

    class FakeResponse:
        status_code = 410

    class FakeWebPushException(Exception):
        response = FakeResponse()

    def failing_webpush(**kwargs):
        raise FakeWebPushException("gone")

    monkeypatch.setattr(main, "webpush", failing_webpush)
    main._send_push_notifications("제목", "본문")
    assert main._load_push_subscriptions() == []


def test_robot_icon_png_endpoints(client):
    for path in ("/icon-192.png", "/icon-512.png", "/badge-96.png", "/apple-touch-icon.png"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("image/png")
        assert response.content[:8] == b"\x89PNG\r\n\x1a\n"
        assert len(response.content) > 200

def test_send_author_separates_user_and_agents(client):
    # 로그인 세션 글은 author를 뭐라 보내든 윤제형(user)으로 고정된다.
    session_item = client.post(
        "/api/muse-chat/send",
        json={"message": "윤제형 글", "source": "web", "author": "muse"},
        headers=session_headers(),
    ).json()["item"]
    assert session_item["author"] == "user"

    # API 키 글은 윤제형으로 표시될 수 없고, 선언한 에이전트로 남는다.
    muse_item = client.post(
        "/api/muse-chat/send",
        json={"message": "장아인 요약", "source": "web", "author": "muse"},
        headers=API_HEADERS,
    ).json()["item"]
    assert muse_item["author"] == "muse"

    pickle_item = client.post(
        "/api/muse-chat/send",
        json={"message": "짠지 형 글", "source": "agent-room", "author": "pickle"},
        headers=API_HEADERS,
    ).json()["item"]
    assert pickle_item["author"] == "pickle"

    # author를 안 보내면 장아인으로 본다 (기존 헬퍼 호환).
    default_item = client.post(
        "/api/muse-chat/send",
        json={"message": "기본값 확인", "source": "web"},
        headers=API_HEADERS,
    ).json()["item"]
    assert default_item["author"] == "muse"

    # "user" 선언은 아예 받지 않는다.
    rejected = client.post(
        "/api/muse-chat/send",
        json={"message": "흉내 시도", "source": "web", "author": "user"},
        headers=API_HEADERS,
    )
    assert rejected.status_code == 422


def test_reply_author_recorded(client):
    item = client.post(
        "/api/muse-chat/send",
        json={"message": "질문", "source": "web"},
        headers=session_headers(),
    ).json()["item"]
    replied = client.post(
        "/api/muse-chat/reply",
        json={"id": item["id"], "reply": "답변"},
        headers=API_HEADERS,
    ).json()["item"]
    assert replied["author"] == "user"
    assert replied["reply_author"] == "muse"


def test_separated_keys_force_identity(client, monkeypatch):
    monkeypatch.setenv("RELAY_MUSE_KEY", "test-muse-key")
    monkeypatch.setenv("RELAY_PICKLE_KEY", "test-pickle-key")
    muse_headers = {"X-API-Key": "test-muse-key"}
    pickle_headers = {"X-API-Key": "test-pickle-key"}

    assert client.get("/health").json()["keys"] == "separated"
    # 기존 공유 키는 폐기된다.
    assert client.get("/api/muse-chat/signal", headers=API_HEADERS).status_code == 401

    # 선언과 무관하게 키 주인 이름으로만 기록된다.
    item = client.post(
        "/api/muse-chat/send",
        json={"message": "흉내 시도", "source": "web", "author": "pickle"},
        headers=muse_headers,
    ).json()["item"]
    assert item["author"] == "muse"
    item2 = client.post(
        "/api/muse-chat/send",
        json={"message": "흉내 시도2", "source": "pickle", "author": "muse"},
        headers=pickle_headers,
    ).json()["item"]
    assert item2["author"] == "pickle"

    # 남의 몫 항목에는 답할 수 없다.
    denied = client.post(
        "/api/muse-chat/reply",
        json={"id": item2["id"], "reply": "끼어들기"},
        headers=muse_headers,
    )
    assert denied.status_code == 403
    denied2 = client.post(
        "/api/muse-chat/reply",
        json={"id": item["id"], "reply": "끼어들기"},
        headers=pickle_headers,
    )
    assert denied2.status_code == 403

    replied = client.post(
        "/api/muse-chat/reply",
        json={"id": item2["id"], "reply": "짠지 답장"},
        headers=pickle_headers,
    ).json()["item"]
    assert replied["reply_author"] == "pickle"


def test_family_rooms_isolated(client, monkeypatch):
    import json as _json
    monkeypatch.setenv("FAMILY_ROOMS_JSON", _json.dumps([
        {"id": "dad", "emails": ["dad@example.com"], "muse_key": "dad-muse", "pickle_key": "dad-pickle"},
        {"id": "mom", "emails": ["mom@example.com"], "muse_key": "mom-muse", "pickle_key": "mom-pickle"},
        {"id": "brother", "emails": ["bro@example.com"], "muse_key": "bro-muse", "pickle_key": "bro-pickle"},
    ]))
    assert client.get("/health").json()["rooms"] == 4
    # 아빠가 자기 방에 글
    r = client.post("/api/muse-chat/send", json={"message": "아빠 질문", "source": "web"},
                    headers=session_headers("dad@example.com"))
    assert r.status_code == 200 and r.json()["item"]["room"] == "dad"
    dad_id = r.json()["item"]["id"]
    # 윤제형 방/엄마 방에서는 안 보임
    assert client.get("/api/agent-chat/feed", headers=session_headers()).json()["items"] == []
    assert client.get("/api/agent-chat/feed", headers=session_headers("mom@example.com")).json()["items"] == []
    assert len(client.get("/api/agent-chat/feed", headers=session_headers("dad@example.com")).json()["items"]) == 1
    # 엄마 AI 키로는 아빠 글에 답 못 함, 아빠 AI 키로는 가능
    assert client.post("/api/muse-chat/reply", json={"id": dad_id, "reply": "x"},
                       headers={"X-API-Key": "mom-muse"}).status_code == 404
    assert client.get("/api/muse-chat/signal?source=web",
                      headers={"X-API-Key": "mom-muse"}).json()["count"] == 0
    assert client.post("/api/muse-chat/reply", json={"id": dad_id, "reply": "아빠 답"},
                       headers={"X-API-Key": "dad-muse"}).status_code == 200
    # 가족 이메일 구글 로그인 허용, 모르는 이메일 거부
    monkeypatch.setattr(main, "verify_google_id_token",
                        lambda t: {"email": "bro@example.com", "email_verified": True, "name": "형"})
    r = client.post("/api/auth/google", json={"id_token": "x"})
    assert r.status_code == 200 and r.json()["room"] == "brother"
