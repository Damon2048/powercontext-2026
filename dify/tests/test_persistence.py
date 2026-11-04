import json

from fastapi.testclient import TestClient

from pawnshop.server import create_app

KEY = "test-only-bridge-credential-32-characters"
HEADERS = {"Authorization": "Bearer " + KEY}


def read(client, passport="test-player-0001"):
    response = client.post("/v1/context", data={"passport": passport}, headers=HEADERS)
    assert response.status_code == 200
    return response.json()


def turn(client, action, request_id, item="", snapshot=None):
    snapshot = read(client) if snapshot is None else snapshot
    return client.post(
        "/v1/turn",
        data={
            "passport": "test-player-0001",
            "action": action,
            "item": item,
            "request_id": request_id,
            "memory_context": json.dumps(snapshot, ensure_ascii=False),
        },
        headers=HEADERS,
    )


def test_restart_reuses_actual_powercontext_memory_and_isolates_players(tmp_path):
    with TestClient(create_app(tmp_path, KEY)) as client:
        assert read(client)["memory_ref"] is None
        assert turn(client, "估价", "quote-1", "一场忘记下完的雨").status_code == 200
        assert turn(client, "成交", "trade-1").status_code == 200
        saved = read(client)
    with TestClient(create_app(tmp_path, KEY)) as restarted:
        recovered = read(restarted)
        assert recovered == saved
        assert "一场忘记下完的雨" in turn(restarted, "估价", "quote-2", "一只想辞职的影子").text
        assert read(restarted, "another-player-0002")["state"]["inventory"] == []


def test_retried_write_does_not_duplicate_transaction_and_tampering_is_rejected(tmp_path):
    with TestClient(create_app(tmp_path, KEY)) as client:
        assert turn(client, "估价", "quote-1", "下班的影子").status_code == 200
        before = read(client)
        original = turn(client, "成交", "trade-1", snapshot=before)
        assert original.status_code == 200
        committed = read(client)
        replay = turn(client, "成交", "trade-1", snapshot=before)
        assert replay.status_code == 200 and replay.text == original.text
        assert read(client) == committed
        assert turn(client, "重开", "trade-1").status_code == 409
        tampered = json.loads(json.dumps(committed))
        tampered["state"]["coins"] = 99999
        assert turn(client, "赎回", "tampered", "下班的影子", snapshot=tampered).status_code == 409
        assert read(client) == committed


def test_authentication_and_read_only_actions(tmp_path):
    with TestClient(create_app(tmp_path, KEY)) as client:
        assert client.post("/v1/context", data={"passport": "test-player-0001"}).status_code == 401
        first = read(client)
        assert turn(client, "账本", "ledger-1").status_code == 200
        assert read(client) == first
        assert turn(client, "成交", "no-offer").status_code == 200
        assert read(client) == first
