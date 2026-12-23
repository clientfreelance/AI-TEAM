"""Request shape and failure handling of each social adapter, against mocked APIs.

These prove what we send, not that the real platform accepts it.
"""
import json

import httpx
import pytest

from diona.integrations import AmbiguousError, PermanentError, TransientError
from diona.integrations.providers import ADAPTERS

CREDS = {"access_token": "tok", "ig_user_id": "ig1", "page_id": "pg1", "phone_number_id": "ph1",
         "organization_id": "org1"}


def adapter(name):
    return ADAPTERS[name](dict(CREDS))


def body(request):
    return json.loads(request.content)


def paths(seen):
    return [r.url.path.split("/", 2)[-1] for r in seen]


def graph(request):
    if request.method == "GET":
        return httpx.Response(200, json={"status_code": "FINISHED"})
    return httpx.Response(200, json={"id": "new", "message_id": "m1", "messages": [{"id": "wa1"}]})


@pytest.mark.parametrize("fmt,url,expected", [
    ("reel", "https://x/a.mp4?t=1", {"video_url": "https://x/a.mp4?t=1", "media_type": "REELS"}),
    ("story", "https://x/a.mp4", {"video_url": "https://x/a.mp4", "media_type": "STORIES"}),
    ("post", "https://x/a.jpg", {"image_url": "https://x/a.jpg"}),
])
def test_instagram_publish(http, fmt, url, expected):
    seen = http(graph)
    assert adapter("instagram").publish(fmt, "cap", [url]) == "new"
    assert paths(seen) == ["ig1/media", "new", "ig1/media_publish"]
    assert body(seen[0]) == {**expected, "caption": "cap"}
    assert seen[0].headers["authorization"] == "Bearer tok"


def test_instagram_carousel(http):
    seen = http(graph)
    adapter("instagram").publish("carousel", "cap", ["https://x/1.jpg", "https://x/2.jpg"])
    posts = [body(r) for r in seen if r.method == "POST"]
    assert posts[2] == {"media_type": "CAROUSEL", "children": "new,new", "caption": "cap"}


@pytest.mark.parametrize("urls,path", [([], "pg1/feed"), (["https://x/a.mp4"], "pg1/videos"),
                                       (["https://x/a.jpg"], "pg1/photos")])
def test_facebook_publish(http, urls, path):
    seen = http(graph)
    adapter("facebook").publish("post", "cap", urls)
    assert paths(seen) == [path]


@pytest.mark.parametrize("name,path,recipient", [("instagram", "ig1/messages", "u1"),
                                                 ("facebook", "pg1/messages", "u1"),
                                                 ("whatsapp", "ph1/messages", "9198")])
def test_messages(http, name, path, recipient):
    seen = http(graph)
    assert adapter(name).send_message(recipient, "hello")
    assert paths(seen) == [path] and recipient in seen[0].content.decode()


@pytest.mark.parametrize("name,path", [("instagram", "c1/replies"), ("facebook", "c1/comments")])
def test_comment_replies(http, name, path):
    seen = http(graph)
    adapter(name).reply_comment("c1", "thanks")
    assert paths(seen) == [path] and body(seen[0]) == {"message": "thanks"}


def test_linkedin_and_x_posts(http):
    seen = http(lambda r: httpx.Response(201, headers={"x-restli-id": "li1"}, json={"data": {"id": "x1"}}))
    assert adapter("linkedin").publish("text", "news", []) == "li1"
    assert body(seen[0])["author"] == "urn:li:organization:org1" and "linkedin-version" in seen[0].headers
    assert adapter("x").publish("text", "news", []) == "x1"
    assert body(seen[1]) == {"text": "news"}
    with pytest.raises(PermanentError):
        adapter("x").publish("text", "a" * 281, [])
    assert len(seen) == 2


def test_youtube_upload(http, tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"video")

    def handler(r):
        if r.method == "POST":
            return httpx.Response(200, headers={"location": "https://upload.example/session"})
        return httpx.Response(200, json={"id": "yt1"})

    seen = http(handler)
    assert adapter("youtube").publish("short", "Title\nmore", [], file_path=str(video)) == "yt1"
    assert body(seen[0])["snippet"]["title"] == "Title" and seen[1].content == b"video"


@pytest.mark.parametrize("status,error", [(429, TransientError), (500, AmbiguousError), (400, PermanentError)])
def test_write_failures_are_classified(http, status, error):
    http(lambda r: httpx.Response(status))
    for name in ("facebook", "whatsapp", "linkedin", "x"):
        with pytest.raises(error):
            a = adapter(name)
            a.send_message("u", "hi") if name == "whatsapp" else a.publish("text", "hi", [])
