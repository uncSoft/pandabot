"""Parser tests. The sample messages are guesses at Jockie-style formats; once you
capture real ones with DEBUG_DUMP_PATH, add them here."""
from jockie_companion.parser import (
    EmbedSnapshot,
    Kind,
    MessageSnapshot,
    normalize,
    parse_message,
    youtube_link,
)


def embed(**kw):
    return MessageSnapshot(embeds=[EmbedSnapshot(**kw)])


def test_started_playing_with_link_and_artist():
    t = parse_message(embed(
        description="<:play:123> Started playing **[Blinding Lights](https://www.youtube.com/watch?v=4NRXx6U8ABQ)** by **The Weeknd**",
    ))
    assert t.kind == Kind.NOW_PLAYING
    assert t.title == "Blinding Lights"
    assert t.artist == "The Weeknd"
    assert t.url == "https://www.youtube.com/watch?v=4NRXx6U8ABQ"


def test_now_playing_title_in_embed_title_with_requester_field():
    t = parse_message(embed(
        author_name="Now Playing",
        title="Never Gonna Give You Up",
        url="https://youtu.be/dQw4w9WgXcQ",
        fields=[("Artist", "Rick Astley"), ("Requested by", "<@111222333>"), ("Duration", "3:33")],
    ))
    assert t.kind == Kind.NOW_PLAYING
    assert t.title == "Never Gonna Give You Up"
    assert t.artist == "Rick Astley"
    assert t.url == "https://youtu.be/dQw4w9WgXcQ"
    assert t.requester_id == 111222333


def test_trigger_only_embed_title_is_skipped():
    t = parse_message(embed(
        title="Now Playing",
        description="**Bohemian Rhapsody** `[5:55]`\nRequested by <@42>",
    ))
    assert t.title == "Bohemian Rhapsody"
    assert t.requester_id == 42
    assert t.artist is None


def test_added_to_queue():
    t = parse_message(embed(description="Added **[Levitating](https://open.spotify.com/track/abc)** to the queue"))
    assert t.kind == Kind.QUEUED
    assert t.title == "Levitating"


def test_requested_by_name_not_mistaken_for_artist():
    t = parse_message(embed(description="Started playing **Song A**\nRequested by **someuser**"))
    assert t.title == "Song A"
    assert t.artist is None
    assert t.requester_name == "someuser"


def test_plain_text_content():
    t = parse_message(MessageSnapshot(content="Now playing: Clocks by Coldplay"))
    assert t.kind == Kind.NOW_PLAYING
    assert t.title == "Clocks"
    assert t.artist == "Coldplay"


def test_playlist_add_ignored():
    assert parse_message(embed(description="Added **25 tracks** from **Chill Mix** to the queue")) is None


def test_unrelated_message_ignored():
    assert parse_message(embed(title="Queue", description="1. Song A\n2. Song B")) is None
    assert parse_message(MessageSnapshot(content="hello")) is None


BLANK = "‎"


def test_jockie_added_track_embed_fields():
    """Real Jockie 'Added Track' message (as pasted by the user), embed-field form."""
    t = parse_message(embed(
        author_name="Added Track",
        fields=[
            ("Track", "[GRAILED](https://open.spotify.com/track/0HfCBwaSDXXHVTNLdGoIRd) by [1nonly](https://open.spotify.com/artist/x)"),
            ("Estimated time until played", "04:04"),
            ("Track Length", "02:21"),
            (BLANK, BLANK),
            ("Position in upcoming", "2"),
            ("Position in queue", "32"),
            (BLANK, BLANK),
        ],
        footer_text="Requested by pandafan42",
    ))
    assert t.kind == Kind.QUEUED
    assert (t.title, t.artist) == ("GRAILED", "1nonly")
    assert t.url == "https://open.spotify.com/track/0HfCBwaSDXXHVTNLdGoIRd"
    assert t.requester_name == "pandafan42"


def test_jockie_added_track_plain_values_and_title_header():
    t = parse_message(embed(
        title="Added Track",
        fields=[("Track", "GRAILED by 1nonly"), ("Track Length", "02:21"), ("Requested by", "<@111222333444>")],
    ))
    assert (t.kind, t.title, t.artist, t.requester_id) == (Kind.QUEUED, "GRAILED", "1nonly", 111222333444)


