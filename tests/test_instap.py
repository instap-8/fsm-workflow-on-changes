import httpx
import pytest

from fsm_workflow_on_changes import instap


def serve(monkeypatch, handler):
    """`instap._http()` na podstawionym transporcie; zwraca listę złapanych żądań."""
    requests = []

    def record(request):
        requests.append(request)
        return handler(request)

    client = httpx.Client(base_url="https://example.invalid/api/v7", transport=httpx.MockTransport(record))
    monkeypatch.setattr(instap, "_http", lambda: client)
    return requests


def test_get_all_reads_pages_until_short_one(monkeypatch):
    rows = [{"slug": f"r{i}"} for i in range(5)]

    def handler(request):
        offset, limit = int(request.url.params["offset"]), int(request.url.params["limit"])
        return httpx.Response(200, json=rows[offset:offset + limit])

    requests = serve(monkeypatch, handler)

    assert instap.get_all("ctx", "def", {"select": "slug"}, page=2) == rows
    assert [r.url.params["offset"] for r in requests] == ["0", "2", "4"]
    assert all(r.url.params["order"] == "slug" and r.url.path == "/api/v7/rest/ctx/def" for r in requests)


def test_get_all_keeps_callers_order(monkeypatch):
    requests = serve(monkeypatch, lambda request: httpx.Response(200, json=[]))

    assert instap.get_all("ctx", "def", {"order": "created_at.desc"}) == []
    assert requests[0].url.params["order"] == "created_at.desc"


def test_upload_file_posts_content_to_record_field(monkeypatch):
    path = "/instap/files/ctx/news/a b/image/zdjęcie.jpg"
    requests = serve(monkeypatch, lambda request: httpx.Response(200, json={"path": path}))

    assert instap.upload_file("ctx", "news", "a b", "image", "zdjęcie.jpg", b"jpeg", "image/jpeg") == {"path": path}
    request = requests[0]
    assert request.method == "POST"
    assert request.url.raw_path.split(b"?")[0] == b"/api/v7/files/ctx/news/a%20b/image"
    assert request.url.params["filename"] == "zdjęcie.jpg"
    assert request.headers["content-type"] == "image/jpeg"
    assert request.content == b"jpeg"


def test_upload_file_error_names_route(monkeypatch):
    serve(monkeypatch, lambda request: httpx.Response(413, json={"message": "za duży"}))

    with pytest.raises(instap.InstapError, match=r"POST /files/ctx/news/x/image: 413 za duży"):
        instap.upload_file("ctx", "news", "x", "image", "a.jpg", b"x", "image/jpeg")


@pytest.fixture
def no_sleep(monkeypatch):
    slept = []
    monkeypatch.setattr(instap.time, "sleep", slept.append)
    return slept


def replies(*responses):
    """Handler oddający kolejno podane odpowiedzi; wyjątek httpx rzuca jak transport."""
    queue = list(responses)

    def handler(request):
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    return handler


def test_repeatable_request_retries_gateway_errors(monkeypatch, no_sleep):
    requests = serve(monkeypatch, replies(httpx.Response(503), httpx.Response(502), httpx.Response(200, json=[{"slug": "a"}])))

    assert instap.get("ctx", "def") == [{"slug": "a"}]
    assert len(requests) == 3
    assert no_sleep == [1, 4]


def test_new_record_is_not_sent_twice(monkeypatch, no_sleep):
    requests = serve(monkeypatch, replies(httpx.Response(503)))

    with pytest.raises(instap.InstapError, match="503"):
        instap.insert("ctx", "def", {"title": "a"})
    assert len(requests) == 1


def test_upsert_retries_like_a_read(monkeypatch, no_sleep):
    requests = serve(monkeypatch, replies(httpx.Response(504), httpx.Response(201, json=[{"slug": "a"}])))

    assert instap.upsert("ctx", "def", {"slug": "a"}) == [{"slug": "a"}]
    assert len(requests) == 2


def test_unsent_post_is_retried(monkeypatch, no_sleep):
    requests = serve(monkeypatch, replies(httpx.ConnectError("down"), httpx.Response(200, json={"path": "/p"})))

    assert instap.upload_file("ctx", "news", "x", "image", "a.jpg", b"x", "image/jpeg") == {"path": "/p"}
    assert len(requests) == 2


def test_gives_up_after_last_delay(monkeypatch, no_sleep):
    requests = serve(monkeypatch, replies(*[httpx.Response(503)] * 4))

    with pytest.raises(instap.InstapError, match="GET ctx/def: 503"):
        instap.get("ctx", "def")
    assert len(requests) == 4
    assert no_sleep == list(instap.RETRY_DELAYS)
