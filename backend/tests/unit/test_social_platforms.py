# SPDX-License-Identifier: AGPL-3.0-or-later
"""Platform adapters against scripted fake APIs (httpx.MockTransport). No real platform is ever contacted."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from urllib.parse import parse_qs

import httpx
import pytest

from virelo.social import platforms
from virelo.social.platforms import bluesky, mastodon, meta, tiktok, youtube
from virelo.social.platforms.base import AppConfig, LinkCard, MediaItem, PlatformError, PublishRequest

Handler = Callable[[httpx.Request], httpx.Response]


class FakeAPI:
    """Routes (METHOD, host+path) to handlers and records every request."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], Handler | list[Handler]] = {}
        self.requests: list[httpx.Request] = []

    def on(self, method: str, url: str, *handlers: Handler) -> None:
        self.routes[(method, url)] = list(handlers) if len(handlers) > 1 else handlers[0]

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        key = (req.method, f"{req.url.host}{req.url.path}")
        h = self.routes.get(key)
        if h is None:
            return httpx.Response(404, json={"error": f"no route {key}"})
        if isinstance(h, list):
            h = h.pop(0) if len(h) > 1 else h[0]
        return h(req)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self))

    def sent(self, method: str, path_part: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == method and path_part in r.url.path]


def ok(body=None, status: int = 200, **kw) -> Handler:
    return lambda req: httpx.Response(status, json=body if body is not None else {}, **kw)


def form(req: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(req.content.decode()).items()}


def jbody(req: httpx.Request) -> dict:
    return json.loads(req.content)


def image(name: str = "a.jpg", alt: str = "") -> MediaItem:
    return MediaItem(
        asset_id="a1", name=name, mime="image/jpeg", kind="image", size=4, alt=alt, data=b"\xff\xd8xx",
        width=800, height=600,
    )  # fmt: skip


def video(size: int) -> MediaItem:
    return MediaItem(asset_id="v1", name="v.mp4", mime="video/mp4", kind="video", size=size, data=bytes(size))


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(mastodon, "MEDIA_POLL_S", 0)
    monkeypatch.setattr(meta, "CONTAINER_POLL_S", 0)
    monkeypatch.setattr(tiktok, "STATUS_POLL_S", 0)


# ---------------------------------------------------------------------------- Mastodon

M = "masto.example"
INSTANCE = f"https://{M}"


async def test_mastodon_register_authorize_exchange():
    api = FakeAPI()
    api.on("POST", f"{M}/api/v1/apps", ok({"client_id": "cid", "client_secret": "csec"}))
    api.on("POST", f"{M}/oauth/token", ok({"access_token": "tok"}))
    api.on("GET", f"{M}/api/v1/accounts/verify_credentials",
           ok({"id": "42", "username": "alice", "display_name": "Alice", "url": f"{INSTANCE}/@alice"}))  # fmt: skip
    api.on("GET", f"{M}/api/v2/instance", ok({"configuration": {"statuses": {"max_characters": 1000}}}))
    p = platforms.PLATFORMS["mastodon"]
    async with api.client() as http:
        app = await p.register_app(http, INSTANCE, "https://v.example/cb", "https://v.example")
        assert (app.client_id, app.client_secret) == ("cid", "csec")
        assert form(api.requests[0])["scopes"] == mastodon.SCOPES
        url = p.authorize_url(app, redirect_uri="https://v.example/cb", state="st", code_challenge="ch",
                              instance=INSTANCE)  # fmt: skip
        q = parse_qs(httpx.URL(url).query.decode())
        assert url.startswith(f"{INSTANCE}/oauth/authorize?")
        assert (
            q["state"] == ["st"] and q["code_challenge"] == ["ch"] and q["code_challenge_method"] == ["S256"]
        )
        [c] = await p.exchange(http, app, code="code1", redirect_uri="https://v.example/cb", code_verifier="ver",
                               instance=INSTANCE)  # fmt: skip
    tok_req = api.sent("POST", "/oauth/token")[0]
    assert form(tok_req)["code_verifier"] == "ver"
    assert c.profile.handle == "@alice@masto.example" and c.profile.external_id == "42"
    assert c.profile.meta == {"char_limit": 1000}
    assert c.creds == {
        "access_token": "tok",
        "instance": INSTANCE,
        "client_id": "cid",
        "client_secret": "csec",
    }
    assert api.sent("GET", "verify_credentials")[0].headers["authorization"] == "Bearer tok"


