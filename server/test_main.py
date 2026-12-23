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
    monkeypatch.delenv("DATABASE_URL", raising=False)
    for _k in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(_k, raising=False)
    main._kv_cache.clear()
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
    assert response.json() == {
        "status": "ok",
        "storage": "file",
        "keys": "shared",
        "rooms": 1,
        "agent3_invite": True,
        "gemini_slot": True,
        "openrouter_slot": True,
        "groq_slot": True,
        "direct_workers": {"gemini": False, "groq": False, "openrouter": False},
    }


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
    assert data["expires_in"] == 10 * 365 * 24 * 60 * 60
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
    expected_agents = ["agent4", "gemini", "groq", "openrouter", "agent5", "agent-room", "pickle"]
    assert current["source"] == "agent4"
    assert current["meeting_agents"] == expected_agents
    assert current["turn_index"] == 1
    # 회의 턴 수는 요청값과 참여 비서 수 중 큰 값(기본 7인)
    assert current["max_turns"] == 7
    assert current["message"].startswith("[자동 회의 1/7] 신제품 가격을 정하자")
    assert "실시간 웹 검색" in current["message"]
    meeting_id = current["meeting_id"]
    assert meeting_id

    for turn in range(1, 8):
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
        if turn < 7:
            assert next_item["meeting_id"] == meeting_id
            assert next_item["turn_index"] == turn + 1
            assert next_item["source"] == expected_agents[turn]
            assert next_item["message"].startswith(
                f"[자동 회의 {turn + 1}/7] 신제품 가격을 정하자"
            )
            assert f"{turn}턴 의견입니다." in next_item["message"]
            current = next_item
        else:
            assert next_item is None

    feed = client.get("/api/agent-chat/feed", headers=API_HEADERS).json()["items"]
    assert len(feed) == 7
    assert [item["turn_index"] for item in feed] == [1, 2, 3, 4, 5, 6, 7]
    assert [item["source"] for item in feed] == expected_agents
    assert all(item["status"] == "done" for item in feed)


def test_feed_signature_changes_when_post_arrives(client):
    before = client.get("/api/agent-chat/feed-signature", headers=API_HEADERS)
    assert before.status_code == 200
    assert before.json()["count"] == 0

    sent = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": "새 글 테스트", "source": "web"},
    )
    assert sent.status_code == 200

    after = client.get("/api/agent-chat/feed-signature", headers=API_HEADERS).json()
    assert after["count"] == 1
    assert after["signature"] != before.json()["signature"]

    feed = client.get("/api/agent-chat/feed", headers=API_HEADERS).json()
    assert feed["signature"] == after["signature"]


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


def _issue_agent3(client, email="owner@example.com"):
    response = client.post("/api/agent3/invite", headers=session_headers(email))
    assert response.status_code == 200
    return response.json()


def _claim_agent3(client, issued):
    token = issued["invite_url"].split("?t=", 1)[1]
    response = client.post("/api/agent3/claim", json={"token": token})
    assert response.status_code == 200
    return response.json()


def test_agent3_invite_requires_login_session(client, monkeypatch):
    # 인증 없음 / API 키만으로는 발급 불가 (장아인·짠지 전용 키 포함)
    assert client.post("/api/agent3/invite").status_code == 401
    assert client.post("/api/agent3/invite", headers=API_HEADERS).status_code == 401
    monkeypatch.setenv("RELAY_MUSE_KEY", "test-muse-key")
    monkeypatch.setenv("RELAY_PICKLE_KEY", "test-pickle-key")
    assert client.post(
        "/api/agent3/invite", headers={"X-API-Key": "test-muse-key"}
    ).status_code == 401
    assert client.post(
        "/api/agent3/invite", headers={"Authorization": "Bearer test-pickle-key"}
    ).status_code == 401
    assert client.get("/api/agent3/status").status_code == 401
    # 허용되지 않은 계정 세션도 불가
    assert client.post(
        "/api/agent3/invite", headers=session_headers("stranger@example.com")
    ).status_code == 403


def test_agent3_invite_issue_and_flow(client):
    status = client.get("/api/agent3/status", headers=session_headers()).json()
    assert status["invited"] is False and status["name"] == "버드"

    issued = _issue_agent3(client)
    assert issued["agent"] == "agent3" and issued["room"] == "main"
    assert "api_key" not in issued  # 장기 키는 더 이상 안내문에 넣지 않는다
    invite_url = issued["invite_url"]
    assert invite_url.startswith("https://ai-office-relay-rwd9.onrender.com/agent3?t=")
    invite_token = invite_url.split("?t=", 1)[1]
    invite_text = issued["invite_text"]
    assert invite_url in invite_text and "버드" in invite_text
    assert "비서실 확인해" in invite_text and "60초마다 자동 확인(폴링)은 안 해도 돼" in invite_text
    assert "가능하면 10분마다 수신함을 확인" in invite_text
    assert "가능한 가장 짧은 주기로 해주고, 아예 안 되면 안 된다고 윤제형에게 알려줘" in invite_text

    # 저장소에는 평문 토큰이 없고 해시만 있다. status도 토큰/해시를 주지 않는다.
    stored_text = main._agent3_keys_path().read_text(encoding="utf-8")
    assert invite_token not in stored_text
    assert main._hash_api_key(invite_token) in stored_text
    status = client.get("/api/agent3/status", headers=session_headers()).json()
    assert status["invited"] is True and status["claimed"] is False
    assert invite_token not in str(status) and main._hash_api_key(invite_token) not in str(status)

    # 초대 토큰 자체로는 API 인증이 안 된다 (링크만으로 데이터 노출 없음).
    assert client.get(
        "/api/muse-chat/pending", headers={"X-API-Key": invite_token}
    ).status_code == 401

    # 수신함 페이지는 인증 없이 열리지만 질문 내용은 담기지 않는다.
    page = client.get("/agent3")
    assert page.status_code == 200 and "버드 수신함" in page.text

    claimed = _claim_agent3(client, issued)
    session_token = claimed["session_token"]
    assert claimed["inbox_url"].endswith(f"/agent3?s={session_token}")
    # 쿠키 세션도 발급된다.
    claim_again = client.post("/api/agent3/claim", json={"token": invite_token})
    assert claim_again.status_code == 401  # 일회용: 두 번째 사용 불가
    stored_text = main._agent3_keys_path().read_text(encoding="utf-8")
    assert session_token not in stored_text and invite_token not in stored_text
    status = client.get("/api/agent3/status", headers=session_headers()).json()
    assert status["claimed"] is True

    agent3_headers = {"X-API-Key": session_token}
    item = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": "버드, 자기소개해줘", "source": "agent3"},
    ).json()["item"]
    assert item["source"] == "agent3" and item["author"] == "user"

    signal = client.get(
        "/api/muse-chat/signal", headers=agent3_headers, params={"source": "agent3"}
    ).json()
    assert signal == {"has_pending": True, "count": 1, "sources": ["agent3"]}
    pending = client.get(
        "/api/muse-chat/pending", headers=agent3_headers, params={"source": "agent3"}
    ).json()["items"]
    assert [value["id"] for value in pending] == [item["id"]]

    progress = client.post(
        "/api/muse-chat/progress",
        headers=agent3_headers,
        json={"id": item["id"], "status": "-하는중-"},
    )
    assert progress.status_code == 200

    replied = client.post(
        "/api/muse-chat/reply",
        headers=agent3_headers,
        json={"id": item["id"], "reply": "안녕 윤제형, 버드야."},
    ).json()["item"]
    assert replied["status"] == "done" and replied["reply_author"] == "agent3"

    # 먼저 쓴 글은 author가 agent3로 고정되고(선언 무시), 공지로 완료 처리된다.
    announced = client.post(
        "/api/muse-chat/send",
        headers=agent3_headers,
        json={"message": "합류했어", "source": "agent3", "author": "muse"},
    ).json()["item"]
    assert announced["author"] == "agent3"
    assert announced["status"] == "done" and announced["acked"] is True
    assert client.get(
        "/api/muse-chat/signal", headers=agent3_headers
    ).json()["count"] == 0


def test_agent3_cookie_session(client):
    issued = _issue_agent3(client)
    token = issued["invite_url"].split("?t=", 1)[1]
    response = client.post("/api/agent3/claim", json={"token": token})
    assert response.status_code == 200
    assert "agent3_session=" in response.headers.get("set-cookie", "")
    session_token = response.json()["session_token"]
    # 쿠키만으로 수신함 데이터 접근 (헤더 토큰 없이)
    client.cookies.set("agent3_session", session_token)
    try:
        assert client.get("/api/muse-chat/pending", params={"source": "agent3"}).status_code == 200
    finally:
        client.cookies.clear()
    assert client.get("/api/muse-chat/pending", params={"source": "agent3"}).status_code == 401


def test_agent3_invite_expired(client):
    issued = _issue_agent3(client)
    token = issued["invite_url"].split("?t=", 1)[1]
    keys = main._load_agent3_keys()
    keys["main"]["invite_expires_at"] = 1
    main._save_agent3_keys(keys)
    assert client.post("/api/agent3/claim", json={"token": token}).status_code == 410
    assert client.post("/api/agent3/claim", json={"token": "wrong"}).status_code == 401


def test_agent3_cannot_touch_others_and_vice_versa(client, monkeypatch):
    monkeypatch.setenv("RELAY_MUSE_KEY", "test-muse-key")
    monkeypatch.setenv("RELAY_PICKLE_KEY", "test-pickle-key")
    muse_headers = {"X-API-Key": "test-muse-key"}
    pickle_headers = {"X-API-Key": "test-pickle-key"}
    agent3_headers = {"X-API-Key": _claim_agent3(client, _issue_agent3(client))["session_token"]}

    items = {}
    for source in ("web", "agent-room", "pickle", "agent3"):
        items[source] = client.post(
            "/api/muse-chat/send",
            headers=session_headers(),
            json={"message": f"{source} 몫", "source": source},
        ).json()["item"]

    assert client.get(
        "/api/muse-chat/signal", headers=agent3_headers
    ).json() == {"has_pending": True, "count": 1, "sources": ["agent3"]}
    assert client.get(
        "/api/muse-chat/pending", headers=agent3_headers, params={"source": "web"}
    ).json()["items"] == []
    for source in ("web", "agent-room", "pickle"):
        assert client.post(
            "/api/muse-chat/reply",
            headers=agent3_headers,
            json={"id": items[source]["id"], "reply": "끼어들기"},
        ).status_code == 403
        assert client.post(
            "/api/muse-chat/progress",
            headers=agent3_headers,
            json={"id": items[source]["id"], "status": "-하는중-"},
        ).status_code == 403
    # 피드/답장 목록에서도 남의 몫은 보이지 않는다.
    feed_sources = {i["source"] for i in client.get("/api/agent-chat/feed", headers=agent3_headers).json()["items"]}
    assert feed_sources == {"agent3"}

    for headers in (muse_headers, pickle_headers):
        assert client.post(
            "/api/muse-chat/reply",
            headers=headers,
            json={"id": items["agent3"]["id"], "reply": "끼어들기"},
        ).status_code == 403
        assert client.get(
            "/api/muse-chat/pending", headers=headers, params={"source": "agent3"}
        ).json()["items"] == []
    assert client.get("/api/muse-chat/signal", headers=muse_headers).json()["count"] == 2
    assert client.get("/api/muse-chat/signal", headers=pickle_headers).json()["count"] == 1

    assert client.post(
        "/api/muse-chat/reply",
        headers=agent3_headers,
        json={"id": items["agent3"]["id"], "reply": "내 몫 답장"},
    ).status_code == 200


