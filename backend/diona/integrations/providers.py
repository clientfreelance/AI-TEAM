"""Official-API adapters. Each has test() (read-only) and the write operations it supports.

None of these is considered working until test() succeeds with real credentials.
"""
import base64
import hashlib
import time
from datetime import datetime, timedelta
from email.message import EmailMessage

from ..config import get_settings
from .base import AmbiguousError, PermanentError, TransientError, call


class Adapter:
    name = ""
    label = ""
    fields: list[str] = []
    publishes: set[str] = set()  # content formats

    def __init__(self, creds: dict):
        self.creds = creds

    def auth(self) -> dict:
        return {"Authorization": f"Bearer {self.creds['access_token']}"}

    def test(self) -> str:
        raise NotImplementedError


class Meta(Adapter):
    def url(self, path: str) -> str:
        return f"https://graph.facebook.com/{get_settings().meta_graph_version}/{path}"

    def get(self, path: str, **params) -> dict:
        return call("GET", self.url(path), params=params, headers=self.auth()).json()

    def post(self, path: str, data: dict, write: bool = True) -> dict:
        return call("POST", self.url(path), json=data, headers=self.auth(), write=write).json()


class Instagram(Meta):
    name, label = "instagram", "Instagram Business"
    fields = ["access_token", "ig_user_id"]
    publishes = {"post", "reel", "story", "carousel"}

    def test(self):
        return self.get(self.creds["ig_user_id"], fields="username").get("username", "")

    def _container(self, data: dict) -> str:
        cid = self.post(f"{self.creds['ig_user_id']}/media", data, write=False)["id"]
        for _ in range(60):
            status = self.get(cid, fields="status_code").get("status_code")
            if status == "FINISHED":
                return cid
            if status == "ERROR":
                raise PermanentError("Instagram could not process the media")
            time.sleep(5)
        raise TransientError("Instagram media still processing")

    def publish(self, fmt: str, caption: str, urls: list[str]) -> str:
        is_video = urls[0].split("?")[0].endswith(".mp4")
        key = "video_url" if is_video else "image_url"
        if fmt == "carousel":
            children = [self._container({"image_url": u, "is_carousel_item": True}) for u in urls]
            data = {"media_type": "CAROUSEL", "children": ",".join(children), "caption": caption}
        else:
            data = {key: urls[0], "caption": caption}
            if fmt == "reel":
                data["media_type"] = "REELS"
            elif fmt == "story":
                data["media_type"] = "STORIES"
        cid = self._container(data)
        return self.post(f"{self.creds['ig_user_id']}/media_publish", {"creation_id": cid})["id"]

    def send_message(self, recipient: str, body: str) -> str:
        return self.post(f"{self.creds['ig_user_id']}/messages",
                         {"recipient": {"id": recipient}, "message": {"text": body}})["message_id"]

    def reply_comment(self, comment_id: str, body: str) -> str:
        return self.post(f"{comment_id}/replies", {"message": body})["id"]

    def metrics(self, media_id: str) -> dict:
        data = self.get(f"{media_id}/insights", metric="reach,likes,comments,saved,shares").get("data", [])
        return {m["name"]: m["values"][0]["value"] for m in data}


class Facebook(Meta):
    name, label = "facebook", "Facebook Page"
    fields = ["access_token", "page_id"]
    publishes = {"post", "reel", "text"}

    def test(self):
        return self.get(self.creds["page_id"], fields="name").get("name", "")

    def publish(self, fmt, caption, urls):
        page = self.creds["page_id"]
        if not urls:
            return self.post(f"{page}/feed", {"message": caption})["id"]
        if urls[0].split("?")[0].endswith(".mp4"):
            return self.post(f"{page}/videos", {"file_url": urls[0], "description": caption})["id"]
        return self.post(f"{page}/photos", {"url": urls[0], "caption": caption})["id"]

    def send_message(self, recipient, body):
        return self.post(f"{self.creds['page_id']}/messages",
                         {"recipient": {"id": recipient}, "messaging_type": "RESPONSE",
                          "message": {"text": body}})["message_id"]

    def reply_comment(self, comment_id, body):
        return self.post(f"{comment_id}/comments", {"message": body})["id"]


class WhatsApp(Meta):
    name, label = "whatsapp", "WhatsApp Business"
    fields = ["access_token", "phone_number_id"]

    def test(self):
        return self.get(self.creds["phone_number_id"], fields="display_phone_number").get("display_phone_number", "")

    def send_message(self, recipient, body):
        data = {"messaging_product": "whatsapp", "to": recipient, "type": "text", "text": {"body": body}}
        return self.post(f"{self.creds['phone_number_id']}/messages", data)["messages"][0]["id"]


class LinkedIn(Adapter):
    name, label = "linkedin", "LinkedIn Company Page"
    fields = ["access_token", "organization_id"]
    publishes = {"text"}

    def auth(self):
        return {**super().auth(), "LinkedIn-Version": get_settings().linkedin_api_version,
                "X-Restli-Protocol-Version": "2.0.0"}

    def test(self):
        url = f"https://api.linkedin.com/rest/organizations/{self.creds['organization_id']}"
        return call("GET", url, headers=self.auth()).json().get("localizedName", "")

    def publish(self, fmt, caption, urls):
        body = {"author": f"urn:li:organization:{self.creds['organization_id']}", "commentary": caption,
                "visibility": "PUBLIC", "lifecycleState": "PUBLISHED",
                "distribution": {"feedDistribution": "MAIN_FEED"}}
        r = call("POST", "https://api.linkedin.com/rest/posts", json=body, headers=self.auth(), write=True)
        return r.headers.get("x-restli-id", "")