async def test_mastodon_char_limit_falls_back_to_v1_and_default():
    p = platforms.PLATFORMS["mastodon"]
    api = FakeAPI()
    api.on("GET", f"{M}/api/v1/instance", ok({"max_toot_chars": 5000}))
    async with api.client() as http:
        assert await p._char_limit(http, INSTANCE) == 5000
    async with FakeAPI().client() as http:
        assert await p._char_limit(http, INSTANCE) == 500


async def test_mastodon_publish_with_media_and_idempotency_key():
    api = FakeAPI()
    api.on("POST", f"{M}/api/v2/media", ok({"id": "m1", "url": None}, status=202))
    api.on(
        "GET", f"{M}/api/v1/media/m1", ok({"id": "m1", "url": None}, status=206), ok({"id": "m1", "url": "u"})
    )
    api.on("POST", f"{M}/api/v1/statuses", ok({"id": "s1", "url": f"{INSTANCE}/@alice/s1"}))
    creds = {"instance": INSTANCE, "access_token": "tok"}
    req = PublishRequest(text="Hello", media=[image(alt="A cat")], idempotency_key="target-1",
                         meta={"visibility": "unlisted"})  # fmt: skip
    async with api.client() as http:
        res = await platforms.PLATFORMS["mastodon"].publish(http, creds, req)
    assert (res.external_id, res.url) == ("s1", f"{INSTANCE}/@alice/s1")
    assert len(api.sent("GET", "/api/v1/media/m1")) == 2
    upload = api.sent("POST", "/api/v2/media")[0]
    assert b"A cat" in upload.content and b'name="file"' in upload.content
    post = api.sent("POST", "/api/v1/statuses")[0]
    assert post.headers["idempotency-key"] == "target-1"
    assert jbody(post) == {"status": "Hello", "visibility": "unlisted", "media_ids": ["m1"]}


@pytest.mark.parametrize(
    ("status", "permanent", "auth"), [(422, True, False), (401, True, True), (503, False, False)]
)
async def test_mastodon_publish_errors(status, permanent, auth):
    api = FakeAPI()
    api.on("POST", f"{M}/api/v1/statuses", ok({"error": "nope"}, status=status))
    async with api.client() as http:
        with pytest.raises(PlatformError) as e:
            await platforms.PLATFORMS["mastodon"].publish(
                http, {"instance": INSTANCE, "access_token": "secret-token"}, PublishRequest(text="x")
            )
    assert (e.value.permanent, e.value.auth) == (permanent, auth)
    assert "nope" in e.value.message and "secret-token" not in e.value.message


async def test_mastodon_metrics_and_revoke():
    api = FakeAPI()
    api.on(
        "GET", f"{M}/api/v1/statuses/s1", ok({"favourites_count": 3, "reblogs_count": 2, "replies_count": 1})
    )
    api.on("POST", f"{M}/oauth/revoke", ok({}))
    p = platforms.PLATFORMS["mastodon"]
    creds = {"instance": INSTANCE, "access_token": "tok", "client_id": "c", "client_secret": "s"}
    async with api.client() as http:
        assert await p.metrics(http, creds, "s1", {}) == {"likes": 3, "reposts": 2, "replies": 1}
        await p.revoke(http, creds, None)
    assert form(api.sent("POST", "/oauth/revoke")[0])["token"] == "tok"


# ---------------------------------------------------------------------------- Bluesky

B = "pds.example"
PDS = f"https://{B}"


def _jwt(exp: int) -> str:
    import base64

    p = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).rstrip(b"=").decode()
    return f"h.{p}.s"


def _bsky_creds() -> dict:
    return {"pds": PDS, "did": "did:plc:abc", "handle": "alice.example", "access_jwt": "acc",
            "refresh_jwt": "ref", "identifier": "alice.example", "app_password": "abcd-efgh-ijkl-mnop"}  # fmt: skip


