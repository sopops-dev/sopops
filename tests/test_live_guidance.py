from conftest import WS

from sopops_server import extensions


def test_opt_in_and_committed_events_only(client):
    url = f"{WS}/sessions"
    calls = []

    def auth(scopes):
        token = client.post(f"{WS}/tokens", json={"scopes": scopes}).json()["token"]
        return {"Authorization": f"Bearer {token}"}

    def handle(ref, events):
        calls.append(events)
        item = dict(id="a", session_id=ref.session_id, control_id="c", source_seq=1,
                    text="Offer pickup", expires_at="2031-01-01T00:00:00Z")
        return {"guidance": [item, dict(item, session_id="other")], "guidance_pending": not events}

    extensions.add_live_guidance(client.app, handle)
    token = auth(["ingest", "runtime"])
    opt = {"X-Sopops-Guidance": "1"}
    both = {**token, **opt}
    sid = client.post(url + "/open", headers=token, json={"platform": "livekit", "external_id": "job"}).json()["id"]

    def send(headers, *seqs):
        events = [{"seq": seq, "type": "turn", "turn": {"role": "user", "text": "Delivery"}} for seq in seqs]
        return client.post(url + "/livekit/job/events", headers=headers, json={"events": events}).json()

    assert send(token, 0) == {"accepted": 1, "duplicates": 0}
    assert send({**auth(["ingest"]), **opt}, 1) == {"accepted": 1, "duplicates": 0}
    assert not calls
    result = send(both, 1, 2, 2)
    assert (result["accepted"], result["duplicates"]) == (1, 2)
    assert [item["session_id"] for item in result["guidance"]] == [sid]
    assert [event["seq"] for event in calls[0]] == [2]
    assert send(both)["guidance_pending"] is True
    assert calls[-1] == []
    extensions.add_live_guidance(client.app, lambda *args: 1 / 0)
    assert send(both, 3) == {"accepted": 1, "duplicates": 0}
    extensions.add_live_guidance(client.app, handle)
    assert client.post(url + "/livekit/job/close", headers=token).is_success
    assert send(both, 4) == {"accepted": 0, "duplicates": 1}
    assert len(calls) == 2


def test_receipts_require_opt_in_runtime_scope_and_open_livekit_session(client):
    batches = []
    extensions.add_guidance_receipts(client.app, lambda ref, items: batches.append((ref.session_id, items)))
    url = f"{WS}/sessions"
    token = client.post(f"{WS}/tokens").json()["token"]
    ingest = client.post(f"{WS}/tokens", json={"scopes": ["ingest"]}).json()["token"]
    auth = {"Authorization": f"Bearer {token}"}
    enabled = {**auth, "X-Sopops-Guidance": "1"}
    sid = client.post(url + "/open", headers=auth, json={"platform": "livekit", "external_id": "demo"}).json()["id"]
    path = url + "/livekit/demo"
    receipt = {"id": "abc", "received_at": "2026-01-01T10:30:00Z", "applied_at": "2026-01-01T10:30:01Z"}

    def report(headers):
        return client.post(path + "/events", headers=headers, json={"events": [], "receipts": [receipt]})

    for headers in (auth, {**enabled, "Authorization": f"Bearer {ingest}"}):
        assert report(headers).is_success
    assert batches == []
    assert report(enabled).json() == {"accepted": 0, "duplicates": 0}
    assert batches == [(sid, [receipt])]
    receipt["dropped_at"] = receipt.pop("applied_at")
    assert report(enabled).is_success
    assert batches.pop() == (sid, [receipt])
    extensions.add_guidance_receipts(client.app, lambda *_: 1 / 0)
    assert report(enabled).is_success
    extensions.add_guidance_receipts(client.app, lambda *_: batches.append(None))
    assert client.post(path + "/close", headers=auth).is_success
    assert report(enabled).is_success
    assert len(batches) == 1