def test_jockie_style_as_text_components():
    """Same message if Jockie uses the newer text-component layout instead of an embed."""
    t = parse_message(embed(description=(
        "### Added Track\n**Track**\nGRAILED by 1nonly\n**Estimated time until played**\n04:04\n"
        "**Track Length**\n02:21\n-# Requested by pandafan42"
    )))
    assert (t.kind, t.title, t.artist, t.requester_name) == (Kind.QUEUED, "GRAILED", "1nonly", "pandafan42")


def test_jockie_started_playing_real_capture():
    """Captured verbatim from Jockie in the test server (zero-width space included)."""
    t = parse_message(embed(description=(
        "<:deezer:837244412492513312> ​ Started playing "
        "[**Nobody Speak** **by** **DJ Shadow**](https://www.deezer.com/track/1391399512)"
    )))
    assert (t.kind, t.title, t.artist) == (Kind.NOW_PLAYING, "Nobody Speak", "DJ Shadow")
    assert t.url == "https://www.deezer.com/track/1391399512"


def test_jockie_plain_by_inside_link():
    t = parse_message(embed(description="Started playing [Stand by Me by Ben E. King](https://x.test/1)"))
    assert (t.title, t.artist) == ("Stand by Me", "Ben E. King")


def test_jockie_skip_and_empty_queue_messages_ignored():
    """Also captured: these must not be logged as plays."""
    assert parse_message(embed(description=(
        "**[Tom Sawyer by Rush](https://www.deezer.com/track/10303625)** has been skipped by "
        "**<@123456789012345678>** (requester privilege)"))) is None
    assert parse_message(embed(description="There are no more tracks")) is None


def test_jockie_started_playing_linked_title():
    """Real Jockie announcement: ':spotify: Started playing 9MM (KURT COBAIN) by GODHANDUSA',
    with the title hyperlinked to its source."""
    t = parse_message(embed(description=(
        "<:spotify:1234567890> Started playing [9MM (KURT COBAIN)](https://open.spotify.com/track/xyz) by GODHANDUSA"
    )))
    assert (t.kind, t.title, t.artist) == (Kind.NOW_PLAYING, "9MM (KURT COBAIN)", "GODHANDUSA")
    assert t.url == "https://open.spotify.com/track/xyz"


def test_jockie_started_playing_bold_link_and_linked_artist():
    t = parse_message(embed(description=(
        "<:spotify:1> Started playing **[9MM (KURT COBAIN)](https://open.spotify.com/track/xyz)** "
        "by **[GODHANDUSA](https://open.spotify.com/artist/a)**"
    )))
    assert (t.title, t.artist) == ("9MM (KURT COBAIN)", "GODHANDUSA")


def test_jockie_started_playing_plain_message_content():
    t = parse_message(MessageSnapshot(content="<:spotify:1> Started playing 9MM (KURT COBAIN) by GODHANDUSA"))
    assert (t.kind, t.title, t.artist) == (Kind.NOW_PLAYING, "9MM (KURT COBAIN)", "GODHANDUSA")


def test_jockie_style_now_playing():
    t = parse_message(embed(author_name="Now Playing", fields=[("Track", "GRAILED by 1nonly")]))
    assert (t.kind, t.title, t.artist) == (Kind.NOW_PLAYING, "GRAILED", "1nonly")


def test_youtube_link():
    assert youtube_link("X", None, "https://youtu.be/abc") == "https://youtu.be/abc"
    assert youtube_link("Clocks", "Coldplay", "https://open.spotify.com/x") == (
        "https://www.youtube.com/results?search_query=Clocks+Coldplay"
    )


def test_normalize():
    assert normalize("Blinding Lights!") == normalize("blinding   lights")


# --- Musico (bot 810540985032900648), captured verbatim in a server via /musicbot check on 2026-12-04.
# It posts in the newer component layout, which PandaBot reads as one description.
MUSICO_QUEUED = (
    "**#2 Track Queued - 03:21**\n"
    "**[Weezer - Island In The Sun](https://musicobot.xyz)** has been added"
)
MUSICO_NOW_PLAYING = (
    "### <:Soundbar_white:1395127270506631199> NowPlaying\n"
    "[Weezer - Island In The Sun (Official Music Video)](https://musicobot.xyz)\n"
    "> Duration: `03:21`  \n> Requested by pandafan42"
)