async def test_bluesky_session_and_profile():
    api = FakeAPI()
    api.on("POST", f"{B}/xrpc/com.atproto.server.createSession",
           ok({"did": "did:plc:abc", "handle": "alice.example", "accessJwt": _jwt(2000000000), "refreshJwt": "r"}))  # fmt: skip
    api.on(
        "GET", f"{B}/xrpc/app.bsky.actor.getProfile", ok({"displayName": "Alice", "avatar": "https://cdn/a"})
    )
    async with api.client() as http:
        c = await platforms.PLATFORMS["bluesky"].create_session(
            http, PDS, "alice.example", "abcd-efgh-ijkl-mnop"
        )
    assert c.profile.external_id == "did:plc:abc" and c.profile.display_name == "Alice"
    assert c.creds["app_password"] == "abcd-efgh-ijkl-mnop" and c.expires_at.timestamp() == 2000000000
    assert jbody(api.requests[0]) == {"identifier": "alice.example", "password": "abcd-efgh-ijkl-mnop"}
    bad = FakeAPI()
    bad.on(
        "POST",
        f"{B}/xrpc/com.atproto.server.createSession",
        ok({"error": "AuthenticationRequired"}, status=401),
    )
    async with bad.client() as http:
        with pytest.raises(PlatformError) as e:
            await platforms.PLATFORMS["bluesky"].create_session(http, PDS, "alice.example", "wrong")
    assert e.value.auth


async def test_bluesky_refresh_falls_back_to_app_password():
    api = FakeAPI()
    api.on("POST", f"{B}/xrpc/com.atproto.server.refreshSession", ok({"error": "ExpiredToken"}, status=400))
    api.on("POST", f"{B}/xrpc/com.atproto.server.createSession",
           ok({"did": "did:plc:abc", "handle": "alice.example", "accessJwt": "new", "refreshJwt": "r2"}))  # fmt: skip
    async with api.client() as http:
        creds, _ = await platforms.PLATFORMS["bluesky"].refresh(http, _bsky_creds())
    assert creds["access_jwt"] == "new" and creds["refresh_jwt"] == "r2"
    ok_api = FakeAPI()
    ok_api.on(
        "POST", f"{B}/xrpc/com.atproto.server.refreshSession", ok({"accessJwt": "fresh", "refreshJwt": "r3"})
    )
    async with ok_api.client() as http:
        creds, _ = await platforms.PLATFORMS["bluesky"].refresh(http, _bsky_creds())
    assert creds["access_jwt"] == "fresh" and ok_api.requests[0].headers["authorization"] == "Bearer ref"


def test_bluesky_record_keys_are_stable_tids():
    t = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
    k1 = bluesky.stable_rkey(t, "target-1")
    assert k1 == bluesky.stable_rkey(t, "target-1")
    assert k1 != bluesky.stable_rkey(t, "target-2")
    assert len(k1) == 13 and set(k1) <= set(bluesky.TID_ALPHABET)
    assert bluesky.stable_rkey(datetime(2026, 12, 5, tzinfo=UTC), "target-1") > k1  # sortable by time


async def test_bluesky_publish_with_facets_images_and_recovery():
    api = FakeAPI()
    api.on("GET", f"{B}/xrpc/com.atproto.repo.getRecord", ok({"error": "RecordNotFound"}, status=400))
    api.on("POST", f"{B}/xrpc/com.atproto.repo.uploadBlob", ok({"blob": {"$type": "blob", "ref": "x"}}))
    api.on(
        "POST",
        f"{B}/xrpc/com.atproto.repo.createRecord",
        ok({"uri": "at://did:plc:abc/app.bsky.feed.post/k"}),
    )
    when = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
    req = PublishRequest(text="Hi #tag https://x.org", media=[image(alt="alt")], idempotency_key="t1",
                         stable_time=when)  # fmt: skip
    async with api.client() as http:
        res = await platforms.PLATFORMS["bluesky"].publish(http, _bsky_creds(), req)
    rkey = bluesky.stable_rkey(when, "t1")
    assert res.url == f"https://bsky.app/profile/alice.example/post/{rkey}"
    body = jbody(api.sent("POST", "createRecord")[0])
    assert body["rkey"] == rkey and body["repo"] == "did:plc:abc"
    rec = body["record"]
    assert rec["text"] == "Hi #tag https://x.org"
    assert [f["features"][0]["$type"].rsplit("#")[1] for f in rec["facets"]] == ["tag", "link"]
    assert rec["embed"]["images"][0] == {"alt": "alt", "image": {"$type": "blob", "ref": "x"},
                                         "aspectRatio": {"width": 800, "height": 600}}  # fmt: skip
    assert api.sent("POST", "uploadBlob")[0].headers["content-type"] == "image/jpeg"
    # A retry after an unknown outcome finds the record and does not post again.
    again = FakeAPI()
    again.on("GET", f"{B}/xrpc/com.atproto.repo.getRecord", ok({"uri": "at://..."}))
    async with again.client() as http:
        res2 = await platforms.PLATFORMS["bluesky"].publish(http, _bsky_creds(), req)
    assert res2.extra == {"recovered": True} and res2.url == res.url
    assert not again.sent("POST", "createRecord")