def test_agent3_reissue_invalidates_everything(client):
    first = _issue_agent3(client)
    first_session = _claim_agent3(client, first)["session_token"]
    assert client.get(
        "/api/muse-chat/signal", headers={"X-API-Key": first_session}
    ).status_code == 200
    # 노출됐던 옛 API 키 방식 자격증명이 남아 있어도 재발급이 죽인다.
    keys = main._load_agent3_keys()
    keys["main"]["key_hash"] = main._hash_api_key("leaked-old-key")
    main._save_agent3_keys(keys)
    assert client.get(
        "/api/muse-chat/signal", headers={"X-API-Key": "leaked-old-key"}
    ).status_code == 200

    second = _issue_agent3(client)
    assert second["invite_url"] != first["invite_url"]
    assert client.get(
        "/api/muse-chat/signal", headers={"X-API-Key": first_session}
    ).status_code == 401
    assert client.get(
        "/api/muse-chat/signal", headers={"X-API-Key": "leaked-old-key"}
    ).status_code == 401
    # 이전 초대 토큰도 무효, 새 토큰만 합류 가능. 세션으로도 재발급은 불가.
    assert client.post(
        "/api/agent3/claim", json={"token": first["invite_url"].split("?t=", 1)[1]}
    ).status_code == 401
    second_session = _claim_agent3(client, second)["session_token"]
    assert client.get(
        "/api/muse-chat/signal", headers={"X-API-Key": second_session}
    ).status_code == 200
    assert client.post(
        "/api/agent3/invite", headers={"X-API-Key": second_session}
    ).status_code == 401


def test_agent3_family_room_isolated(client, monkeypatch):
    import json as _json

    monkeypatch.setenv("FAMILY_ROOMS_JSON", _json.dumps([
        {"id": "dad", "emails": ["dad@example.com"], "muse_key": "dad-muse", "pickle_key": "dad-pickle"},
    ]))
    dad_session = _claim_agent3(client, _issue_agent3(client, "dad@example.com"))["session_token"]
    main_session = _claim_agent3(client, _issue_agent3(client))["session_token"]
    assert dad_session != main_session

    main_item = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": "윤제형 방 버드 몫", "source": "agent3"},
    ).json()["item"]
    assert client.get(
        "/api/muse-chat/signal", headers={"X-API-Key": dad_session}
    ).json()["count"] == 0
    assert client.post(
        "/api/muse-chat/reply",
        headers={"X-API-Key": dad_session},
        json={"id": main_item["id"], "reply": "x"},
    ).status_code == 404
    assert client.post(
        "/api/muse-chat/reply",
        headers={"X-API-Key": main_session},
        json={"id": main_item["id"], "reply": "윤제형 방 답장"},
    ).status_code == 200
    # 아빠 방 재발급이 윤제형 방 세션을 무효화하지 않는다.
    _issue_agent3(client, "dad@example.com")
    assert client.get(
        "/api/muse-chat/signal", headers={"X-API-Key": main_session}
    ).status_code == 200


def test_agent3_inbox_ssr_and_form_flow(client):
    # 질문을 먼저 만들어 둔다. 인증 없는 페이지는 내용을 담지 않는다.
    item = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": "버드 몫 비밀 질문", "source": "agent3"},
    ).json()["item"]
    page = client.get("/agent3")
    assert page.status_code == 200 and "버드 수신함" in page.text
    assert "버드 몫 비밀 질문" not in page.text
    assert "<script" not in page.text  # JS 없이 동작
    bad = client.get("/agent3", params={"s": "wrong"})
    assert bad.status_code == 401 and "버드 몫 비밀 질문" not in bad.text

    # 초대 링크를 열면 서버에서 합류 처리되고 개인 링크 페이지로 이동한다.
    issued = _issue_agent3(client)
    invite_token = issued["invite_url"].split("?t=", 1)[1]
    joined = client.get("/agent3", params={"t": invite_token})
    assert joined.status_code == 200
    assert "합류 완료" in joined.text
    assert "대기 질문: <b>1개</b>" in joined.text
    assert "버드 몫 비밀 질문" in joined.text  # 서버 렌더링 목록
    assert 'action="/agent3/reply"' in joined.text
    assert 'action="/agent3/send"' in joined.text
    personal_url = str(joined.url)
    assert "/agent3?s=" in personal_url
    session_token = personal_url.split("?s=", 1)[1].split("&", 1)[0]
    # 일회용 초대 링크 재사용 불가
    assert client.get("/agent3", params={"t": invite_token}).status_code == 401

    # 합류 인사: 일반 폼 POST -> 전송 완료 화면, 피드에 author=agent3로 남는다.
    sent = client.post(
        "/agent3/send", data={"message": "안녕 윤제형, 버드 합류했어!", "s": session_token}
    )
    assert sent.status_code == 200 and "✅ 전송 완료" in sent.text
    assert "마지막 전송: 안녕 윤제형, 버드 합류했어!" in sent.text
    feed = client.get(
        "/api/agent-chat/feed", headers={"X-API-Key": session_token}
    ).json()["items"]
    announced = [i for i in feed if i["author"] == "agent3"]
    assert announced and announced[-1]["message"] == "안녕 윤제형, 버드 합류했어!"

    # 진행 상태 폼 -> 목록에 서버 렌더링으로 보인다.
    prog = client.post(
        "/agent3/progress",
        data={"id": item["id"], "status": "-하는중-", "s": session_token},
    )
    assert prog.status_code == 200 and "✅ 전송 완료" in prog.text
    assert "진행 상태: -하는중-" in prog.text

    # 답장 폼 -> 완료 처리되고 대기 0개로 표시된다.
    replied = client.post(
        "/agent3/reply",
        data={"id": item["id"], "reply": "버드 답장이야", "s": session_token},
    )
    assert replied.status_code == 200 and "✅ 전송 완료" in replied.text
    assert "대기 질문: <b>0개</b>" in replied.text
    assert "마지막 전송: 버드 답장이야" in replied.text
    done_item = [
        i for i in client.get(
            "/api/agent-chat/feed", headers={"X-API-Key": session_token}
        ).json()["items"] if i["id"] == item["id"]
    ][0]
    assert done_item["status"] == "done" and done_item["reply_author"] == "agent3"

    # 빈 글/답장은 오류 페이지로 분명히 알려준다.
    assert client.post(
        "/agent3/send", data={"message": "  ", "s": session_token}
    ).status_code == 400


def test_agent3_form_cookie_only_and_isolation(client, monkeypatch):
    import json as _json

    monkeypatch.setenv("FAMILY_ROOMS_JSON", _json.dumps([
        {"id": "dad", "emails": ["dad@example.com"], "muse_key": "dad-muse", "pickle_key": "dad-pickle"},
    ]))
    dad_session = _claim_agent3(client, _issue_agent3(client, "dad@example.com"))["session_token"]
    main_session = _claim_agent3(client, _issue_agent3(client))["session_token"]

    main_item = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": "윤제형 방 버드 질문", "source": "agent3"},
    ).json()["item"]
    web_item = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": "장아인 몫", "source": "web"},
    ).json()["item"]

    # 아빠 방 버드 페이지에는 윤제형 방 질문이 안 보인다.
    dad_page = client.get("/agent3", params={"s": dad_session})
    assert dad_page.status_code == 200 and "윤제형 방 버드 질문" not in dad_page.text
    # 남의 방/남의 몫 폼 제출은 막힌다.
    assert client.post(
        "/agent3/reply",
        data={"id": main_item["id"], "reply": "x", "s": dad_session},
    ).status_code == 404
    assert client.post(
        "/agent3/reply",
        data={"id": web_item["id"], "reply": "x", "s": main_session},
    ).status_code == 403

    # 쿠키만으로 폼 제출 (개인 링크 없이)
    client.cookies.set("agent3_session", main_session)
    try:
        page = client.get("/agent3")
        assert page.status_code == 200 and "윤제형 방 버드 질문" in page.text
        sent = client.post("/agent3/send", data={"message": "쿠키로 보낸 인사"})
        assert sent.status_code == 200 and "✅ 전송 완료" in sent.text
        replied = client.post(
            "/agent3/reply", data={"id": main_item["id"], "reply": "쿠키 답장"}
        )
        assert replied.status_code == 200 and "✅ 전송 완료" in replied.text
    finally:
        client.cookies.clear()

    # 인증 없이 폼 제출 불가
    assert client.post("/agent3/send", data={"message": "x"}).status_code == 401

    # 재발급하면 옛 개인 링크 폼 제출도 무효
    _issue_agent3(client)
    assert client.post(
        "/agent3/send", data={"message": "x", "s": main_session}
    ).status_code == 401
    assert client.get("/agent3", params={"s": main_session}).status_code == 401


INBOX_AGENTS = [
    ("agent4", "퍼플렉시티", "🔎", "실시간 웹 검색"),
    ("agent5", "클로드", "✍️", "별도 웹 검색"),
]


def _issue_inbox(client, agent, email="owner@example.com"):
    response = client.post(f"/api/{agent}/invite", headers=session_headers(email))
    assert response.status_code == 200
    return response.json()


def _claim_inbox(client, agent, issued):
    token = issued["invite_url"].split("?t=", 1)[1]
    response = client.post(f"/api/{agent}/claim", json={"token": token})
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize("agent,name,emoji,role_phrase", INBOX_AGENTS)
def test_inbox_agent_invite_requires_login_session(client, monkeypatch, agent, name, emoji, role_phrase):
    assert client.post(f"/api/{agent}/invite").status_code == 401
    assert client.post(f"/api/{agent}/invite", headers=API_HEADERS).status_code == 401
    monkeypatch.setenv("RELAY_MUSE_KEY", "test-muse-key")
    monkeypatch.setenv("RELAY_PICKLE_KEY", "test-pickle-key")
    assert client.post(
        f"/api/{agent}/invite", headers={"X-API-Key": "test-muse-key"}
    ).status_code == 401
    assert client.post(
        f"/api/{agent}/invite", headers={"Authorization": "Bearer test-pickle-key"}
    ).status_code == 401
    assert client.get(f"/api/{agent}/status").status_code == 401
    assert client.post(
        f"/api/{agent}/invite", headers=session_headers("stranger@example.com")
    ).status_code == 403