class X(Adapter):
    name, label = "x", "X"
    fields = ["access_token"]
    publishes = {"text"}

    def test(self):
        return call("GET", "https://api.x.com/2/users/me", headers=self.auth()).json()["data"]["username"]

    def publish(self, fmt, caption, urls):
        if len(caption) > 280:
            raise PermanentError("post exceeds 280 characters")
        r = call("POST", "https://api.x.com/2/tweets", json={"text": caption}, headers=self.auth(), write=True)
        return r.json()["data"]["id"]


class Google(Adapter):
    """Google access tokens expire hourly; refresh when a refresh token is stored."""

    def auth(self):
        s = get_settings()
        if self.creds.get("refresh_token"):
            r = call("POST", "https://oauth2.googleapis.com/token", data={
                "client_id": s.google_client_id, "client_secret": s.google_client_secret,
                "refresh_token": self.creds["refresh_token"], "grant_type": "refresh_token"})
            return {"Authorization": f"Bearer {r.json()['access_token']}"}
        return super().auth()


class YouTube(Google):
    name, label = "youtube", "YouTube"
    fields = ["refresh_token"]
    publishes = {"short", "video"}

    def test(self):
        r = call("GET", "https://www.googleapis.com/youtube/v3/channels", headers=self.auth(),
                 params={"part": "snippet", "mine": "true"}).json()
        if not r.get("items"):
            raise PermanentError("no channel on this account")
        return r["items"][0]["snippet"]["title"]

    def publish(self, fmt, caption, urls, file_path: str = ""):
        headers = self.auth()
        meta = {"snippet": {"title": caption.split("\n")[0][:95], "description": caption},
                "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False}}
        start = call("POST", "https://www.googleapis.com/upload/youtube/v3/videos", headers=headers,
                     params={"uploadType": "resumable", "part": "snippet,status"}, json=meta)
        with open(file_path, "rb") as f:
            done = call("PUT", start.headers["location"], content=f.read(),
                        headers={**headers, "Content-Type": "video/mp4"}, write=True)
        return done.json()["id"]


class Gmail(Google):
    name, label = "gmail", "Gmail"
    fields = ["refresh_token"]
    base = "https://gmail.googleapis.com/gmail/v1/users/me"

    def test(self):
        return call("GET", f"{self.base}/profile", headers=self.auth()).json()["emailAddress"]

    def send_email(self, to: str, subject: str, body: str) -> str:
        msg = EmailMessage()
        msg["To"], msg["Subject"] = to, subject.replace("\n", " ")
        msg.set_content(body)
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        r = call("POST", f"{self.base}/messages/send", json={"raw": raw}, headers=self.auth(), write=True)
        return r.json()["id"]

    def inbox(self) -> list[dict]:
        headers = self.auth()
        listing = call("GET", f"{self.base}/messages", headers=headers,
                       params={"q": "in:inbox newer_than:2d", "maxResults": 50}).json()
        out = []
        for ref in listing.get("messages", []):
            msg = call("GET", f"{self.base}/messages/{ref['id']}", headers=headers,
                       params={"format": "full"}).json()
            hdr = {h["name"].lower(): h["value"] for h in msg["payload"].get("headers", [])}
            out.append({"id": msg["id"], "from": hdr.get("from", ""), "subject": hdr.get("subject", ""),
                        "body": _plain_text(msg["payload"]) or msg.get("snippet", "")})
        return out


def _plain_text(part: dict) -> str:
    if part.get("mimeType") == "text/plain" and part.get("body", {}).get("data"):
        data = part["body"]["data"]
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode(errors="replace")
    for child in part.get("parts", []):
        if text := _plain_text(child):
            return text
    return ""


class Calendar(Google):
    name, label = "gcal", "Google Calendar"
    fields = ["refresh_token"]
    base = "https://www.googleapis.com/calendar/v3"

    def test(self):
        return call("GET", f"{self.base}/calendars/primary", headers=self.auth()).json()["id"]

    def busy(self, start: datetime, end: datetime) -> list[dict]:
        r = call("POST", f"{self.base}/freeBusy", headers=self.auth(), json={
            "timeMin": start.isoformat(), "timeMax": end.isoformat(), "items": [{"id": "primary"}]})
        return r.json()["calendars"]["primary"]["busy"]

    def book(self, key: str, summary: str, start: datetime, minutes: int, attendee: str) -> str:
        end = start + timedelta(minutes=minutes)
        if self.busy(start, end):
            raise PermanentError("calendar slot is no longer free")
        event_id = hashlib.sha256(key.encode()).hexdigest()[:40]  # makes the insert idempotent
        body = {"id": event_id, "summary": summary, "start": {"dateTime": start.isoformat()},
                "end": {"dateTime": end.isoformat()}}
        if attendee:
            body["attendees"] = [{"email": attendee}]
        try:
            call("POST", f"{self.base}/calendars/primary/events", params={"sendUpdates": "all"},
                 json=body, headers=self.auth(), write=True)
        except PermanentError as e:
            if "(409)" not in str(e):
                raise
        except AmbiguousError:
            raise TransientError("retrying: event insert is idempotent")
        return event_id


ADAPTERS: dict[str, type[Adapter]] = {a.name: a for a in
                                      (Instagram, Facebook, LinkedIn, YouTube, X, WhatsApp, Gmail, Calendar)}