async def test_bluesky_link_card_with_thumbnail():
    api = FakeAPI()
    api.on("GET", f"{B}/xrpc/com.atproto.repo.getRecord", ok({}, status=404))
    api.on("GET", "img.example/card.png",
           lambda req: httpx.Response(200, headers={"content-type": "image/png"}, content=b"png"))  # fmt: skip
    api.on("POST", f"{B}/xrpc/com.atproto.repo.uploadBlob", ok({"blob": {"ref": "thumb"}}))
    api.on("POST", f"{B}/xrpc/com.atproto.repo.createRecord", ok({}))
    link = LinkCard(
        url="https://site.example/a", title="T", description="D", image_url="https://img.example/card.png"
    )
    async with api.client() as http:
        await platforms.PLATFORMS["bluesky"].publish(
            http, _bsky_creds(), PublishRequest(text="Read", link=link, idempotency_key="t2")
        )
    ext = jbody(api.sent("POST", "createRecord")[0])["record"]["embed"]
    assert ext == {"$type": "app.bsky.embed.external",
                   "external": {"uri": "https://site.example/a", "title": "T", "description": "D",
                                "thumb": {"ref": "thumb"}}}  # fmt: skip


async def test_bluesky_metrics():
    api = FakeAPI()
    api.on("GET", f"{B}/xrpc/app.bsky.feed.getPosts",
           ok({"posts": [{"likeCount": 5, "repostCount": 1, "quoteCount": 1, "replyCount": 2}]}))  # fmt: skip
    async with api.client() as http:
        m = await platforms.PLATFORMS["bluesky"].metrics(
            http, _bsky_creds(), "at://did/app.bsky.feed.post/k", {}
        )
    assert m == {"likes": 5, "reposts": 2, "replies": 2}
    assert "uris=at%3A%2F%2Fdid" in str(api.requests[0].url)


# ---------------------------------------------------------------------------- LinkedIn

APP = AppConfig(client_id="cid", client_secret="csec")


async def test_linkedin_exchange_and_publish_with_image():
    api = FakeAPI()
    api.on(
        "POST", "www.linkedin.com/oauth/v2/accessToken", ok({"access_token": "tok", "expires_in": 5184000})
    )
    api.on("GET", "api.linkedin.com/v2/userinfo", ok({"sub": "abc", "name": "Alice"}))
    api.on("POST", "api.linkedin.com/rest/images",
           ok({"value": {"uploadUrl": "https://upload.example/img", "image": "urn:li:image:1"}}))  # fmt: skip
    api.on("PUT", "upload.example/img", ok({}, status=201))
    api.on("POST", "api.linkedin.com/rest/posts",
           lambda req: httpx.Response(201, headers={"x-restli-id": "urn:li:share:9"}))  # fmt: skip
    p = platforms.PLATFORMS["linkedin"]
    async with api.client() as http:
        [c] = await p.exchange(http, APP, code="c", redirect_uri="https://v/cb", code_verifier="")
        assert c.creds["author"] == "urn:li:person:abc" and c.expires_at is not None
        res = await p.publish(http, {**c.creds, "_api_version": "202701"},
                              PublishRequest(text="Post", media=[image(alt="pic")]))  # fmt: skip
    assert res.external_id == "urn:li:share:9"
    assert res.url == "https://www.linkedin.com/feed/update/urn:li:share:9/"
    post = api.sent("POST", "/rest/posts")[0]
    assert post.headers["linkedin-version"] == "202701"
    assert jbody(post)["content"] == {"media": {"id": "urn:li:image:1", "altText": "pic"}}
    assert api.sent("PUT", "/img")[0].content == b"\xff\xd8xx"