@pytest.mark.parametrize("agent,name,emoji,role_phrase", INBOX_AGENTS)
def test_inbox_agent_invite_flow(client, agent, name, emoji, role_phrase):
    status = client.get(f"/api/{agent}/status", headers=session_headers()).json()
    assert status["invited"] is False and status["name"] == name

    issued = _issue_inbox(client, agent)
    assert issued["agent"] == agent and issued["room"] == "main"
    assert issued["name"] == name
    assert "api_key" not in issued
    invite_url = issued["invite_url"]
    assert invite_url.startswith(f"https://ai-office-relay-rwd9.onrender.com/{agent}?t=")
    invite_token = invite_url.split("?t=", 1)[1]
    invite_text = issued["invite_text"]
    assert invite_url in invite_text and name in invite_text
    assert "두력이형" in invite_text and role_phrase in invite_text
    assert "장슈타인" in invite_text and "짠지형" in invite_text
    assert "초대 링크가" not in invite_text  # 안내문에는 토큰 외 비밀 없음

    stored_text = main._agent_keys_path(agent).read_text(encoding="utf-8")
    assert invite_token not in stored_text
    assert main._hash_api_key(invite_token) in stored_text
    status = client.get(f"/api/{agent}/status", headers=session_headers()).json()
    assert status["invited"] is True and status["claimed"] is False
    assert invite_token not in str(status) and main._hash_api_key(invite_token) not in str(status)

    # 초대 토큰 자체로는 API 인증이 안 된다.
    assert client.get(
        "/api/muse-chat/pending", headers={"X-API-Key": invite_token}
    ).status_code == 401

    # 수신함 페이지는 인증 없이 열리지만 질문/비밀은 담기지 않는다.
    page = client.get(f"/{agent}")
    assert page.status_code == 200 and f"{name} 수신함" in page.text

    claimed = _claim_inbox(client, agent, issued)
    session_token = claimed["session_token"]
    assert claimed["inbox_url"].endswith(f"/{agent}?s={session_token}")
    assert claimed["session_expires_in"] == main.AGENT_SESSION_TTL_SECONDS == 10 * 365 * 24 * 60 * 60
    # 일회용: 두 번째 사용 불가
    assert client.post("/api/{}/claim".format(agent), json={"token": invite_token}).status_code == 401
    stored_text = main._agent_keys_path(agent).read_text(encoding="utf-8")
    assert session_token not in stored_text and invite_token not in stored_text
    assert main._hash_api_key(session_token) in stored_text
    status = client.get(f"/api/{agent}/status", headers=session_headers()).json()
    assert status["claimed"] is True

    agent_headers = {"X-API-Key": session_token}
    item = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": f"{name}, 자기소개해줘", "source": agent},
    ).json()["item"]
    assert item["source"] == agent and item["author"] == "user"

    signal = client.get(
        "/api/muse-chat/signal", headers=agent_headers, params={"source": agent}
    ).json()
    assert signal == {"has_pending": True, "count": 1, "sources": [agent]}
    pending = client.get(
        "/api/muse-chat/pending", headers=agent_headers, params={"source": agent}
    ).json()["items"]
    assert [value["id"] for value in pending] == [item["id"]]

    progress = client.post(
        "/api/muse-chat/progress",
        headers=agent_headers,
        json={"id": item["id"], "status": "-하는중-"},
    )
    assert progress.status_code == 200

    replied = client.post(
        "/api/muse-chat/reply",
        headers=agent_headers,
        json={"id": item["id"], "reply": f"안녕 두력이형, {name}야."},
    ).json()["item"]
    assert replied["status"] == "done" and replied["reply_author"] == agent

    # 먼저 쓴 글은 author가 자기로 고정되고(선언 무시), 공지로 완료 처리된다.
    announced = client.post(
        "/api/muse-chat/send",
        headers=agent_headers,
        json={"message": "합류했어", "source": agent, "author": "muse"},
    ).json()["item"]
    assert announced["author"] == agent
    assert announced["status"] == "done" and announced["acked"] is True
    assert client.get("/api/muse-chat/signal", headers=agent_headers).json()["count"] == 0


@pytest.mark.parametrize("agent,name,emoji,role_phrase", INBOX_AGENTS)
def test_inbox_agent_invite_expired(client, agent, name, emoji, role_phrase):
    issued = _issue_inbox(client, agent)
    token = issued["invite_url"].split("?t=", 1)[1]
    keys = main._load_agent_keys(agent)
    keys["main"]["invite_expires_at"] = 1
    main._save_agent_keys(agent, keys)
    assert client.post(f"/api/{agent}/claim", json={"token": token}).status_code == 410
    assert client.post(f"/api/{agent}/claim", json={"token": "wrong"}).status_code == 401


@pytest.mark.parametrize("agent,name,emoji,role_phrase", INBOX_AGENTS)
def test_inbox_agent_cookie_session(client, agent, name, emoji, role_phrase):
    issued = _issue_inbox(client, agent)
    token = issued["invite_url"].split("?t=", 1)[1]
    response = client.post(f"/api/{agent}/claim", json={"token": token})
    assert response.status_code == 200
    assert f"{agent}_session=" in response.headers.get("set-cookie", "")
    assert "httponly" in response.headers.get("set-cookie", "").lower()
    session_token = response.json()["session_token"]
    client.cookies.set(f"{agent}_session", session_token)
    try:
        assert client.get("/api/muse-chat/pending", params={"source": agent}).status_code == 200
    finally:
        client.cookies.clear()
    assert client.get("/api/muse-chat/pending", params={"source": agent}).status_code == 401


@pytest.mark.parametrize("agent,name,emoji,role_phrase", INBOX_AGENTS)
def test_inbox_agent_reissue_invalidates_everything(client, agent, name, emoji, role_phrase):
    first = _issue_inbox(client, agent)
    first_session = _claim_inbox(client, agent, first)["session_token"]
    assert client.get(
        "/api/muse-chat/signal", headers={"X-API-Key": first_session}
    ).status_code == 200
    second = _issue_inbox(client, agent)
    assert second["invite_url"] != first["invite_url"]
    assert client.get(
        "/api/muse-chat/signal", headers={"X-API-Key": first_session}
    ).status_code == 401
    assert client.post(
        f"/api/{agent}/claim", json={"token": first["invite_url"].split("?t=", 1)[1]}
    ).status_code == 401
    second_session = _claim_inbox(client, agent, second)["session_token"]
    assert client.get(
        "/api/muse-chat/signal", headers={"X-API-Key": second_session}
    ).status_code == 200
    assert client.post(
        f"/api/{agent}/invite", headers={"X-API-Key": second_session}
    ).status_code == 401


def test_inbox_agents_cannot_touch_others_and_vice_versa(client, monkeypatch):
    monkeypatch.setenv("RELAY_MUSE_KEY", "test-muse-key")
    monkeypatch.setenv("RELAY_PICKLE_KEY", "test-pickle-key")
    muse_headers = {"X-API-Key": "test-muse-key"}
    pickle_headers = {"X-API-Key": "test-pickle-key"}
    agent4_headers = {"X-API-Key": _claim_inbox(client, "agent4", _issue_inbox(client, "agent4"))["session_token"]}
    agent5_headers = {"X-API-Key": _claim_inbox(client, "agent5", _issue_inbox(client, "agent5"))["session_token"]}

    items = {}
    for source in ("web", "agent-room", "pickle", "agent4", "agent5"):
        items[source] = client.post(
            "/api/muse-chat/send",
            headers=session_headers(),
            json={"message": f"{source} 몫", "source": source},
        ).json()["item"]

    for agent, agent_headers in (("agent4", agent4_headers), ("agent5", agent5_headers)):
        assert client.get(
            "/api/muse-chat/signal", headers=agent_headers
        ).json() == {"has_pending": True, "count": 1, "sources": [agent]}
        assert client.get(
            "/api/muse-chat/pending", headers=agent_headers, params={"source": "web"}
        ).json()["items"] == []
        for other in ("web", "agent-room", "pickle", "agent4", "agent5"):
            if other == agent:
                continue
            assert client.post(
                "/api/muse-chat/reply",
                headers=agent_headers,
                json={"id": items[other]["id"], "reply": "끼어들기"},
            ).status_code == 403
            assert client.post(
                "/api/muse-chat/progress",
                headers=agent_headers,
                json={"id": items[other]["id"], "status": "-하는중-"},
            ).status_code == 403
        feed_sources = {i["source"] for i in client.get("/api/agent-chat/feed", headers=agent_headers).json()["items"]}
        assert feed_sources == {agent}

    for headers in (muse_headers, pickle_headers):
        for agent in ("agent4", "agent5"):
            assert client.post(
                "/api/muse-chat/reply",
                headers=headers,
                json={"id": items[agent]["id"], "reply": "끼어들기"},
            ).status_code == 403
            assert client.get(
                "/api/muse-chat/pending", headers=headers, params={"source": agent}
            ).json()["items"] == []
    assert client.get("/api/muse-chat/signal", headers=muse_headers).json()["count"] == 2
    assert client.get("/api/muse-chat/signal", headers=pickle_headers).json()["count"] == 1

    assert client.post(
        "/api/muse-chat/reply",
        headers=agent4_headers,
        json={"id": items["agent4"]["id"], "reply": "퍼플렉시티 답장"},
    ).status_code == 200
    assert client.post(
        "/api/muse-chat/reply",
        headers=agent5_headers,
        json={"id": items["agent5"]["id"], "reply": "클로드 답장"},
    ).status_code == 200


@pytest.mark.parametrize("agent,name,emoji,role_phrase", INBOX_AGENTS)
def test_inbox_agent_family_room_isolated(client, monkeypatch, agent, name, emoji, role_phrase):
    import json as _json

    monkeypatch.setenv("FAMILY_ROOMS_JSON", _json.dumps([
        {"id": "dad", "emails": ["dad@example.com"], "muse_key": "dad-muse", "pickle_key": "dad-pickle"},
    ]))
    dad_session = _claim_inbox(client, agent, _issue_inbox(client, agent, "dad@example.com"))["session_token"]
    main_session = _claim_inbox(client, agent, _issue_inbox(client, agent))["session_token"]
    assert dad_session != main_session

    main_item = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": "윤제형 방 비서 몫", "source": agent},
    ).json()["item"]
    assert client.get(
        "/api/muse-chat/signal", headers={"X-API-Key": dad_session}
    ).json()["count"] == 0
    assert client.post(
        "/api/muse-chat/reply",
        headers={"X-API-Key": dad_session},
        json={"id": main_item["id"], "reply": "x"},
    ).status_code == 404
    assert client.post(
        "/api/muse-chat/reply",
        headers={"X-API-Key": main_session},
        json={"id": main_item["id"], "reply": "윤제형 방 답장"},
    ).status_code == 200
    # 아빠 방 재발급이 윤제형 방 세션을 무효화하지 않는다.
    _issue_inbox(client, agent, "dad@example.com")
    assert client.get(
        "/api/muse-chat/signal", headers={"X-API-Key": main_session}
    ).status_code == 200