def test_musico_now_playing():
    t = parse_message(embed(description=MUSICO_NOW_PLAYING))
    assert (t.kind, t.title, t.artist) == (Kind.NOW_PLAYING, "Island In The Sun", "Weezer")
    assert (t.length_seconds, t.requester_name, t.requester_id) == (201, "pandafan42", None)
    assert t.url is None  # every Musico link is its own homepage, not the song
    assert youtube_link(t.title, t.artist, t.url).endswith("search_query=Island+In+The+Sun+Weezer")


def test_musico_queued_matches_its_now_playing():
    q = parse_message(embed(description=MUSICO_QUEUED))
    np = parse_message(embed(description=MUSICO_NOW_PLAYING))
    assert (q.kind, q.title, q.artist, q.length_seconds, q.url) == (
        Kind.QUEUED, "Island In The Sun", "Weezer", 201, None)
    assert normalize(q.title) == normalize(np.title)  # so the queued request carries over


def test_musico_title_without_artist():
    t = parse_message(embed(description=(
        "### <:Soundbar_white:1395127270506631199> NowPlaying\n[Attempt](https://musicobot.xyz)\n"
        "> Duration: `04:42`  \n> Requested by pandafan42")))
    assert (t.kind, t.title, t.artist, t.length_seconds) == (Kind.NOW_PLAYING, "Attempt", None, 282)


def test_musico_skip_ad_and_empty_messages_ignored():
    assert parse_message(MessageSnapshot()) is None
    assert parse_message(embed(author_name="Skipped",
                               description="Skipped to the next track: [“Weezer - Island In The”](https://musicobot.xyz)")) is None
    assert parse_message(embed(author_name="No Limits. No Restrictions.", description=(
        "Get the best experience with our [Premium bot](https://musicobot.xyz/premium) — **no limits, no "
        "restrictions,** now or ever.\n**[Upgrade today](https://musicobot.xyz/premium) and even get your own "
        "Customized Bot** :fire:"))) is None


def test_video_titles_split_only_when_it_looks_like_artist_dash_title():
    def title(text):
        t = parse_message(embed(description=f"Now playing [{text}](https://x.test/1)"))
        return t.title, t.artist
    assert title("Daft Punk - One More Time (Official Audio)") == ("One More Time", "Daft Punk")
    t = parse_message(embed(description="Now playing **Daft Punk - Around The World [Official Video]**"))
    assert (t.title, t.artist) == ("Around The World", "Daft Punk")
    assert title("Song Name - Remastered 2011") == ("Song Name - Remastered 2011", None)
    assert title("A - B - C") == ("A - B - C", None)
    assert title("Bad Guy (Lyrics)") == ("Bad Guy", None)
    assert title("Thriller (feat. Vincent Price)") == ("Thriller (feat. Vincent Price)", None)


def test_youtube_titles_seen_in_real_servers():
    """Titles other music bots passed on from YouTube, as logged before the artist split existed."""
    def split(text):
        t = parse_message(embed(description=f"Now playing **{text}**"))
        return t.title, t.artist
    assert split("Luther Vandross - A Kiss for Christmas (Fireplace Video - Christmas Songs)") == (
        "A Kiss for Christmas", "Luther Vandross")
    assert split("Katy Perry - The One That Got Away \\| Lirik Terjemahan") == ("The One That Got Away", "Katy Perry")
    assert split('Chase Atlantic - "The Walls"') == ("The Walls", "Chase Atlantic")
    assert split("zenkusaa - Supernatural.mp3") == ("Supernatural", "zenkusaa")
    assert split("Rihanna - Stay I want you to stay") == ("Stay I want you to stay", "Rihanna")
    # Some uploads name the song first; a guest credit or a live session gives it away
    assert split("sining (Live at The Cozy Cove) - Dionela ft. Jay R") == (
        "sining (Live at The Cozy Cove)", "Dionela ft. Jay R")
    assert split("Tahanan (Live at The Cozy Cove) - El Manu, Jessy Kang") == (
        "Tahanan (Live at The Cozy Cove)", "El Manu, Jessy Kang")
    assert split("Calvin Harris - Summer (feat. Someone)") == ("Summer (feat. Someone)", "Calvin Harris")
    # Remixes and mashups name the song first, so they're left whole
    assert split("Into You X bye (altare remix) - Ariana Grande (mashup)")[1] is None
    assert split("The Truth That You Leave Remix - DJ Remix. TikTok / Douyin.")[1] is None