async def test_linkedin_article_and_missing_id():
    api = FakeAPI()
    api.on("POST", "api.linkedin.com/rest/posts", ok({}, status=201))
    async with api.client() as http:
        with pytest.raises(PlatformError, match="did not return its id"):
            await platforms.PLATFORMS["linkedin"].publish(
                http, {"access_token": "t", "author": "urn:li:person:a"},
                PublishRequest(text="x", link=LinkCard(url="https://a.example", title="A")),
            )  # fmt: skip
    body = jbody(api.requests[0])
    assert body["content"]["article"]["source"] == "https://a.example"
    assert api.requests[0].headers["linkedin-version"] == "202610"


# ---------------------------------------------------------------------------- X


async def test_x_exchange_publish_refresh_and_metrics():
    api = FakeAPI()
    api.on("POST", "api.x.com/2/oauth2/token",
           ok({"access_token": "tok", "refresh_token": "r1", "expires_in": 7200}),
           ok({"access_token": "tok2", "refresh_token": "r2", "expires_in": 7200}))  # fmt: skip
    api.on("GET", "api.x.com/2/users/me", ok({"data": {"id": "1", "username": "alice", "name": "Alice"}}))
    api.on("POST", "api.x.com/2/media/upload", ok({"data": {"id": "mid"}}))
    api.on("POST", "api.x.com/2/media/metadata", ok({}))
    api.on("POST", "api.x.com/2/tweets", ok({"data": {"id": "99"}}, status=201))
    api.on("GET", "api.x.com/2/tweets/99",
           ok({"data": {"public_metrics": {"like_count": 4, "retweet_count": 1, "quote_count": 2,
                                           "reply_count": 3, "impression_count": 50}}}))  # fmt: skip
    p = platforms.PLATFORMS["x"]
    async with api.client() as http:
        [c] = await p.exchange(http, APP, code="c", redirect_uri="https://v/cb", code_verifier="ver")
        res = await p.publish(http, c.creds, PublishRequest(text="hi", media=[image(alt="alt text")]))
        new, _ = await p.refresh(http, c.creds, APP)
        m = await p.metrics(http, c.creds, "99", {})
    tok = api.sent("POST", "/oauth2/token")[0]
    assert tok.headers["authorization"] == "Basic Y2lkOmNzZWM="  # base64("cid:csec")
    assert form(tok)["code_verifier"] == "ver"
    assert res.url == "https://x.com/alice/status/99"
    assert jbody(api.sent("POST", "/2/tweets")[0]) == {"text": "hi", "media": {"media_ids": ["mid"]}}
    assert jbody(api.sent("POST", "/media/metadata")[0])["metadata"]["alt_text"]["text"] == "alt text"
    assert new["access_token"] == "tok2" and new["refresh_token"] == "r2"
    assert m == {"likes": 4, "reposts": 3, "replies": 3, "views": 50}


async def test_x_rate_limit_is_transient_with_reset():
    import time

    reset = str(int(time.time()) + 900)
    api = FakeAPI()
    api.on("POST", "api.x.com/2/tweets", ok({"title": "Too Many Requests"}, status=429,
                                            headers={"x-rate-limit-reset": reset}))  # fmt: skip
    async with api.client() as http:
        with pytest.raises(PlatformError) as e:
            await platforms.PLATFORMS["x"].publish(http, {"access_token": "t"}, PublishRequest(text="x"))
    assert not e.value.permanent and 890 <= e.value.retry_after <= 901


# ---------------------------------------------------------------------------- Meta (Facebook, Instagram)

G = f"graph.facebook.com/{meta.GRAPH_VERSION}"


async def test_meta_exchange_lists_pages_and_instagram_accounts():
    api = FakeAPI()
    api.on("GET", f"{G}/oauth/access_token", ok({"access_token": "short"}), ok({"access_token": "long"}))
    api.on("GET", f"{G}/me/accounts", ok({"data": [
        {"id": "p1", "name": "Page One", "access_token": "pt1",
         "instagram_business_account": {"id": "ig1", "username": "pageone"}},
        {"id": "p2", "name": "No token"},
    ]}))  # fmt: skip
    async with api.client() as http:
        out = await platforms.PLATFORMS["facebook"].exchange(
            http, APP, code="c", redirect_uri="https://v/cb", code_verifier=""
        )
    assert [(c.profile.platform, c.profile.external_id) for c in out] == [
        ("facebook", "p1"),
        ("instagram", "ig1"),
    ]
    assert out[1].creds == {"page_id": "p1", "ig_user_id": "ig1", "access_token": "pt1"}
    assert out[1].profile.profile_url == "https://www.instagram.com/pageone/"
    assert api.requests[1].url.params["fb_exchange_token"] == "short"
    assert api.requests[2].url.params["access_token"] == "long"
    assert platforms.app_key("instagram") == "facebook"