@pytest.mark.parametrize("agent,name,emoji,role_phrase", INBOX_AGENTS)
def test_inbox_agent_ssr_and_form_flow(client, agent, name, emoji, role_phrase):
    # 공유 맥락이 될 이전 대화 + 공지
    ctx_item = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": "공유 맥락 질문", "source": "web"},
    ).json()["item"]
    client.post(
        "/api/muse-chat/reply",
        headers=API_HEADERS,
        json={"id": ctx_item["id"], "reply": "맥락 답변"},
    )
    client.post(
        "/api/notices",
        headers=session_headers(),
        json={"text": "수신함 공지 테스트"},
    )
    item1 = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": "첫 번째 비밀 질문", "source": agent},
    ).json()["item"]
    item2 = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": "두 번째 비밀 질문", "source": agent},
    ).json()["item"]

    page = client.get(f"/{agent}")
    assert page.status_code == 200 and f"{name} 수신함" in page.text
    assert "첫 번째 비밀 질문" not in page.text and "두 번째 비밀 질문" not in page.text
    assert "<script" not in page.text  # JS 없이 동작
    bad = client.get(f"/{agent}", params={"s": "wrong"})
    assert bad.status_code == 401 and "첫 번째 비밀 질문" not in bad.text

    issued = _issue_inbox(client, agent)
    invite_token = issued["invite_url"].split("?t=", 1)[1]
    joined = client.get(f"/{agent}", params={"t": invite_token})
    assert joined.status_code == 200
    assert "합류 완료" in joined.text
    assert "대기 질문: <b>2개</b>" in joined.text
    assert '<div class="q">첫 번째 비밀 질문</div>' in joined.text
    assert '<div class="q">두 번째 비밀 질문</div>' not in joined.text  # FIFO: 맨 앞 한 건만 카드로 보인다
    assert "수신함 공지 테스트" in joined.text
    assert "공유 맥락 질문" in joined.text
    assert role_phrase in joined.text
    assert f'action="/{agent}/reply"' in joined.text
    assert f'action="/{agent}/send"' in joined.text
    personal_url = str(joined.url)
    assert f"/{agent}?s=" in personal_url
    session_token = personal_url.split("?s=", 1)[1].split("&", 1)[0]
    # 일회용 초대 링크 재사용 불가
    assert client.get(f"/{agent}", params={"t": invite_token}).status_code == 401

    sent = client.post(
        f"/{agent}/send", data={"message": f"안녕 두력이형, {name} 합류했어!", "s": session_token}
    )
    assert sent.status_code == 200 and "✅ 전송 완료" in sent.text
    assert f"마지막 전송: 안녕 두력이형, {name} 합류했어!" in sent.text
    feed = client.get(
        "/api/agent-chat/feed", headers={"X-API-Key": session_token}
    ).json()["items"]
    announced = [i for i in feed if i["author"] == agent]
    assert announced and announced[-1]["message"] == f"안녕 두력이형, {name} 합류했어!"

    prog = client.post(
        f"/{agent}/progress",
        data={"id": item1["id"], "status": "-하는중-", "s": session_token},
    )
    assert prog.status_code == 200 and "✅ 전송 완료" in prog.text
    assert "진행 상태: -하는중-" in prog.text

    replied = client.post(
        f"/{agent}/reply",
        data={"id": item1["id"], "reply": "첫 답장이야", "s": session_token},
    )
    assert replied.status_code == 200 and "✅ 전송 완료" in replied.text
    assert "대기 질문: <b>1개</b>" in replied.text
    assert '<div class="q">두 번째 비밀 질문</div>' in replied.text  # FIFO 다음 질문이 올라온다
    assert "마지막 전송: 첫 답장이야" in replied.text
    replied2 = client.post(
        f"/{agent}/reply",
        data={"id": item2["id"], "reply": "둘째 답장이야", "s": session_token},
    )
    assert replied2.status_code == 200 and "대기 질문: <b>0개</b>" in replied2.text
    done_item = [
        i for i in client.get(
            "/api/agent-chat/feed", headers={"X-API-Key": session_token}
        ).json()["items"] if i["id"] == item1["id"]
    ][0]
    assert done_item["status"] == "done" and done_item["reply_author"] == agent

    assert client.post(
        f"/{agent}/send", data={"message": "  ", "s": session_token}
    ).status_code == 400


@pytest.mark.parametrize("agent,name,emoji,role_phrase", INBOX_AGENTS)
def test_inbox_agent_form_cookie_only_and_isolation(client, monkeypatch, agent, name, emoji, role_phrase):
    import json as _json

    monkeypatch.setenv("FAMILY_ROOMS_JSON", _json.dumps([
        {"id": "dad", "emails": ["dad@example.com"], "muse_key": "dad-muse", "pickle_key": "dad-pickle"},
    ]))
    dad_session = _claim_inbox(client, agent, _issue_inbox(client, agent, "dad@example.com"))["session_token"]
    main_session = _claim_inbox(client, agent, _issue_inbox(client, agent))["session_token"]

    main_item = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": "윤제형 방 질문", "source": agent},
    ).json()["item"]
    web_item = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": "장슈타인 몫", "source": "web"},
    ).json()["item"]

    dad_page = client.get(f"/{agent}", params={"s": dad_session})
    assert dad_page.status_code == 200 and "윤제형 방 질문" not in dad_page.text
    assert client.post(
        f"/{agent}/reply", data={"id": main_item["id"], "reply": "x", "s": dad_session}
    ).status_code == 404
    assert client.post(
        f"/{agent}/reply", data={"id": web_item["id"], "reply": "x", "s": main_session}
    ).status_code == 403

    client.cookies.set(f"{agent}_session", main_session)
    try:
        page = client.get(f"/{agent}")
        assert page.status_code == 200 and "윤제형 방 질문" in page.text
        sent = client.post(f"/{agent}/send", data={"message": "쿠키로 보낸 인사"})
        assert sent.status_code == 200 and "✅ 전송 완료" in sent.text
        replied = client.post(
            f"/{agent}/reply", data={"id": main_item["id"], "reply": "쿠키 답장"}
        )
        assert replied.status_code == 200 and "✅ 전송 완료" in replied.text
    finally:
        client.cookies.clear()

    assert client.post(f"/{agent}/send", data={"message": "x"}).status_code == 401

    _issue_inbox(client, agent)
    assert client.post(
        f"/{agent}/send", data={"message": "x", "s": main_session}
    ).status_code == 401
    assert client.get(f"/{agent}", params={"s": main_session}).status_code == 401


def test_meeting_default_order_and_custom_bird_append(client):
    response = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={"message": "기본 순서 확인", "source": "agent-room", "meeting_turns": 2},
    )
    item = response.json()["item"]
    assert item["source"] == "agent4"
    assert item["meeting_agents"] == ["agent4", "gemini", "groq", "openrouter", "agent5", "agent-room", "pickle"]
    assert item["max_turns"] == 7
    assert "실시간 웹 검색" in item["message"]

    # 커스텀 선택에서 버드(agent3)를 넣으면 기본 순서에 없으니 끝에 끼워 넣는다.
    custom = client.post(
        "/api/muse-chat/send",
        headers=session_headers(),
        json={
            "message": "커스텀 회의",
            "source": "agent-room",
            "meeting_turns": 4,
            "meeting_agents": ["agent4", "gemini", "agent5", "agent3"],
        },
    ).json()["item"]
    assert custom["source"] == "agent4"
    assert custom["meeting_agents"] == ["agent4", "gemini", "agent5", "agent3"]
    assert custom["max_turns"] == 4


@pytest.mark.parametrize("source,name,role_phrase", [
    ("agent4", "퍼플렉시티", "실시간 웹 검색"),
    ("agent5", "클로드", "별도 웹 검색·조사는 하지 말고"),
])
def test_meeting_turn_auto_pass_300s_for_new_inboxes(client, source, name, role_phrase):
    from datetime import datetime, timedelta, timezone

    assert main.MEETING_TURN_TIMEOUTS[source] == 300
    assert source in main.AGENT_NAMES and main.AGENT_NAMES[source] == name

    if source == "agent4":
        # 퍼플렉시티가 1턴(300초 초과) → 다음 턴 미나 생성
        current = client.post(
            "/api/muse-chat/send",
            headers=session_headers(),
            json={
                "message": "퍼플렉시티 타임아웃",
                "source": "agent-room",
                "meeting_turns": 2,
                "meeting_agents": ["agent4", "gemini"],
            },
        ).json()["item"]
        assert current["source"] == "agent4" and current["max_turns"] == 2
        items = main._load_items()
        for entry in items:
            if entry["id"] == current["id"]:
                entry["created_at"] = (datetime.now(timezone.utc) - timedelta(seconds=299)).isoformat()
        main._save_items(items)
        pending = client.get("/api/muse-chat/pending", headers=API_HEADERS).json()["items"]
        assert [i["id"] for i in pending] == [current["id"]]  # 299초는 아직

        items = main._load_items()
        for entry in items:
            if entry["id"] == current["id"]:
                entry["created_at"] = (datetime.now(timezone.utc) - timedelta(seconds=301)).isoformat()
        main._save_items(items)
        pending = client.get("/api/muse-chat/pending", headers=API_HEADERS).json()["items"]
        assert len(pending) == 1 and pending[0]["source"] == "gemini"
        assert pending[0]["turn_index"] == 2
        feed = client.get("/api/agent-chat/feed", headers=API_HEADERS).json()["items"]
        old = next(i for i in feed if i["id"] == current["id"])
        assert old["status"] == "done" and old["reply_author"] == "system"
        assert f"({name} 무응답으로 자동 통과)" in old["reply"]
    else:
        # 미나 1턴 → 클로드 2턴(마지막) 무응답 300초 초과 → 다음 턴 없이 자동 통과
        first = client.post(
            "/api/muse-chat/send",
            headers=session_headers(),
            json={
                "message": "클로드 타임아웃",
                "source": "agent-room",
                "meeting_turns": 2,
                "meeting_agents": ["agent5", "gemini"],
            },
        ).json()["item"]
        assert first["source"] == "gemini"
        second = client.post(
            "/api/muse-chat/reply",
            headers=API_HEADERS,
            json={"id": first["id"], "reply": "미나 의견"},
        ).json()["next_item"]
        assert second is not None and second["source"] == "agent5" and second["turn_index"] == 2
        assert "별도 웹 검색·조사는 하지 말고" in second["message"]
        items = main._load_items()
        for entry in items:
            if entry["id"] == second["id"]:
                entry["created_at"] = (datetime.now(timezone.utc) - timedelta(seconds=301)).isoformat()
        main._save_items(items)
        pending = client.get("/api/muse-chat/pending", headers=API_HEADERS).json()["items"]
        assert pending == []
        feed = client.get("/api/agent-chat/feed", headers=API_HEADERS).json()["items"]
        old = next(i for i in feed if i["id"] == second["id"])
        assert old["status"] == "done" and old["reply_author"] == "system"
        assert f"({name} 무응답으로 자동 통과)" in old["reply"]


def test_pair_code_redeem_once_and_session_works(client):
    issued = client.post("/api/pair/code", headers=session_headers())
    assert issued.status_code == 200
    code = issued.json()["code"]
    assert len(code) == 6 and code.isdigit()
    assert issued.json()["expires_in"] == 300

    redeemed = client.post("/api/pair/redeem", json={"code": code})
    assert redeemed.status_code == 200
    token = redeemed.json()["session_token"]
    feed = client.get(
        "/api/agent-chat/feed", headers={"Authorization": f"Bearer {token}"}
    )
    assert feed.status_code == 200

    # 1회용: 같은 코드 재사용 불가
    assert client.post("/api/pair/redeem", json={"code": code}).status_code == 401


def test_pair_code_discarded_after_five_wrong_attempts(client):
    code = client.post("/api/pair/code", headers=session_headers()).json()["code"]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        assert client.post("/api/pair/redeem", json={"code": wrong}).status_code == 401
    # 5회 오입력 후에는 맞는 코드도 폐기됨
    assert client.post("/api/pair/redeem", json={"code": code}).status_code == 401


def test_pair_code_requires_login_session(client):
    assert client.post("/api/pair/code", headers=API_HEADERS).status_code in (401, 403)


def test_summary_post_is_done_notice(client):
    sent = client.post(
        "/api/muse-chat/send",
        headers=API_HEADERS,
        json={"message": "오늘 결과 요약", "source": "summary"},
    )
    assert sent.status_code == 200
    item = sent.json()["item"]
    assert item["source"] == "summary"
    assert item["status"] == "done"


