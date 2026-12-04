# SPDX-License-Identifier: AGPL-3.0-or-later
"""Social post text: rendering, hashtags, per-platform character counting and Bluesky facets."""

from __future__ import annotations

from virelo.social import platforms
from virelo.social import text as T


def test_render_adds_link_and_missing_hashtags_once():
    out = T.render("Hi there", ["#Summer Sale!", "news", "News", "123"], "https://a.example/x")
    assert out == "Hi there\n\nhttps://a.example/x\n\n#SummerSale #news"
    # A hashtag or link already in the body is not repeated.
    assert T.render("Read https://a.example/x #news", ["news"], "https://a.example/x") == (
        "Read https://a.example/x #news"
    )
    assert T.render("", ["tag"], "") == "#tag"
    assert T.render("Caption", ["x"], "https://a.example", include_link=False) == "Caption\n\n#x"


def test_clean_hashtags_normalises_dedupes_and_caps():
    assert T.clean_hashtags(["#ok", "OK", "  #Été_2026 ", "123", "#", "a-b"]) == ["ok", "Été_2026", "ab"]
    assert len(T.clean_hashtags([f"t{i}" for i in range(50)])) == T.MAX_HASHTAGS


def test_hashtags_in_ignores_numbers_and_mid_word():
    assert T.hashtags_in("#one two#three #4 #fünf_5 (#six)") == ["one", "fünf_5", "six"]


def test_url_excludes_trailing_punctuation():
    assert [m.group(0) for m in T.URL_RE.finditer("Visit https://example.com/a. Or (http://b.example)!")] == [
        "https://example.com/a",
        "http://b.example",
    ]


def test_mastodon_counts_urls_as_23_and_remote_mentions_by_user():
    text = "Hello https://example.com/a/very/long/path?with=query @bob@mastodon.social"
    assert T.count_mastodon(text) == len("Hello ") + 23 + 1 + len("@bob")
    assert T.count_mastodon("👨‍👩‍👧 é") == 3  # one grapheme for the family, space, é


def test_x_weighted_count():
    assert T.count_x("hello") == 5
    assert T.count_x("日本") == 4  # CJK weighs 2
    assert T.count_x("👍") == 2
    assert T.count_x("👨‍👩‍👧") == 2  # a ZWJ sequence counts once
    assert T.count_x("see https://example.com/a/very/long/path") == 4 + 23
    assert T.count_x("“quotes” – dash") == len("“quotes” – dash")  # general punctuation is light


def test_bluesky_graphemes_and_bytes():
    assert T.count_graphemes("é") == 1
    assert T.utf8_len("é") == 2
    p = platforms.PLATFORMS["bluesky"]
    assert p.problems("x" * 300, []) == []
    assert any("300" in m for m in p.problems("x" * 301, []))
    # 1000 three-byte characters: 1000 graphemes is over 300 too; 3000+ bytes is reported separately.
    msgs = p.problems("€" * 1001, [])
    assert any("3000-byte" in m for m in msgs)


def test_bluesky_facets_use_utf8_byte_offsets():
    text = "héllo #tag https://x.org/p"
    facets = T.bluesky_facets(text)
    assert facets == [
        {
            "index": {"byteStart": 7, "byteEnd": 11},
            "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": "tag"}],
        },
        {
            "index": {"byteStart": 12, "byteEnd": 12 + len("https://x.org/p")},
            "features": [{"$type": "app.bsky.richtext.facet#link", "uri": "https://x.org/p"}],
        },
    ]
    raw = text.encode()
    assert raw[7:11].decode() == "#tag"


def test_split_title():
    assert T.split_title("\n  First <line>\nrest") == ("First line", "\n  First <line>\nrest")
    title, _ = T.split_title("a" * 150)
    assert len(title) == 100 and title.endswith("…")
    assert T.split_title("   ")[0] == ""


def test_platform_limits_and_media_rules():
    P = platforms.PLATFORMS
    assert P["mastodon"].char_limit({"char_limit": 1000}) == 1000
    assert P["mastodon"].char_limit({}) == 500
    assert P["x"].problems("a" * 281, []) == ["Text is 281 characters; X allows 280."]
    ig = P["instagram"].problems("caption", [])
    assert "Instagram needs at least one image or video." in ig
    many = " ".join(f"#t{i}" for i in range(31))
    assert "Instagram allows at most 30 hashtags." in P["instagram"].problems(many, [])
    assert P["youtube"].problems("", [])[0].startswith("Text is") is False
    assert "The first line is the video title; it can't be empty." in P["youtube"].problems("", [])
    assert "Write something or attach media." in P["mastodon"].problems("  ", [])
    # Instagram and TikTok captions do not carry the link (it is not clickable there).
    assert "https://a.example" not in P["instagram"].render("Hi", [], "https://a.example")
    assert "https://a.example" in P["linkedin"].render("Hi", [], "https://a.example")
    # Mastodon and Facebook build link cards themselves: Virelo does not fetch the page for them.
    assert (
        P["mastodon"].builds_own_card and P["facebook"].builds_own_card and not P["bluesky"].builds_own_card
    )