async def test_facebook_publish_text_link_and_photos():
    api = FakeAPI()
    api.on("POST", f"{G}/p1/feed", ok({"id": "p1_5"}))
    api.on("POST", f"{G}/p1/photos", ok({"id": "ph1"}), ok({"id": "ph2"}))
    creds = {"page_id": "p1", "access_token": "pt"}
    fb = platforms.PLATFORMS["facebook"]
    async with api.client() as http:
        res = await fb.publish(http, creds, PublishRequest(text="Hi", link=LinkCard(url="https://a.example")))
        assert res.url == "https://www.facebook.com/p1_5"
        assert form(api.requests[-1]) == {"message": "Hi", "access_token": "pt", "link": "https://a.example"}
        await fb.publish(http, creds, PublishRequest(text="Two", media=[image("1.jpg"), image("2.jpg")]))
    feed = api.sent("POST", "/p1/feed")[-1]
    assert b"attached_media%5B0%5D" in feed.content and b"ph2" in feed.content


async def test_instagram_single_image_and_carousel():
    api = FakeAPI()
    created: list[dict] = []

    def container(req):
        created.append(form(req))
        return httpx.Response(200, json={"id": f"c{len(created)}"})

    api.on("POST", f"{G}/ig1/media", container)
    api.on("GET", f"{G}/c1", ok({"status_code": "IN_PROGRESS"}), ok({"status_code": "FINISHED"}))
    for cid in ("c2", "c3", "c4"):
        api.on("GET", f"{G}/{cid}", ok({"status_code": "FINISHED"}))
    api.on("POST", f"{G}/ig1/media_publish", ok({"id": "m1"}))
    api.on("GET", f"{G}/m1", ok({"permalink": "https://www.instagram.com/p/abc/"}))
    creds = {"page_id": "p1", "ig_user_id": "ig1", "access_token": "pt"}
    one = image(alt="desc")
    one.public_url = "https://v.example/api/social/media/tok/a.jpg"
    ig = platforms.PLATFORMS["instagram"]
    async with api.client() as http:
        res = await ig.publish(http, creds, PublishRequest(text="Cap", media=[one]))
        assert res.url == "https://www.instagram.com/p/abc/"
        assert created[0] == {
            "caption": "Cap",
            "image_url": one.public_url,
            "alt_text": "desc",
            "access_token": "pt",
        }
        two = image("b.jpg")
        two.public_url = "https://v.example/api/social/media/tok2/b.jpg"
        await ig.publish(http, creds, PublishRequest(text="Car", media=[one, two]))
    assert created[1]["is_carousel_item"] == "true" and created[3]["media_type"] == "CAROUSEL"
    assert created[3]["children"] == "c2,c3"
    with pytest.raises(PlatformError, match="public link") as e:
        async with api.client() as http:
            await ig.publish(http, creds, PublishRequest(text="x", media=[image()]))
    assert e.value.permanent


async def test_instagram_container_error_is_permanent():
    api = FakeAPI()
    api.on("POST", f"{G}/ig1/media", ok({"id": "c1"}))
    api.on("GET", f"{G}/c1", ok({"status_code": "ERROR", "status": "Unsupported aspect ratio"}))
    m = image()
    m.public_url = "https://v.example/x.jpg"
    async with api.client() as http:
        with pytest.raises(PlatformError, match="aspect ratio") as e:
            await platforms.PLATFORMS["instagram"].publish(
                http, {"ig_user_id": "ig1", "access_token": "t"}, PublishRequest(text="x", media=[m])
            )
    assert e.value.permanent


# ---------------------------------------------------------------------------- YouTube