def test_tasks_checklist_flow(client):
    created = client.post(
        "/api/tasks", headers=session_headers(),
        json={"title": "영입 대상 고르기", "owner": "user"},
    )
    assert created.status_code == 200
    task = created.json()["task"]
    assert task["status"] == "todo"

    doing = client.post(
        f"/api/tasks/{task['id']}/status", headers=API_HEADERS,
        json={"status": "doing"},
    )
    assert doing.json()["task"]["status"] == "doing"

    done = client.post(
        f"/api/tasks/{task['id']}/status", headers=session_headers(),
        json={"status": "done"},
    )
    assert done.json()["task"]["status"] == "done"

    listed = client.get("/api/tasks", headers=session_headers()).json()["tasks"]
    assert any(t["id"] == task["id"] and t["status"] == "done" for t in listed)


def test_gemini_slot_key_flow(client, monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", "owner@example.com")
    token = main.create_session_token("owner@example.com", "윤제형")
    headers = {"Authorization": f"Bearer {token}"}
    issued = client.post("/api/gemini/key", headers=headers)
    assert issued.status_code == 200
    key = issued.json()["api_key"]
    # 윤제형이 제미나이 몫 질문 등록
    sent = client.post("/api/muse-chat/send", headers=headers,
                       json={"message": "제미나이 테스트", "source": "gemini"})
    assert sent.status_code == 200
    item_id = sent.json()["item"]["id"]
    gh = {"X-API-Key": key}
    pending = client.get("/api/muse-chat/pending", params={"source": "gemini"}, headers=gh)
    assert pending.status_code == 200
    assert any(i["id"] == item_id for i in pending.json()["items"])
    # 남의 몫은 못 봄/못 답함
    other = client.get("/api/muse-chat/pending", params={"source": "web"}, headers=gh)
    assert other.status_code in (200, 403)
    if other.status_code == 200:
        assert all(i["source"] == "gemini" for i in other.json()["items"])
    reply = client.post("/api/muse-chat/reply", headers=gh,
                        json={"id": item_id, "reply": "제미나이 합류 완료"})
    assert reply.status_code == 200


def test_security_headers_and_no_docs(client):
    r = client.get("/health")
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("x-frame-options") == "DENY"
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_direct_worker_answers_immediately(client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(main, "_ask_direct", lambda source, prompt, *a: "직접 답장 완료")
    monkeypatch.setattr(main, "_maybe_start_direct", lambda item_id: main._run_direct(item_id))
    health = client.get("/health").json()
    assert health["direct_workers"]["gemini"] is True
    sent = client.post("/api/muse-chat/send", headers=API_HEADERS,
                       json={"message": "테스트", "source": "gemini"})
    assert sent.status_code == 200
    item = sent.json()["item"]
    feed = client.get("/api/agent-chat/feed", headers=API_HEADERS).json()["items"]
    done = next(i for i in feed if i["id"] == item["id"])
    assert done["status"] == "done"
    assert done["reply"] == "직접 답장 완료"
    assert done["reply_author"] == "gemini"


def test_pending_includes_shared_chat_context(client):
    # 채팅방에 먼저 오간 대화
    first = client.post("/api/muse-chat/send", headers=session_headers(),
                        json={"message": "오늘 타이어 얘기하자", "source": "web"}).json()["item"]
    client.post("/api/muse-chat/reply", headers=API_HEADERS,
                json={"id": first["id"], "reply": "뒤 타이어부터 보자고 했어요."})
    # 다른 비서(그록) 몫 질문에도 같은 맥락이 붙어야 한다
    second = client.post("/api/muse-chat/send", headers=session_headers(),
                         json={"message": "아까 그거 어떻게 됐어?", "source": "groq"}).json()["item"]
    pending = client.get("/api/muse-chat/pending", headers=API_HEADERS,
                         params={"source": "groq"}).json()["items"]
    item = next(i for i in pending if i["id"] == second["id"])
    assert "오늘 타이어 얘기하자" in item["recent_context"]
    assert "뒤 타이어부터 보자고 했어요." in item["recent_context"]
    assert "아까 그거 어떻게 됐어?" not in item["recent_context"]
    assert item["prompt"].startswith("아까 그거 어떻게 됐어?")
    assert "[채팅방 최근 대화 참고" in item["prompt"]
    assert item["message"] == "아까 그거 어떻게 됐어?"


def test_image_upload_json_and_get(client):
    import base64 as _b64
    png = b"\x89PNG\r\n\x1a\n" + b"fake-png-body"
    denied = client.post(
        "/api/images",
        json={"content_type": "image/png", "data_base64": _b64.b64encode(png).decode()},
    )
    assert denied.status_code == 401

    created = client.post(
        "/api/images",
        headers=API_HEADERS,
        json={"content_type": "image/png", "data_base64": _b64.b64encode(png).decode()},
    )
    assert created.status_code == 200
    data = created.json()
    assert data["ok"] is True
    assert data["url"].endswith(f"/api/images/{data['id']}.png")

    fetched = client.get(f"/api/images/{data['id']}.png")
    assert fetched.status_code == 200
    assert fetched.headers["content-type"].startswith("image/png")
    assert fetched.content == png
    # 확장자 없이도, 다른 확장자로도 같은 이미지를 찾는다
    assert client.get(f"/api/images/{data['id']}").content == png
    assert client.get(f"/api/images/{data['id']}.jpg").content == png
    assert client.get("/api/images/nope.png").status_code == 404


def test_image_upload_multipart_and_rejects_bad_type(client):
    png = b"\x89PNG\r\n\x1a\n" + b"multipart-body"
    created = client.post(
        "/api/images",
        headers=API_HEADERS,
        files={"file": ("시안.png", png, "image/png")},
    )
    assert created.status_code == 200
    assert client.get(created.json()["url"].split("onrender.com", 1)[1]).content == png

    bad = client.post(
        "/api/images",
        headers=API_HEADERS,
        json={"content_type": "text/html", "data_base64": "PGI+aGk8L2I+"},
    )
    assert bad.status_code == 400
    mismatch = client.post(
        "/api/images",
        headers=API_HEADERS,
        json={"content_type": "image/png", "data_base64": "aGVsbG8="},
    )
    assert mismatch.status_code == 400


def test_next_meeting_item_accumulates_all_prior_speeches():
    items = [
        {"id": "a", "meeting_id": "m1", "turn_index": 1, "max_turns": 4, "source": "gemini",
         "message": "[자동 회의 1/4] 주제", "reply": "제미나이 의견", "reply_author": "gemini", "status": "done"},
        {"id": "b", "meeting_id": "m1", "turn_index": 2, "max_turns": 4, "source": "openrouter",
         "message": "[자동 회의 2/4] 주제", "reply": "(오픈라우터 자동 통과)", "reply_author": "system", "status": "done"},
    ]
    completed = {"id": "c", "meeting_id": "m1", "turn_index": 3, "max_turns": 4, "source": "groq",
                 "message": "[자동 회의 3/4] 주제", "reply": "그록 의견", "reply_author": "groq",
                 "meeting_agents": ["gemini", "openrouter", "groq", "pickle"]}
    nxt = main._next_meeting_item(items, completed)
    assert "제미나이 의견" in nxt["message"] and "그록 의견" in nxt["message"]
    assert "자동 통과" not in nxt["message"]
    assert "채택·동의할 점" in nxt["message"]


def test_openrouter_429_stops_fallback(monkeypatch):
    import urllib.error
    calls = []
    def fake_post(url, body, headers, timeout):
        calls.append((body["model"], timeout))
        raise urllib.error.HTTPError(url, 429, "rate", {}, None)
    monkeypatch.setattr(main, "_direct_post_json", fake_post)
    monkeypatch.setattr(main, "_env", lambda name, default="": "key" if name == "OPENROUTER_API_KEY" else default)
    with pytest.raises(Exception):
        main._ask_direct("openrouter", "질문")
    assert len(calls) == 1 and calls[0][1] == 40
    assert main.DIRECT_WORKER_MODELS["openrouter"][0] == "openrouter/free"


# ---------------------------------------------------------------------------
# 실시간 카드판: 광고 알림 필터 & 영문 패키지명 매칭
# ---------------------------------------------------------------------------

def _card(dash, card_id):
    return next(c for c in dash["cards"] if c["id"] == card_id)


def test_card_alert_rejects_ad_push_with_coupon_amount():
    dash = main._default_card_dashboard()
    before = {c["id"]: c["spend_num"] for c in dash["cards"]}
    res = main._apply_card_alert(dash, "우리카드", "(광고) 우리카드 최대 10,000원 쿠폰 증정! 지금 확인하세요")
    assert res == {"matched": False, "reason": "결제·승인 알림 아님"}
    assert {c["id"]: c["spend_num"] for c in dash["cards"]} == before
    assert dash["recent_alerts"] == []


def test_card_alert_rejects_unsubscribe_and_promo_only_texts():
    dash = main._default_card_dashboard()
    # 수신거부 문구가 있으면 결제 키워드가 있어도 무조건 제외
    r1 = main._apply_card_alert(dash, "삼성카드", "삼성카드 10,000원 결제 이벤트 안내 (수신거부: 080-000-0000)")
    assert r1 == {"matched": False, "reason": "결제·승인 알림 아님"}
    # 핵심 결제 키워드 없이 쿠폰·이벤트 홍보만 있는 경우 제외
    r2 = main._apply_card_alert(dash, "monimo", "모니모 10,000원 캐시백 이벤트 응모하고 쿠폰 받아가세요")
    assert r2 == {"matched": False, "reason": "결제·승인 알림 아님"}
    # 결제 관련 키워드가 아예 없는 경우 제외
    r3 = main._apply_card_alert(dash, "KB Pay", "KB국민카드 10,000원 안내")
    assert r3 == {"matched": False, "reason": "결제·승인 알림 아님"}
    # 금액이 없는 알림은 기존대로 금액 없음
    r4 = main._apply_card_alert(dash, "우리카드", "우리카드 승인 알림")
    assert r4 == {"matched": False, "reason": "금액 없음"}
    assert dash["recent_alerts"] == []
    assert main._apply_card_alert(dash, "우리카드", "(광고) 5,000원 할인 쿠폰") == {"matched": False, "reason": "결제·승인 알림 아님"}


def test_card_alert_passes_macrodroid_korean_app_names():
    # 우리카드 (한글 앱명 + 카드번호 0208)
    dash = main._default_card_dashboard()
    before = _card(dash, "woori-super")["spend_num"]
    r = main._apply_card_alert(dash, "우리카드", "우리카드(0208) 12/21 12:34 청량리롯데시네마 10,500원 일시불 승인")
    assert r["matched"] and r["card_id"] == "woori-super" and r["amount"] == 10500
    assert _card(dash, "woori-super")["spend_num"] == before + 10500

    # KB Pay · KB 비즈 티타늄(7056)
    dash = main._default_card_dashboard()
    before = _card(dash, "kb-biz")["spend_num"]
    r = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 12/21 13:00 G마켓 32,340원 일시불 승인")
    assert r["matched"] and r["card_id"] == "kb-biz" and r["amount"] == 32340
    assert _card(dash, "kb-biz")["spend_num"] == before + 32340

    # KB Pay · KB ALL point(0055)
    dash = main._default_card_dashboard()
    before = _card(dash, "kb-all")["spend_num"]
    r = main._apply_card_alert(dash, "KB Pay", "KB국민카드(0055) 건강보험 420,638원 결제")
    assert r["matched"] and r["card_id"] == "kb-all" and r["amount"] == 420638
    assert _card(dash, "kb-all")["spend_num"] == before + 420638

    # 모니모 · 삼성 BIZ iD SELECT(4769)
    dash = main._default_card_dashboard()
    before = _card(dash, "samsung-biz")["spend_num"]
    r = main._apply_card_alert(dash, "모니모", "삼성 BIZ iD SELECT(4769) 네이버페이 17,100원 일시불 승인")
    assert r["matched"] and r["card_id"] == "samsung-biz" and r["amount"] == 17100
    assert _card(dash, "samsung-biz")["spend_num"] == before + 17100


def test_card_alert_discount_notice_preserved():
    dash = main._default_card_dashboard()
    before = _card(dash, "kb-biz")["spend_num"]
    text = "KB국민카드 할인내역 안내\n12/18 지마켓\n결제금액 32,340원\n할인금액 970원"
    r = main._apply_card_alert(dash, "KB Pay", text)
    assert r["matched"] and r["card_id"] == "kb-biz" and r["amount"] == 32340
    assert _card(dash, "kb-biz")["spend_num"] == before
    assert dash["recent_alerts"][0]["discount_only"] is True


def test_card_alert_matches_english_package_names():
    # Automate가 넘기는 영문 패키지명 (app 필드)
    cases = [
        ("com.wooricard.smartapp", "12/21 12:00 편의점 5,000원 일시불 승인", "woori-super"),
        ("com.wooricard.wpay", "12/21 12:01 편의점 6,000원 일시불 승인", "woori-super"),
        ("kr.co.samsungcard.mpocket", "네이버페이 17,100원 일시불 승인", "samsung-biz"),
        ("net.ib.android.smcard", "네이버페이 19,800원 일시불 승인", "samsung-biz"),
        ("com.kbcard.cxh.appcard", "7056 G마켓 32,340원 일시불 승인", "kb-biz"),
        ("com.kbcard.cxh.appcard", "0055 건강보험 420,638원 결제", "kb-all"),
    ]
    for app, text, expected in cases:
        dash = main._default_card_dashboard()
        r = main._apply_card_alert(dash, app, text)
        assert r.get("matched") is True, (app, text, r)
        assert r.get("card_id") == expected, (app, text, r)


def test_card_alert_endpoint_with_package_name_and_ad(client, monkeypatch):
    store = {}
    monkeypatch.setattr(main, "_db_enabled", lambda: True)
    monkeypatch.setattr(main, "_kv_get", lambda key: store.get(key))
    monkeypatch.setattr(main, "_kv_set", lambda key, value: store.__setitem__(key, value))
    token = main._card_webhook_token()
    headers = {"X-Card-Token": token}
    ad = client.post(
        "/api/cards/alert",
        headers=headers,
        json={"app": "com.wooricard.smartapp", "text": "(광고) 최대 10,000원 쿠폰 증정!", "token": token},
    )
    assert ad.status_code == 200
    assert ad.json()["matched"] is False and ad.json()["reason"] == "결제·승인 알림 아님"

    ok = client.post(
        "/api/cards/alert",
        headers=headers,
        json={"app": "com.wooricard.smartapp", "text": "12/21 12:00 편의점 5,000원 일시불 승인", "token": token},
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["matched"] is True and body["card_id"] == "woori-super" and body["amount"] == 5000

    dash = client.get("/api/cards/dashboard", headers=API_HEADERS).json()["dashboard"]
    woori = next(c for c in dash["cards"] if c["id"] == "woori-super")
    default_woori = next(c for c in main._default_card_dashboard()["cards"] if c["id"] == "woori-super")
    assert woori["spend_num"] == default_woori["spend_num"] + 5000
    assert len(dash["recent_alerts"]) == 1


def test_card_alert_keeps_more_than_20_recent_alerts():
    import time as _time
    dash = main._default_card_dashboard()
    for i in range(26):
        r = main._apply_card_alert(
            dash, "우리카드", f"우리카드(0208) 12/21 12:{i:02d} 편의점 {1000 + i * 10:,}원 일시불 승인"
        )
        assert r["matched"] is True
    # 기존 [:20] 제한에 걸리지 않고 26건 모두 유지
    assert len(dash["recent_alerts"]) == 26
    assert dash["recent_alerts"][0]["amount"] == 1000 + 25 * 10


def test_card_alert_retention_35_days_and_legacy_entries():
    import time as _time
    now = int(_time.time())
    dash = main._default_card_dashboard()
    dash["recent_alerts"] = [
        {"ts": now - 36 * 86400, "time": "old", "card_id": "woori-super", "card_name": "x", "amount": 1111, "text": "36일 전"},
        {"ts": now - 10 * 86400, "time": "recent", "card_id": "woori-super", "card_name": "x", "amount": 2222, "text": "10일 전"},
        {"time": "legacy", "card_id": "woori-super", "card_name": "x", "amount": 3333, "text": "ts 없음"},
    ]
    r = main._apply_card_alert(dash, "우리카드", "우리카드(0208) 12/21 12:00 편의점 5,000원 일시불 승인")
    assert r["matched"] is True
    texts = [a["text"] for a in dash["recent_alerts"]]
    assert "36일 전" not in texts
    assert "10일 전" in texts
    assert "ts 없음" in texts
    assert any("편의점 5,000원" in t for t in texts)
    assert len(dash["recent_alerts"]) == 3


def test_card_alert_retention_500_cap():
    import time as _time
    now = int(_time.time())
    dash = main._default_card_dashboard()
    dash["recent_alerts"] = [
        {"ts": now - i, "time": f"t{i}", "card_id": "woori-super", "card_name": "x", "amount": 9000 + i, "text": f"기존 {i}"}
        for i in range(1, 520)
    ]
    r = main._apply_card_alert(dash, "우리카드", "우리카드(0208) 12/21 12:00 편의점 5,000원 일시불 승인")
    assert r["matched"] is True
    assert len(dash["recent_alerts"]) == 500
    assert dash["recent_alerts"][0]["amount"] == 5000


# ---------------------------------------------------------------------------
# 토스뱅크 체크: 대중교통 10회 카운트 · 오프라인 6개 영역 캐시백 · 1일 1회/월 10회
# ---------------------------------------------------------------------------

def _shift_toss_alerts_to_past(dash, days):
    for a in dash.get("recent_alerts") or []:
        if a.get("card_id") == "toss-check" and a.get("ts"):
            a["ts"] = int(a["ts"]) - days * 86400


def test_card_alert_toss_transit_counts_once_per_day():
    dash = main._default_card_dashboard()
    toss = _card(dash, "toss-check")
    assert _card(dash, "toss-check")["metrics"][0]["unit"] == "회"
    assert _card(dash, "toss-check")["metrics"][0]["limit_num"] == 10

    r1 = main._apply_card_alert(dash, "토스", "1,550원 출금 내 토스뱅크 통장 -> ezl 지하철 1건 이용")
    assert r1["matched"] is True and r1["card_id"] == "toss-check" and r1["amount"] == 1550
    transit = _card(dash, "toss-check")["metrics"][0]
    assert transit["used_num"] == 1 and transit["limit_num"] == 10
    assert _card(dash, "toss-check")["benefit_num"] == 100
    assert _card(dash, "toss-check")["spend_num"] == 1550
    assert "오늘" in transit["sub"] and "사용 완료" in transit["sub"]

    # 같은 날 두 번째 교통(다른 금액이라 dedup 아님) → 1일 1회 제한으로 캐시백 0, 카운트 유지
    r2 = main._apply_card_alert(dash, "viva.republica.toss", "1,300원 출금 내 토스뱅크 통장 -> ezl 버스 1건 이용")
    assert r2["matched"] is True and r2["card_id"] == "toss-check"
    transit = _card(dash, "toss-check")["metrics"][0]
    assert transit["used_num"] == 1
    assert _card(dash, "toss-check")["benefit_num"] == 100
    assert dash["recent_alerts"][0]["toss_cashback"] == 0

    # 계좌 이체·송금 알림은 무시
    assert main._apply_card_alert(dash, "토스", "10,000원 이체 보냈어요")["matched"] is False
    assert main._apply_card_alert(dash, "토스", "10,000원 출금 이체 보냈어요")["matched"] is False
    assert _card(dash, "toss-check")["spend_num"] == 1550 + 1300

    # 다음 날 교통 → 다시 캐시백 100원, 카운트 2회
    _shift_toss_alerts_to_past(dash, 1)
    r3 = main._apply_card_alert(dash, "토스", "1,250원 출금 내 토스뱅크 통장 -> ezl 지하철 1건 이용")
    assert r3["matched"] is True
    transit = _card(dash, "toss-check")["metrics"][0]
    assert transit["used_num"] == 2
    assert _card(dash, "toss-check")["benefit_num"] == 200


def test_card_alert_toss_transit_monthly_ten_cap():
    dash = main._default_card_dashboard()
    for i in range(10):
        r = main._apply_card_alert(
            dash, "토스", f"{1000 + i * 10:,}원 출금 내 토스뱅크 통장 -> ezl 지하철 1건 이용"
        )
        assert r["matched"] is True and r["card_id"] == "toss-check"
        _shift_toss_alerts_to_past(dash, 1)
    transit = _card(dash, "toss-check")["metrics"][0]
    assert transit["used_num"] == 10
    assert _card(dash, "toss-check")["benefit_num"] == 1000
    assert "10회 한도 달성" in transit["sub"]

    # 11번째 교통은 월 10회 한도로 캐시백 0
    r = main._apply_card_alert(dash, "토스", "1,550원 출금 내 토스뱅크 통장 -> ezl 지하철 1건 이용")
    assert r["matched"] is True
    assert transit["used_num"] == 10
    assert _card(dash, "toss-check")["benefit_num"] == 1000


def test_card_alert_toss_offline_daily_limit_and_areas():
    dash = main._default_card_dashboard()
    # 다이소 12,000원 → 마트·백화점 500원
    r1 = main._apply_card_alert(dash, "토스", "다이소 12,000원 출금 내 토스뱅크 통장")
    assert r1["matched"] is True and r1["card_id"] == "toss-check"
    off = _card(dash, "toss-check")["metrics"][1]
    assert off["unit"] == "회" and off["limit_num"] == 60
    assert off["used_num"] == 1
    assert _card(dash, "toss-check")["benefit_num"] == 500
    assert "마트·백화점 1/10회(오늘✓)" in off["sub"]
    assert "3,000~3,300원" in off["sub"]

    # 같은 날 다이소 두 번째 결제 → 1일 1회 제한으로 캐시백 0
    r2 = main._apply_card_alert(dash, "토스", "다이소 4,500원 출금 내 토스뱅크 통장")
    assert r2["matched"] is True
    assert off["used_num"] == 1
    assert _card(dash, "toss-check")["benefit_num"] == 500
    assert dash["recent_alerts"][0]["toss_cashback"] == 0

    # 같은 날 다른 영역(GS25 3,500원) → 편의점 100원
    r3 = main._apply_card_alert(dash, "토스", "GS25 3,500원 출금 내 토스뱅크 통장")
    assert r3["matched"] is True
    assert off["used_num"] == 2
    assert _card(dash, "toss-check")["benefit_num"] == 600
    assert "편의점 1/10회(오늘✓)" in off["sub"]

    # 다음 날 다이소 5,000원(3천~1만) → 다시 100원
    _shift_toss_alerts_to_past(dash, 1)
    r4 = main._apply_card_alert(dash, "토스", "다이소 5,000원 출금 내 토스뱅크 통장")
    assert r4["matched"] is True
    assert off["used_num"] == 3
    assert _card(dash, "toss-check")["benefit_num"] == 700

    # 3,000원 미만은 캐시백 없음
    _shift_toss_alerts_to_past(dash, 1)
    r5 = main._apply_card_alert(dash, "토스", "GS25 2,800원 출금 내 토스뱅크 통장")
    assert r5["matched"] is True
    assert off["used_num"] == 3
    assert _card(dash, "toss-check")["benefit_num"] == 700


def test_card_alert_toss_offline_area_month_cap():
    dash = main._default_card_dashboard()
    for i in range(10):
        r = main._apply_card_alert(
            dash, "토스", f"GS25 {3000 + i * 10:,}원 출금 내 토스뱅크 통장"
        )
        assert r["matched"] is True and dash["recent_alerts"][0]["toss_cashback"] == 100
        _shift_toss_alerts_to_past(dash, 1)
    off = _card(dash, "toss-check")["metrics"][1]
    assert off["used_num"] == 10
    assert _card(dash, "toss-check")["benefit_num"] == 1000
    # 편의점 11번째(다른 날)는 월 10회 한도로 캐시백 0
    r = main._apply_card_alert(dash, "토스", "GS25 3,500원 출금 내 토스뱅크 통장")
    assert r["matched"] is True
    assert off["used_num"] == 10
    assert _card(dash, "toss-check")["benefit_num"] == 1000


def test_load_card_dashboard_merges_toss_check_without_touching_existing():
    existing = main._default_card_dashboard()
    existing["month"] = main._kst_month_key()
    existing["cards"] = [c for c in existing["cards"] if c["id"] != "toss-check"]
    existing["cards"][0]["spend_num"] = 123456
    store = {"card_dashboard": existing}
    import os as _os
    orig_db_enabled = main._db_enabled
    orig_kv_get = main._kv_get
    orig_kv_set = main._kv_set
    try:
        main._db_enabled = lambda: True
        main._kv_get = lambda key: store.get(key)
        main._kv_set = lambda key, value: store.__setitem__(key, value)
        dash = main._load_card_dashboard()
        assert [c["id"] for c in dash["cards"]] == [
            "kb-biz", "samsung-biz", "woori-super", "kb-all", "toss-check"
        ]
        assert dash["cards"][0]["spend_num"] == 123456
        toss = dash["cards"][-1]
        assert toss["name"] == "토스뱅크 체크"
        assert toss["theme"] == "theme-toss-check"
        assert toss["metrics"][0]["limit_num"] == 10 and toss["metrics"][0]["unit"] == "회"
        assert toss["metrics"][1]["limit_num"] == 60 and toss["metrics"][1]["unit"] == "회"
        assert "💡손익분기" in toss["public_note"]
        # 여러 번 불러도 중복 병합 없음
        dash2 = main._load_card_dashboard()
        assert [c["id"] for c in dash2["cards"]].count("toss-check") == 1
    finally:
        main._db_enabled = orig_db_enabled
        main._kv_get = orig_kv_get
        main._kv_set = orig_kv_set


# ---------------------------------------------------------------------------
# KB 비즈 티타늄: Biz Favorite·Biz Basic 한도 소진/실적 라우팅
# ---------------------------------------------------------------------------

def _kb_metric(dash, metric_id):
    return next(m for m in _card(dash, "kb-biz")["metrics"] if m["id"] == metric_id)


def test_kb_biz_online_below_limit_accrues_to_online():
    dash = main._default_card_dashboard()
    online = _kb_metric(dash, "kb-online")
    online["used_num"] = 50000
    online.pop("full", None)
    perf = _kb_metric(dash, "kb-perf")
    kb = _card(dash, "kb-biz")
    perf_before, ben_before = perf["used_num"], kb["benefit_num"]

    r = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 12/22 13:00 G마켓 32,340원 일시불 승인")
    assert r["matched"] and r["card_id"] == "kb-biz" and r["amount"] == 32340
    assert online["used_num"] == 50000 + 32340
    assert not online.get("full")
    assert perf["used_num"] == perf_before
    assert kb["benefit_num"] == ben_before + (int(82340 * 0.15) - int(50000 * 0.15))


def test_kb_biz_online_crossing_limit_marks_full_and_excludes_from_perf():
    dash = main._default_card_dashboard()
    online = _kb_metric(dash, "kb-online")
    online["used_num"] = 120000
    online.pop("full", None)
    perf = _kb_metric(dash, "kb-perf")
    kb = _card(dash, "kb-biz")
    perf_before, ben_before = perf["used_num"], kb["benefit_num"]

    # 한도(133,333) 미만에서 일부 적립(2,000P)받아 한도에 닿음 → 이 건은 온라인 칸에 남기고 full, 실적 제외
    r = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 12/22 13:00 G마켓 32,340원 일시불 승인")
    assert r["matched"]
    assert online["used_num"] == 120000 + 32340
    assert online.get("full") is True
    assert perf["used_num"] == perf_before
    assert kb["benefit_num"] == ben_before + (20000 - int(120000 * 0.15))

    # 그 다음 결제건부터 kb-perf(전월 실적 인정)로 보낸다
    r2 = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 12/22 13:05 옥션 49,140원 일시불 승인")
    assert r2["matched"]
    assert online["used_num"] == 120000 + 32340
    assert perf["used_num"] == perf_before + 49140
    assert "한도소진→실적" in perf["sub"] and "49,140원" in perf["sub"]


def test_kb_biz_online_exhausted_routes_to_perf():
    dash = main._default_card_dashboard()
    online = _kb_metric(dash, "kb-online")
    assert online.get("full") is True and online["used_num"] == 242263
    perf = _kb_metric(dash, "kb-perf")
    kb = _card(dash, "kb-biz")
    perf_before, ben_before = perf["used_num"], kb["benefit_num"]

    r = main._apply_card_alert(
        dash, "KB Pay", "KB Pay KB국민카드7056승인 장*제님 85,190원 일시불 12/22 23:55 G마켓 누적1,798,733원"
    )
    assert r["matched"] and r["card_id"] == "kb-biz" and r["amount"] == 85190
    assert online["used_num"] == 242263 and online.get("full") is True
    assert perf["used_num"] == perf_before + 85190
    assert kb["benefit_num"] == ben_before
    assert "한도소진→실적" in perf["sub"] and "85,190원" in perf["sub"]


def test_kb_biz_online_used_ge_limit_without_full_flag_routes_to_perf():
    dash = main._default_card_dashboard()
    online = _kb_metric(dash, "kb-online")
    online["used_num"] = 133333
    online.pop("full", None)
    perf = _kb_metric(dash, "kb-perf")
    perf_before = perf["used_num"]

    r = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 12/22 13:00 옥션 49,140원 일시불 승인")
    assert r["matched"]
    assert online["used_num"] == 133333
    assert perf["used_num"] == perf_before + 49140


def test_kb_biz_mart_below_limit_then_exhausted():
    dash = main._default_card_dashboard()
    mart = _kb_metric(dash, "kb-mart")
    perf = _kb_metric(dash, "kb-perf")
    perf_before = perf["used_num"]

    r = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 12/22 14:00 이마트 20,000원 일시불 승인")
    assert r["matched"]
    assert mart["used_num"] == 20000 and not mart.get("full")
    assert perf["used_num"] == perf_before

    mart["used_num"] = 133333
    mart["full"] = True
    r2 = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 12/22 14:05 홈플러스 15,000원 일시불 승인")
    assert r2["matched"]
    assert mart["used_num"] == 133333
    assert perf["used_num"] == perf_before + 15000
    assert "대형마트 15%" in perf["sub"]


def test_kb_biz_oil_below_limit_then_exhausted():
    dash = main._default_card_dashboard()
    oil = _kb_metric(dash, "kb-oil")
    perf = _kb_metric(dash, "kb-perf")
    perf_before = perf["used_num"]
    assert oil["used_num"] == 90340

    r = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 12/22 15:00 SK에너지 주유 50,000원 일시불 승인")
    assert r["matched"]
    assert oil["used_num"] == 90340 + 50000
    assert perf["used_num"] == perf_before

    oil["used_num"] = 300000
    oil.pop("full", None)
    r2 = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 12/22 15:05 GS칼텍스 주유 40,000원 일시불 승인")
    assert r2["matched"]
    assert oil["used_num"] == 300000
    assert perf["used_num"] == perf_before + 40000


def test_kb_biz_telecom_counts_for_perf_even_when_tel_full():
    dash = main._default_card_dashboard()
    tel = _kb_metric(dash, "kb-tel")
    perf = _kb_metric(dash, "kb-perf")
    kb = _card(dash, "kb-biz")
    assert tel.get("full") is True
    perf_before, ben_before = perf["used_num"], kb["benefit_num"]

    r = main._apply_card_alert(dash, "KB Pay", "KB Pay KB국민카드7056 승인 / 장*제 / 62,370원 12/21 / SK브로드밴드(주)")
    assert r["matched"] and r["card_id"] == "kb-biz"
    assert perf["used_num"] == perf_before + 62370
    assert kb["benefit_num"] == ben_before  # 한도 소진이라 추가 적립 0P
    assert tel["used_num"] == 301160 + 62370


def test_kb_biz_utility_excluded_from_perf_even_when_tel_full():
    dash = main._default_card_dashboard()
    perf = _kb_metric(dash, "kb-perf")
    tel = _kb_metric(dash, "kb-tel")
    perf_before = perf["used_num"]

    r1 = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 12/22 09:00 한국전력공사 101,720원 일시불 승인")
    assert r1["matched"]
    r2 = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 12/22 09:01 국민건강보험공단 121,564원 일시불 승인")
    assert r2["matched"]
    assert perf["used_num"] == perf_before
    assert tel["used_num"] == 301160 + 101720 + 121564


def test_kb_biz_tel_below_limit_accrues_10pct_and_routes_perf_by_type():
    dash = main._default_card_dashboard()
    tel = _kb_metric(dash, "kb-tel")
    tel["used_num"] = 20000
    tel.pop("full", None)
    perf = _kb_metric(dash, "kb-perf")
    kb = _card(dash, "kb-biz")
    perf_before, ben_before = perf["used_num"], kb["benefit_num"]
    base_ben_at_20000 = int(20000 * 0.10)

    # 통신요금: 납부지원 10% 적립 + 전월 실적 인정
    r = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 12/22 10:00 KT 27,740원 일시불 승인")
    assert r["matched"]
    assert tel["used_num"] == 47740
    assert kb["benefit_num"] == ben_before + (int(47740 * 0.10) - base_ben_at_20000)
    assert perf["used_num"] == perf_before + 27740

    # 전기요금: 납부지원 10% 적립은 하되 전월 실적 제외 (1만P 캡 도달)
    perf_mid = perf["used_num"]
    r2 = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 12/22 10:05 한전 101,720원 일시불 승인")
    assert r2["matched"]
    assert tel["used_num"] == 47740 + 101720
    assert tel.get("full") is True
    assert kb["benefit_num"] == ben_before + (10000 - base_ben_at_20000)
    assert perf["used_num"] == perf_mid


def test_kb_biz_generic_merchant_adds_to_perf():
    dash = main._default_card_dashboard()
    perf = _kb_metric(dash, "kb-perf")
    perf_before = perf["used_num"]
    r = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 12/22 18:00 해초롱 17,500원 일시불 승인")
    assert r["matched"]
    assert perf["used_num"] == perf_before + 17500


def test_kb_biz_discount_notice_does_not_touch_metrics():
    dash = main._default_card_dashboard()
    online = _kb_metric(dash, "kb-online")
    perf = _kb_metric(dash, "kb-perf")
    before = (online["used_num"], perf["used_num"])
    text = "KB국민카드 할인내역 안내\n12/18 지마켓\n결제금액 32,340원\n할인금액 970원"
    r = main._apply_card_alert(dash, "KB Pay", text)
    assert r["matched"] and dash["recent_alerts"][0]["discount_only"] is True
    assert (online["used_num"], perf["used_num"]) == before


def test_kb_biz_ktx_is_not_misread_as_telecom():
    dash = main._default_card_dashboard()
    perf = _kb_metric(dash, "kb-perf")
    tel = _kb_metric(dash, "kb-tel")
    perf_before, tel_before = perf["used_num"], tel["used_num"]
    r = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 12/22 19:00 코레일 KTX 50,000원 일시불 승인")
    assert r["matched"]
    assert perf["used_num"] == perf_before + 50000
    assert tel["used_num"] == tel_before


# ---------------------------------------------------------------------------
# 카드판: 서버 월 자동 롤오버 · 지난달 아카이브 · 월 제목 동적화
# ---------------------------------------------------------------------------

def _mem_card_store(monkeypatch):
    store = {}
    monkeypatch.setattr(main, "_db_enabled", lambda: True)
    monkeypatch.setattr(main, "_kv_get", lambda key: store.get(key))
    monkeypatch.setattr(main, "_kv_set", lambda key, value: store.__setitem__(key, value))
    return store


def _kst_dt(year, month, day, hour=0, minute=5):
    from datetime import datetime, timedelta, timezone
    return datetime(year, month, day, hour, minute, tzinfo=timezone(timedelta(hours=9)))


def test_card_dashboard_month_rollover_archives_december_and_resets_counters():
    dash = main._default_card_dashboard()
    dash["month"] = "2026-12"
    kb = _card(dash, "kb-biz")
    _kb_metric(dash, "kb-perf")["used_num"] = 713622
    assert _kb_metric(dash, "kb-online")["used_num"] == 242263
    kb_spend, kb_benefit = kb["spend_num"], kb["benefit_num"]
    # 실제 라이브처럼 '고정 안내 | 월 내역'이 섞인 sub
    ss_ops_before = next(m for m in _card(dash, "samsung-biz")["metrics"] if m["id"] == "ss-ops")
    ss_ops_before["sub"] = (
        "지원: 네이버·쿠팡·G마켓·옥션·11번가·SSG·컬리·삼성쇼핑 / 음식점·편의점·주유·다이소"
        " | 12/15 네이버 91,740 + 12/19 탄산수 17,100 (5,753원 할인)"
    )

    changed = main._ensure_current_month(dash, _kst_dt(2027, 1, 1))
    assert changed is True
    assert dash["month"] == "2027-01"

    hist = dash["history"]["2026-12"]
    assert hist["archived_at"].startswith("2027년 01월 01일")
    hkb = next(c for c in hist["cards_summary"] if c["id"] == "kb-biz")
    assert hkb["spend_num"] == kb_spend and hkb["benefit_num"] == kb_benefit
    hmetrics = {m["id"]: m for m in hkb["metrics"]}
    assert hmetrics["kb-perf"]["used_num"] == 713622
    assert hmetrics["kb-online"]["used_num"] == 242263 and hmetrics["kb-online"]["full"] is True
    assert hmetrics["kb-perf"]["label"].startswith("12월 실적 인정")
    # 다른 카드도 요약에 들어간다
    assert {c["id"] for c in hist["cards_summary"]} == {
        "kb-biz", "samsung-biz", "woori-super", "kb-all", "toss-check"
    }

    for c in dash["cards"]:
        assert c["spend_num"] == 0
        assert c["benefit_num"] == 0
        for m in c["metrics"]:
            assert m["used_num"] == 0
            assert m.get("full") is False

    # 맨 앞 '12월 '만 '1월 '로 바뀐다. '별도 월 2만P'·'별도 월 30만' 같은 문구는 그대로.
    assert _kb_metric(dash, "kb-perf")["label"] == "1월 실적 인정 (목표 80만 · 1구간 40만)"
    online_label = _kb_metric(dash, "kb-online")["label"]
    assert online_label == "온라인 6대몰 15% (별도 월 2만P 한도)"
    assert "(별도 월 30만 원 한도)" in _kb_metric(dash, "kb-oil")["label"]
    assert "월 1만P" in _kb_metric(dash, "kb-tel")["label"]

    # 고정 설정은 유지
    assert kb["name"] == "KB 비즈 티타늄 (7056)"
    assert kb["badge"] == "전월 80만 구간"
    assert kb["theme"] == "theme-kb-biz"
    assert len(kb["autopay"]) == 2
    assert _kb_metric(dash, "kb-perf")["limit_num"] == 800000
    assert _kb_metric(dash, "kb-online")["unit"] == "원"
    # 유예기간 배지·고정 안내는 건드리지 않는다
    ss = _card(dash, "samsung-biz")
    assert ss["badge"] == "12~1월 유예 · 100만 구간"
    ss_perf = next(m for m in ss["metrics"] if m["id"] == "ss-perf")
    assert ss_perf["sub"] == "2월 혜택 받으려면 1월 100만 원 필요"
    ss_ops = next(m for m in ss["metrics"] if m["id"] == "ss-ops")
    assert ss_ops["sub"].startswith("지원:") and "12/15" not in ss_ops["sub"]
    assert _kb_metric(dash, "kb-mart")["sub"].startswith("온라인과 별도 한도")
    # 월 내역(금액) 요약은 비운다
    assert _kb_metric(dash, "kb-perf")["sub"] == ""
    assert kb["benefit_sub"] == ""
    # 고정 설명뿐인 benefit_sub(토스)는 유지
    toss = _card(dash, "toss-check")
    assert toss["benefit_sub"].startswith("대중교통 10회")
    assert toss["public_note"].startswith("무실적 오프라인")
    assert "1월 자동 초기화" in dash["note"] and "직전 12월" in dash["note"]
    assert dash["updated_at"].startswith("2027년 01월 01일")


def test_card_dashboard_same_month_does_not_reset():
    dash = main._default_card_dashboard()
    dash["month"] = "2026-12"
    before = {
        c["id"]: (c["spend_num"], c["benefit_num"], [m["used_num"] for m in c["metrics"]])
        for c in dash["cards"]
    }
    changed = main._ensure_current_month(dash, _kst_dt(2026, 12, 23, 12, 0))
    assert changed is False
    after = {
        c["id"]: (c["spend_num"], c["benefit_num"], [m["used_num"] for m in c["metrics"]])
        for c in dash["cards"]
    }
    assert after == before
    assert dash["month"] == "2026-12"
    assert dash["history"] == {}
    assert _kb_metric(dash, "kb-perf")["label"].startswith("12월 실적 인정")


def test_card_dashboard_missing_month_defaults_to_december_without_reset():
    dash = main._default_card_dashboard()
    dash.pop("month")
    dash.pop("history", None)
    before = _card(dash, "kb-biz")["spend_num"]
    changed = main._ensure_current_month(dash, _kst_dt(2026, 12, 23, 12, 0))
    assert changed is True
    assert dash["month"] == "2026-12"
    assert _card(dash, "kb-biz")["spend_num"] == before
    assert dash["history"] == {}


def test_card_dashboard_history_keeps_only_recent_12_months():
    dash = main._default_card_dashboard()
    dash["month"] = "2026-12"
    dash["history"] = {f"2025-{m:02d}": {"archived_at": "x", "note": "", "cards_summary": []} for m in range(1, 13)}
    dash["history"]["2025-01"]["note"] = "가장 오래된 달"
    main._ensure_current_month(dash, _kst_dt(2027, 1, 1))
    keys = sorted(dash["history"].keys())
    assert len(keys) == 12
    assert "2025-01" not in keys
    assert keys[0] == "2025-02" and keys[-1] == "2026-12"


def test_card_alert_rolls_over_and_counts_new_year_first_alert(monkeypatch):
    monkeypatch.setattr(main, "_kst_now_dt", lambda: _kst_dt(2027, 1, 1))
    dash = main._default_card_dashboard()
    dash["month"] = "2026-12"
    online = _kb_metric(dash, "kb-online")
    assert online["used_num"] == 242263 and online.get("full") is True

    r = main._apply_card_alert(dash, "KB Pay", "KB국민카드(7056) 1/1 00:01 G마켓 30,000원 일시불 승인")
    assert r["matched"] is True and r["card_id"] == "kb-biz"
    assert dash["month"] == "2027-01"
    assert dash["history"]["2026-12"]["cards_summary"][0]["metrics"][1]["used_num"] == 242263
    assert online["used_num"] == 30000 and not online.get("full")
    kb = _card(dash, "kb-biz")
    assert kb["spend_num"] == 30000
    assert kb["benefit_num"] == int(30000 * 0.15)
    assert _kb_metric(dash, "kb-perf")["used_num"] == 0
    assert dash["recent_alerts"][0]["amount"] == 30000
    assert dash["recent_alerts"][0]["time"].startswith("2027년 01월 01일")


def test_card_dashboard_endpoint_rolls_over_on_new_year_alert(client, monkeypatch):
    _mem_card_store(monkeypatch)
    dec = main._default_card_dashboard()
    dec["month"] = "2026-12"
    _kb_metric(dec, "kb-perf")["used_num"] = 713622
    main._save_card_dashboard(dec)
    monkeypatch.setattr(main, "_kst_now_dt", lambda: _kst_dt(2027, 1, 1))
    token = main._card_webhook_token()
    res = client.post(
        "/api/cards/alert",
        headers={"X-Card-Token": token},
        json={"app": "KB Pay", "text": "KB국민카드(7056) 1/1 00:01 G마켓 30,000원 일시불 승인", "token": token},
    )
    assert res.status_code == 200 and res.json()["matched"] is True
    dash = client.get("/api/cards/dashboard", headers=API_HEADERS).json()["dashboard"]
    assert dash["month"] == "2027-01"
    assert dash["history"]["2026-12"]["cards_summary"][0]["metrics"][0]["used_num"] == 713622
    online = _kb_metric(dash, "kb-online")
    assert online["used_num"] == 30000
    assert dash["history"]["2026-12"]["cards_summary"][0]["spend_num"] == 673833


def test_post_card_dashboard_preserves_existing_history_and_sets_month(client, monkeypatch):
    _mem_card_store(monkeypatch)
    stored = main._default_card_dashboard()
    stored["month"] = main._kst_month_key()
    stored["history"] = {"2026-11": {"archived_at": "x", "note": "11월", "cards_summary": []}}
    main._save_card_dashboard(stored)
    payload = {"cards": stored["cards"], "note": "덮어쓰기"}
    res = client.post("/api/cards/dashboard", headers=session_headers(), json=payload)
    assert res.status_code == 200
    saved = client.get("/api/cards/dashboard", headers=API_HEADERS).json()["dashboard"]
    assert saved["history"] == stored["history"]
    assert saved["month"] == main._kst_month_key()
    assert saved["note"] == "덮어쓰기"