async def test_youtube_resumable_upload(monkeypatch):
    monkeypatch.setattr(youtube, "CHUNK", 4)
    api = FakeAPI()
    api.on("POST", "www.googleapis.com/upload/youtube/v3/videos",
           lambda req: httpx.Response(200, headers={"location": "https://upload.example/session1"}))  # fmt: skip
    api.on("PUT", "upload.example/session1",
           lambda req: httpx.Response(308, headers={"range": "bytes=0-3"}),
           lambda req: httpx.Response(308, headers={"range": "bytes=0-7"}),
           ok({"id": "vid1"}))  # fmt: skip
    v = video(10)
    req = PublishRequest(text="My title\nLonger description #demo", media=[v], meta={"privacy": "unlisted"})
    async with api.client() as http:
        res = await platforms.PLATFORMS["youtube"].publish(http, {"access_token": "t"}, req)
    assert res.url == "https://www.youtube.com/watch?v=vid1"
    start = api.sent("POST", "/upload/")[0]
    meta_body = jbody(start)
    assert meta_body["snippet"]["title"] == "My title" and meta_body["snippet"]["tags"] == ["demo"]
    assert meta_body["status"]["privacyStatus"] == "unlisted"
    assert start.headers["x-upload-content-length"] == "10"
    ranges = [r.headers["content-range"] for r in api.sent("PUT", "/session1")]
    assert ranges == ["bytes 0-3/10", "bytes 4-7/10", "bytes 8-9/10"]


# ---------------------------------------------------------------------------- TikTok


def test_tiktok_chunks():
    mb = 1024 * 1024
    assert tiktok.chunks(3 * mb) == (3 * mb, 1)
    assert tiktok.chunks(20 * mb) == (20 * mb, 1)
    assert tiktok.chunks(100 * mb) == (32 * mb, 3)  # the last chunk carries the remainder


async def test_tiktok_publish_flow(monkeypatch):
    monkeypatch.setattr(tiktok, "MIN_CHUNK", 4)
    monkeypatch.setattr(tiktok, "CHUNK", 4)
    api = FakeAPI()
    T_ = "open.tiktokapis.com/v2"
    api.on("POST", f"{T_}/post/publish/creator_info/query/",
           ok({"data": {"privacy_level_options": ["SELF_ONLY", "FOLLOWER_OF_CREATOR"]}, "error": {"code": "ok"}}))  # fmt: skip
    api.on("POST", f"{T_}/post/publish/video/init/",
           ok({"data": {"publish_id": "pub1", "upload_url": "https://upload.example/tt"}, "error": {"code": "ok"}}))  # fmt: skip
    api.on("PUT", "upload.example/tt", ok({}, status=206))
    api.on("POST", f"{T_}/post/publish/status/fetch/",
           ok({"data": {"status": "PROCESSING_UPLOAD"}, "error": {"code": "ok"}}),
           ok({"data": {"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [777]}, "error": {"code": "ok"}}))  # fmt: skip
    req = PublishRequest(text="Clip #fun", media=[video(10)], meta={"privacy": "PUBLIC_TO_EVERYONE"})
    async with api.client() as http:
        res = await platforms.PLATFORMS["tiktok"].publish(
            http, {"access_token": "t", "username": "alice"}, req
        )
    assert res.external_id == "777" and res.url == "https://www.tiktok.com/@alice/video/777"
    assert res.extra["privacy"] == "SELF_ONLY"  # the wanted level is not offered to this (unaudited) app
    init = jbody(api.sent("POST", "/video/init/")[0])
    assert init["source_info"] == {
        "source": "FILE_UPLOAD",
        "video_size": 10,
        "chunk_size": 4,
        "total_chunk_count": 2,
    }
    ranges = [r.headers["content-range"] for r in api.sent("PUT", "/tt")]
    assert ranges == ["bytes 0-3/10", "bytes 4-9/10"]


async def test_tiktok_api_errors_are_classified():
    api = FakeAPI()
    api.on("POST", "open.tiktokapis.com/v2/post/publish/creator_info/query/",
           ok({"data": {}, "error": {"code": "access_token_invalid", "message": "expired"}}))  # fmt: skip
    async with api.client() as http:
        with pytest.raises(PlatformError) as e:
            await platforms.PLATFORMS["tiktok"].publish(http, {"access_token": "t"},
                                                        PublishRequest(text="x", media=[video(3)]))  # fmt: skip
    assert e.value.auth


# ---------------------------------------------------------------------------- dry run


def test_describe_never_contains_bytes_or_credentials():
    d = platforms.PLATFORMS["mastodon"].describe(
        PublishRequest(text="Hello", media=[image(alt="x")], link=LinkCard(url="https://a.example"))
    )
    assert d == {
        "platform": "mastodon",
        "text": "Hello",
        "characters": 5,
        "media": [{"asset_id": "a1", "name": "a.jpg", "mime": "image/jpeg", "bytes": 4, "alt": "x"}],
        "link": "https://a.example",
    }
