"""End-to-end handler tests with fake Discord objects (no network)."""
import asyncio
import itertools
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

import jockie_companion.bot as botmod
from jockie_companion.bot import CompanionBot, Config
from jockie_companion.db import Store

_ids = itertools.count(10_000)


class FakeUser:
    def __init__(self, uid, name, display_name, bot=False):
        self.id, self.name, self.display_name, self.bot, self.voice = uid, name, display_name, bot, None
        self.dms = []

    async def send(self, **kw):
        m = SimpleNamespace(id=next(_ids), channel=SimpleNamespace(id=500 + self.id), **kw)
        self.dms.append(m)
        return m


JOCKIE = FakeUser(5, "Jockie Music (1)", "Jockie Music (1)", bot=True)
JOCKIE2 = FakeUser(6, "Jockie Music (2)", "Jockie Music (2)", bot=True)
PANDA = FakeUser(7, "pandafan42", "Panda")
LISTENER = FakeUser(8, "listener", "Listener")


class FakeVoice:
    """Stands in for discord.VoiceChannel (its text chat can receive messages)."""
    def __init__(self, cid, name, members=()):
        self.id, self.name = cid, name
        self.voice_states = {m: object() for m in members}
        self.members = [SimpleNamespace(id=m, bot=m in (JOCKIE.id, JOCKIE2.id)) for m in members]
        self.sent = []

    async def send(self, **kw):
        m = SimpleNamespace(id=next(_ids), add_reaction=AsyncMock(), **kw)
        self.sent.append(m)
        return m


def make_guild(*voice_channels, text_channels=()):
    chans = {c.id: c for c in (*voice_channels, *text_channels)}
    return SimpleNamespace(id=1, name="g", voice_channels=list(voice_channels), stage_channels=[],
                           get_channel=chans.get)


@pytest.fixture
def bot(monkeypatch):
    monkeypatch.setenv("DISCORD_TOKEN", "x")
    for var in ("MUSIC_BOT_IDS", "ANNOUNCE_MODE", "ANNOUNCE_CHANNEL_ID", "WATCH_CHANNEL_IDS", "DM_ON_SAVE",
                "STATS_PREFIX"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(botmod, "VoiceLike", (FakeVoice,))
    b = CompanionBot(Config(), Store(":memory:"))
    b._connection.user = SimpleNamespace(id=999)
    for u in (PANDA, LISTENER):
        u.dms.clear()
    b.get_user = {u.id: u for u in (PANDA, LISTENER)}.get
    b.deleted_dms = []
    b.channel_notices = []

    async def channel_send(cid, content, **kw):
        b.channel_notices.append((cid, content, kw))

    b.get_partial_messageable = lambda cid: SimpleNamespace(
        get_partial_message=lambda mid: SimpleNamespace(delete=AsyncMock(
            side_effect=lambda: b.deleted_dms.append((cid, mid)))),
        send=lambda content, **kw: channel_send(cid, content, **kw),
    )
    return b


def msg(guild, channel, author, content="", embeds=()):
    return SimpleNamespace(
        id=next(_ids), guild=guild, channel=channel, author=author, content=content,
        embeds=list(embeds), components=[], interaction_metadata=None, reference=None,
        add_reaction=AsyncMock(), reply=AsyncMock(), mentions=[],
    )


def now_playing(title, artist):
    e = discord.Embed()
    e.set_author(name="Now Playing")
    e.add_field(name="Track", value=f"{title} by {artist}")
    return e


def added_track(title, artist, requested_by):
    """Shape of the real Jockie 'Added Track' message."""
    e = discord.Embed()
    e.set_author(name="Added Track")
    e.add_field(name="Track", value=f"[{title}](https://open.spotify.com/track/abc) by {artist}")
    e.add_field(name="Estimated time until played", value="04:04")
    e.add_field(name="Track Length", value="02:21")
    e.add_field(name="Position in queue", value="32")
    e.set_footer(text=f"Requested by {requested_by}")
    return e


def heart(user_id, message_id):
    return SimpleNamespace(emoji=SimpleNamespace(name="❤️"), user_id=user_id, member=None,
                           message_id=message_id, channel_id=20)


def test_jockie_flow_requester_announce_and_heart(bot):
    text = SimpleNamespace(id=20, name="music")
    vc = FakeVoice(77, "Chill VC", members=[JOCKIE.id, PANDA.id])
    guild = make_guild(vc, text_channels=[text])

    async def run():
        await bot.on_message(msg(guild, text, PANDA, content="M!p https://open.spotify.com/track/abc"))
        await bot.on_message(msg(guild, text, JOCKIE, embeds=[added_track("GRAILED", "1nonly", "pandafan42")]))
        np = msg(guild, text, JOCKIE, embeds=[now_playing("GRAILED", "1nonly")])
        await bot.on_message(np)

        play = bot.store.play_by_message(np.id)
        assert (play.title, play.artist, play.voice_channel_id) == ("GRAILED", "1nonly", 77)
        assert play.requester_id == PANDA.id  # name in Jockie's footer matched the m! command author
        np.add_reaction.assert_awaited_once_with("❤️")

        # Announced in the voice channel's chat, with a heart and a Save button
        [announcement] = vc.sent
        assert announcement.embed.title == "GRAILED"
        announcement.add_reaction.assert_not_awaited()  # the card has a Save button instead of a ❤️ row

        await bot.on_raw_reaction_add(heart(8, announcement.id))
        assert [l.title for l in bot.store.likes(1, 8)] == ["GRAILED"]
        await bot.on_raw_reaction_remove(heart(8, announcement.id))
        assert bot.store.likes(1, 8) == []

    asyncio.run(run())


def test_no_duplicate_announcement_when_jockie_posts_in_voice_chat(bot):
    vc = FakeVoice(77, "VC", members=[JOCKIE.id])
    guild = make_guild(vc)
    asyncio.run(bot.on_message(msg(guild, vc, JOCKIE, embeds=[now_playing("A", "B")])))
    assert vc.sent == []


def test_announce_off_and_fixed_channel(bot):
    vc = FakeVoice(77, "VC", members=[JOCKIE.id])
    fixed = FakeVoice(88, "now-playing")
    text = SimpleNamespace(id=20, name="music")
    guild = make_guild(vc, fixed, text_channels=[text])

    async def run():
        bot.store.set_announce_settings(1, "off", None)
        await bot.on_message(msg(guild, text, JOCKIE, embeds=[now_playing("A", "B")]))
        assert vc.sent == [] and fixed.sent == []

        bot.store.set_announce_settings(1, "channel", 88)
        await bot.on_message(msg(guild, text, JOCKIE, embeds=[now_playing("C", "D")]))
        assert vc.sent == [] and [m.embed.title for m in fixed.sent] == ["C"]

    asyncio.run(run())


def test_like_keyword_saves_song_in_that_voice_channel(bot):
    """Two Jockie instances in two voice channels: !like saves the one you're listening to."""
    vc1 = FakeVoice(71, "VC 1", members=[JOCKIE.id])
    vc2 = FakeVoice(72, "VC 2", members=[JOCKIE2.id])
    text = SimpleNamespace(id=20, name="music")
    general = SimpleNamespace(id=21, name="general")
    guild = make_guild(vc1, vc2, text_channels=[text, general])

    async def run():
        await bot.on_message(msg(guild, text, JOCKIE, embeds=[now_playing("Song One", "X")]))
        await bot.on_message(msg(guild, text, JOCKIE2, embeds=[now_playing("Song Two", "Y")]))

        await bot.on_message(msg(guild, vc1, PANDA, content="!like"))
        assert [l.title for l in bot.store.likes(1, PANDA.id)] == ["Song One"]

        # A lone heart in an unrelated channel is ignored
        await bot.on_message(msg(guild, general, PANDA, content="❤️"))
        assert len(bot.store.likes(1, PANDA.id)) == 1

        # ...but works in the channel Jockie posts in (falls back to the latest song)
        await bot.on_message(msg(guild, text, PANDA, content="❤️"))
        assert [l.title for l in bot.store.likes(1, PANDA.id)] == ["Song Two", "Song One"]

    asyncio.run(run())


def started_playing(title, artist):
    """Shape of the real Jockie announcement: ':spotify: Started playing <linked title> by <artist>'."""
    return discord.Embed(description=(
        f"<:spotify:1234> Started playing [{title}](https://open.spotify.com/track/xyz) by {artist}"))


def test_request_in_another_channel_still_credited_and_announced(bot):
    """Someone types m!p in #general; Jockie announces in #music; card goes to Jockie's voice chat."""
    music = SimpleNamespace(id=20, name="music")
    general = SimpleNamespace(id=21, name="general")
    vc = FakeVoice(77, "Hangout", members=[JOCKIE.id, PANDA.id])
    guild = make_guild(vc, text_channels=[music, general])

    async def run():
        await bot.on_message(msg(guild, general, PANDA, content="m!play 9mm kurt cobain"))
        np = msg(guild, music, JOCKIE, embeds=[started_playing("9MM (KURT COBAIN)", "GODHANDUSA")])
        await bot.on_message(np)
        play = bot.store.play_by_message(np.id)
        assert (play.title, play.artist, play.requester_id, play.voice_channel_id) == (
            "9MM (KURT COBAIN)", "GODHANDUSA", PANDA.id, 77)
        assert [m.embed.title for m in vc.sent] == ["9MM (KURT COBAIN)"]

    asyncio.run(run())


def test_non_play_commands_are_not_requests(bot):
    music = SimpleNamespace(id=20, name="music")
    guild = make_guild(text_channels=[music])

    async def run():
        await bot.on_message(msg(guild, music, PANDA, content="m!skip"))
        np = msg(guild, music, JOCKIE, embeds=[started_playing("Next Song", "Someone")])
        await bot.on_message(np)
        assert bot.store.play_by_message(np.id).requester_id is None

    asyncio.run(run())


def test_one_request_credits_one_song(bot):
    """Panda's m!p queues a song; the song that starts right after is someone else's, not Panda's."""
    music = SimpleNamespace(id=20, name="music")
    guild = make_guild(text_channels=[music])

    async def run():
        await bot.on_message(msg(guild, music, PANDA, content="M!p https://open.spotify.com/track/abc"))
        await bot.on_message(msg(guild, music, JOCKIE, embeds=[added_track("GRAILED", "1nonly", "pandafan42")]))
        np = msg(guild, music, JOCKIE, embeds=[started_playing("Older Queued Song", "X")])
        await bot.on_message(np)
        assert bot.store.play_by_message(np.id).requester_id is None
        later = msg(guild, music, JOCKIE, embeds=[started_playing("GRAILED", "1nonly")])
        await bot.on_message(later)
        assert bot.store.play_by_message(later.id).requester_id == PANDA.id

    asyncio.run(run())


def run(bot, coro):
    """Run a handler, then let background work (like DM sending) finish, in one event loop."""
    async def go():
        await coro
        await bot.wait_for_background()
    asyncio.run(go())


def _play_one(bot):
    """Jockie plays a song; returns (guild, voice channel, announcement message)."""
    text = SimpleNamespace(id=20, name="music")
    vc = FakeVoice(77, "VC", members=[JOCKIE.id])
    guild = make_guild(vc, text_channels=[text])
    asyncio.run(bot.on_message(msg(guild, text, JOCKIE, embeds=[now_playing("GRAILED", "1nonly")])))
    return guild, vc, vc.sent[0]


def test_saving_dms_a_card_and_unsaving_deletes_it(bot):
    _, _, announcement = _play_one(bot)

    run(bot, bot.on_raw_reaction_add(heart(LISTENER.id, announcement.id)))
    [card] = LISTENER.dms
    assert card.embed.title == "GRAILED"
    assert card.view.children[0].custom_id.startswith("jc:unsave:")
    like = bot.store.likes(1, LISTENER.id)[0]
    assert (like.dm_channel_id, like.dm_message_id) == (card.channel.id, card.id)

    # Hearting the same song again doesn't send a second card
    run(bot, bot.on_raw_reaction_add(heart(LISTENER.id, announcement.id)))
    assert len(LISTENER.dms) == 1

    run(bot, bot.on_raw_reaction_remove(heart(LISTENER.id, announcement.id)))
    assert bot.store.likes(1, LISTENER.id) == []
    assert bot.deleted_dms == [(card.channel.id, card.id)]


def test_remove_button_on_dm_card(bot):
    _, _, announcement = _play_one(bot)
    run(bot, bot.on_raw_reaction_add(heart(LISTENER.id, announcement.id)))
    [card] = LISTENER.dms

    def click(user):
        return SimpleNamespace(
            type=discord.InteractionType.component, data={"custom_id": card.view.children[0].custom_id},
            user=user, message=SimpleNamespace(delete=AsyncMock()),
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()))

    intruder = click(PANDA)
    run(bot, bot.on_interaction(intruder))
    assert len(bot.store.likes(1, LISTENER.id)) == 1  # someone else can't remove it
    intruder.message.delete.assert_not_awaited()

    mine = click(LISTENER)
    run(bot, bot.on_interaction(mine))
    assert bot.store.likes(1, LISTENER.id) == []
    mine.message.delete.assert_awaited_once()


def test_dms_can_be_turned_off(bot):
    _, _, announcement = _play_one(bot)
    bot.store.set_dm_pref(LISTENER.id, False)
    run(bot, bot.on_raw_reaction_add(heart(LISTENER.id, announcement.id)))
    assert LISTENER.dms == []
    assert len(bot.store.likes(1, LISTENER.id)) == 1


def test_ignores_other_bots(bot):
    other = SimpleNamespace(bot=True, id=9, name="SomeOtherBot", display_name="x")
    guild = make_guild()
    m = msg(guild, SimpleNamespace(id=20), other, embeds=[now_playing("X", "Y")])
    asyncio.run(bot.on_message(m))
    assert bot.store.play_by_message(m.id) is None


def test_setup_problems_reports_hidden_and_voice_channels():
    from jockie_companion.bot import setup_problems

    def perms(**granted):
        names = ("view_channel", "read_message_history", "send_messages", "add_reactions", "embed_links")
        return SimpleNamespace(**{n: granted.get(n, True) for n in names})

    def chan(name, p):
        return SimpleNamespace(name=name, permissions_for=lambda me: p)

    guild = SimpleNamespace(
        text_channels=[chan("music", perms()), chan("secret", perms(view_channel=False)),
                       chan("general", perms(add_reactions=False))],
        voice_channels=[chan("Hangout", perms(send_messages=False))], stage_channels=[])
    problems = setup_problems(guild, me=None)
    assert any("can't see 1 text channel(s): #secret" in p and "**View Channel**" in p for p in problems)
    assert any("can't add the ❤️ under songs in #general" in p for p in problems)
    assert any("🔊Hangout" in p and "**Send Messages**" in p for p in problems)
    assert not any("#music" in p for p in problems)


def test_setup_problems_list_music_channels_first():
    from jockie_companion.bot import setup_problems
    hidden = SimpleNamespace(view_channel=False, read_message_history=False, send_messages=False,
                             add_reactions=False, embed_links=False)
    guild = SimpleNamespace(text_channels=[SimpleNamespace(name=n, permissions_for=lambda me: hidden)
                                           for n in ("staff", "clips", "commandes-jockie-panda")],
                            voice_channels=[], stage_channels=[])
    [problem] = setup_problems(guild, me=None)
    assert "#commandes-jockie-panda, #staff, #clips" in problem


def test_save_button_answers_discord_before_sending_dm(bot):
    """Discord requires a reply within 3s; the DM must not hold it up (was '404 Unknown interaction')."""
    _, _, announcement = _play_one(bot)
    order = []
    original_send = LISTENER.send

    async def slow_send(**kw):
        order.append("dm")
        return await original_send(**kw)

    LISTENER.send = slow_send
    try:
        response = SimpleNamespace(send_message=AsyncMock(side_effect=lambda *a, **k: order.append("reply")))
        click = SimpleNamespace(
            type=discord.InteractionType.component,
            data={"custom_id": announcement.view.children[0].custom_id},
            user=LISTENER, response=response)
        run(bot, bot.on_interaction(click))
    finally:
        del LISTENER.send
    assert order == ["reply", "dm"]
    assert len(LISTENER.dms) == 1



# --- stats & p! commands ------------------------------------------------
def _session(bot):
    """Panda requests two songs while Panda and Listener are in voice; Listener hearts one."""
    text = SimpleNamespace(id=20, name="music")
    vc = FakeVoice(77, "VC", members=[JOCKIE.id, PANDA.id, LISTENER.id])
    guild = make_guild(vc, text_channels=[text])

    async def go():
        for title, artist in (("9MM (KURT COBAIN)", "GODHANDUSA"), ("GRAILED", "1nonly")):
            await bot.on_message(msg(guild, text, PANDA, content="m!p " + title))
            await bot.on_message(msg(guild, text, JOCKIE, embeds=[started_playing(title, artist)]))
        await bot.on_raw_reaction_add(heart(LISTENER.id, vc.sent[0].id))
        await bot.wait_for_background()
    asyncio.run(go())
    return guild, text


def command(bot, guild, channel, author, content, mentions=()):
    m = msg(guild, channel, author, content=content)
    m.mentions = list(mentions)
    m.reply = AsyncMock(return_value=SimpleNamespace(edit=AsyncMock()))
    asyncio.run(bot.on_message(m))
    return m.reply


def test_listeners_are_recorded_without_bots(bot):
    _session(bot)
    heard = bot.store.heard_by(1, LISTENER.id)
    assert [p.title for p in heard] == ["GRAILED", "9MM (KURT COBAIN)"]
    assert bot.store.heard_by(1, JOCKIE.id) == []


def test_p_stats_for_self_and_mention(bot):
    guild, text = _session(bot)
    reply = command(bot, guild, text, PANDA, "p!stats")
    embed = reply.call_args.kwargs["embed"]
    assert embed.title == "🎧 Panda · last 30 days"
    assert "Requested **2** songs" in embed.description and "Hit rate: **50%**" in embed.description

    reply = command(bot, guild, text, LISTENER, "p!stats <@7> 7d", mentions=[PANDA])
    assert reply.call_args.kwargs["embed"].title == "🎧 Panda · last 7 days"


def test_p_name_shortcut_lists_their_requests(bot):
    guild, text = _session(bot)
    reply = command(bot, guild, text, LISTENER, "p!panda 7d")
    kw = reply.call_args.kwargs
    assert kw["embed"].title == "🎵 Requested by Panda · last 7 days"
    assert "GRAILED" in kw["embed"].description and "9MM" in kw["embed"].description
    assert isinstance(kw["view"], botmod.SongPager)


def test_p_commands_render(bot):
    guild, text = _session(bot)
    for content, expected in [
        ("p!help", "PandaBot commands"),
        ("P!TOP all", "Server charts"),
        ("p!dj", "DJ leaderboard"),
        ("p!heard", "Heard by Listener"),
        ("p!saved", "Saved by Listener"),
        ("p!history", "Played in g"),
        ("p!match <@7>", "Listener × Panda"),
        ("p!throwback", "Throwback"),
    ]:
        reply = command(bot, guild, text, LISTENER, content, mentions=[PANDA] if "<@7>" in content else [])
        embed = reply.call_args.kwargs["embed"]
        assert expected in (embed.title or "") + (embed.author.name or ""), content


def test_p_unknown_name_and_command(bot):
    guild, text = _session(bot)
    reply = command(bot, guild, text, PANDA, "p!stats nobodyhere")
    assert "don't know anyone called **nobodyhere**" in reply.call_args.args[0]
    reply = command(bot, guild, text, PANDA, "p!zzz")
    assert "Unknown command" in reply.call_args.args[0]


def test_backfill_reads_old_messages(bot):
    from datetime import datetime, timezone

    me = SimpleNamespace(id=999)
    perms = SimpleNamespace(view_channel=True, read_message_history=True)

    def old(author, minutes_ago, content="", embeds=()):
        m = msg(None, None, author, content, embeds)
        m.created_at = datetime.fromtimestamp(1_700_000_000 - minutes_ago * 60, tz=timezone.utc)
        return m

    history = [  # newest first, as Discord returns it
        old(JOCKIE, 1, embeds=[started_playing("Older Song", "Someone")]),
        old(JOCKIE, 5, embeds=[started_playing("GRAILED", "1nonly")]),
        old(PANDA, 5.2, content="m!p grailed"),
        old(PANDA, 9, content="just chatting"),
    ]

    class Channel:
        id, name = 30, "old-music"
        def permissions_for(self, member):
            return perms
        def history(self, limit):
            async def gen():
                for m in history[:limit]:
                    yield m
            return gen()

    channel = Channel()
    guild = SimpleNamespace(id=1, name="g", me=me, text_channels=[channel], voice_channels=[],
                            stage_channels=[], get_channel=lambda cid: None)
    for m in history:
        m.guild, m.channel = guild, channel

    channels, added = asyncio.run(bot.backfill(guild))
    assert (channels, added) == (1, 2)
    plays = bot.store.history(1)
    assert [(p.title, p.requester_id) for p in plays] == [("Older Song", None), ("GRAILED", PANDA.id)]
    assert plays[1].played_at == 1_700_000_000 - 300  # message time, not "now"
    for m in history:
        m.add_reaction.assert_not_awaited()  # no reactions or announcements on old messages

    assert asyncio.run(bot.backfill(guild)) == (1, 0)  # running it again adds nothing


def test_commands_sync_globally_and_old_server_copies_are_removed(bot, monkeypatch):
    from unittest.mock import Mock

    def server(gid, name):
        return SimpleNamespace(id=gid, name=name, me=None, system_channel=None, text_channels=[], voice_channels=[],
                               stage_channels=[])

    old_server, clean_server = server(1, "Test Server"), server(2, "//")
    monkeypatch.setattr(CompanionBot, "guilds", property(lambda self: [old_server, clean_server]))
    bot.tree.sync = AsyncMock()
    bot.tree.clear_commands = Mock()
    # the first server still has the per-server copies an older version registered
    bot.tree.fetch_commands = AsyncMock(side_effect=lambda guild: ["stats"] if guild is old_server else [])

    asyncio.run(bot.on_ready())
    assert [c.kwargs.get("guild") for c in bot.tree.sync.call_args_list] == [None, old_server]
    bot.tree.clear_commands.assert_called_once_with(guild=old_server)

    asyncio.run(bot.on_ready())  # reconnect: no re-registration
    assert bot.tree.sync.await_count == 2

    asyncio.run(bot.on_guild_join(server(3, "Someone else's server")))  # global commands already cover it
    assert bot.tree.sync.await_count == 2


def test_command_sync_failure_is_logged_not_raised(bot, monkeypatch):
    monkeypatch.setattr(CompanionBot, "guilds", property(lambda self: []))
    bot.tree.sync = AsyncMock(side_effect=discord.HTTPException(SimpleNamespace(status=500, reason="x"), "down"))
    asyncio.run(bot.on_ready())


def test_help_and_support_show_kofi_button(bot):
    guild, text = _session(bot)
    invite = "https://discord.com/oauth2/authorize?client_id=999&scope=bot+applications.commands&permissions=117824"
    help_buttons = command(bot, guild, text, PANDA, "p!help").call_args.kwargs["view"].children
    assert [(b.label, b.url) for b in help_buttons] == [
        ("Add to your server", invite), ("Support server", "https://discord.gg/vvShzeYx5E"),
        ("Buy me a coffee", "https://ko-fi.com/jtatuncsoft/tip")]
    for content in ("p!coffee", "p!support"):
        [button] = command(bot, guild, text, PANDA, content).call_args.kwargs["view"].children
        assert button.url == "https://ko-fi.com/jtatuncsoft/tip" and button.style is discord.ButtonStyle.link
    add, support = command(bot, guild, text, PANDA, "p!invite").call_args.kwargs["view"].children
    assert (add.url, support.url) == (invite, "https://discord.gg/vvShzeYx5E")
    assert "Help with server costs" in command(bot, guild, text, PANDA, "p!help").call_args.kwargs["embed"].description


def test_support_link_can_be_turned_off(bot):
    bot.config.support_url = ""
    guild, text = _session(bot)
    kw = command(bot, guild, text, PANDA, "p!help").call_args.kwargs
    assert [b.label for b in kw["view"].children] == ["Add to your server", "Support server"]
    assert "ko-fi" not in kw["embed"].description


class BlockedUser(FakeUser):
    """Someone Discord won't let the bot DM (error 50278 in the real server)."""
    async def send(self, **kw):
        raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"),
                                {"code": 50278, "message": "Cannot send messages to this user"})


def test_blocked_dm_on_heart_tells_them_in_channel_once(bot):
    blocked = BlockedUser(50, "alex", "Alex")
    bot.get_user = {blocked.id: blocked}.get
    _, _, announcement = _play_one(bot)

    run(bot, bot.on_raw_reaction_add(heart(blocked.id, announcement.id)))
    assert [l.title for l in bot.store.likes(1, blocked.id)] == ["GRAILED"]  # still saved
    [(channel_id, text, kw)] = bot.channel_notices
    assert channel_id == 20 and text.startswith("<@50> Saved **GRAILED**") and "Privacy Settings" in text
    assert kw["delete_after"] == 60

    # Another heart soon after: saved, but no second notice (no spam)
    other = bot.store.record_play(1, 20, 4242, botmod.parse_message(botmod.MessageSnapshot(
        embeds=[botmod.EmbedSnapshot(description="Started playing **Other** by X")])))[0]
    bot.store.add_announcement(4243, other)
    run(bot, bot.on_raw_reaction_add(heart(blocked.id, 4243)))
    assert len(bot.store.likes(1, blocked.id)) == 2 and len(bot.channel_notices) == 1


def test_blocked_dm_on_save_button_tells_them_privately(bot):
    blocked = BlockedUser(51, "sam", "Sam")
    bot.get_user = {blocked.id: blocked}.get
    _, _, announcement = _play_one(bot)
    followup = SimpleNamespace(send=AsyncMock())
    click = SimpleNamespace(type=discord.InteractionType.component,
                            data={"custom_id": announcement.view.children[0].custom_id}, user=blocked,
                            response=SimpleNamespace(send_message=AsyncMock()), followup=followup)
    run(bot, bot.on_interaction(click))
    click.response.send_message.assert_awaited_once()  # the normal "Saved" reply
    followup.send.assert_awaited_once()
    assert "won't let me DM you" in followup.send.call_args.args[0]
    assert followup.send.call_args.kwargs == {"ephemeral": True}
    assert bot.channel_notices == []


def test_heart_on_added_track_saves_that_song(bot):
    """In the real server Jockie posts 'Added Track' in #music and 'Started playing' in the voice chat."""
    music = SimpleNamespace(id=20, name="music")
    guild = make_guild(text_channels=[music])
    queued = msg(guild, music, JOCKIE, embeds=[added_track("GRAILED", "1nonly", "pandafan42")])
    asyncio.run(bot.on_message(queued))
    queued.add_reaction.assert_awaited_once_with("❤️")  # so people know they can heart it

    run(bot, bot.on_raw_reaction_add(heart(LISTENER.id, queued.id)))
    assert [(l.title, l.artist) for l in bot.store.likes(1, LISTENER.id)] == [("GRAILED", "1nonly")]
    assert len(LISTENER.dms) == 1  # the DM card, same as any other save

    run(bot, bot.on_raw_reaction_remove(heart(LISTENER.id, queued.id)))
    assert bot.store.likes(1, LISTENER.id) == []
    assert bot.deleted_dms == [(LISTENER.dms[0].channel.id, LISTENER.dms[0].id)]


def test_like_keywords_outside_the_voice_chat(bot):
    music = SimpleNamespace(id=20, name="music")
    general = SimpleNamespace(id=21, name="general")
    vc = FakeVoice(77, "1", members=[JOCKIE.id])
    guild = make_guild(vc, text_channels=[music, general])

    async def go():
        # Jockie: "Added Track" in #music, "Started playing" in the voice chat
        await bot.on_message(msg(guild, music, JOCKIE, embeds=[added_track("GRAILED", "1nonly", "x")]))
        await bot.on_message(msg(guild, vc, JOCKIE, embeds=[started_playing("GRAILED", "1nonly")]))

        await bot.on_message(msg(guild, music, LISTENER, content="❤️"))  # Jockie's channel: counts
        await bot.on_message(msg(guild, general, PANDA, content="!like"))  # explicit command: anywhere
        await bot.on_message(msg(guild, general, PANDA, content="❤️"))  # stray heart in chat: ignored
        await bot.wait_for_background()

    asyncio.run(go())
    assert [l.title for l in bot.store.likes(1, LISTENER.id)] == ["GRAILED"]
    assert [l.title for l in bot.store.likes(1, PANDA.id)] == ["GRAILED"]


FREDBOAT = FakeUser(500, "FredBoat♪♪", "FredBoat♪♪", bot=True)


def fredboat_now_playing(title, artist):
    e = discord.Embed(title="Now Playing", description=f"[{title}](https://youtu.be/x) by {artist}")
    return e


def test_added_music_bot_with_bang_prefix(bot):
    music = SimpleNamespace(id=20, name="music")
    guild = make_guild(text_channels=[music])

    async def go(*messages):
        for m in messages:
            await bot.on_message(m)

    # Not followed yet: ignored
    first = msg(guild, music, FREDBOAT, embeds=[fredboat_now_playing("Clocks", "Coldplay")])
    asyncio.run(go(first))
    assert bot.store.play_by_message(first.id) is None

    bot.store.add_music_bot(1, FREDBOAT.id, "FredBoat", "!")
    bot._music_bot_cache.clear()
    np = msg(guild, music, FREDBOAT, embeds=[fredboat_now_playing("Yellow", "Coldplay")])
    asyncio.run(go(msg(guild, music, PANDA, content="!play yellow coldplay"), np))
    play = bot.store.play_by_message(np.id)
    assert (play.title, play.artist, play.requester_id) == ("Yellow", "Coldplay", PANDA.id)
    np.add_reaction.assert_awaited_once_with("❤️")

    # !like is still a save, not a FredBoat request
    assert not bot.is_play_command("!like", 1)
    # Other servers don't follow FredBoat; Jockie is still followed here
    assert not bot.is_music_bot(FREDBOAT, 2) and bot.is_music_bot(JOCKIE, 1)


def test_musicbot_check_reports_how_messages_were_read(bot):
    music = SimpleNamespace(id=20, name="music")
    guild = make_guild(text_channels=[music])
    asyncio.run(bot.on_message(msg(guild, music, JOCKIE, embeds=[started_playing("GRAILED", "1nonly")])))
    asyncio.run(bot.on_message(msg(guild, music, JOCKIE, embeds=[discord.Embed(description="There are no more tracks")])))

    check = bot.tree.get_command("musicbot").get_command("check")
    interaction = SimpleNamespace(guild_id=1, response=SimpleNamespace(send_message=AsyncMock()))
    asyncio.run(check.callback(interaction, None))
    kw = interaction.response.send_message.call_args.kwargs
    [field] = kw["embed"].fields
    assert "▶️ Now playing: **GRAILED** — 1nonly" in field.value
    assert "Not a song message: There are no more tracks" in field.value
    assert kw["file"].filename == "music_bot_messages.json" and kw["ephemeral"]



def test_forgetme_deletes_a_persons_data_after_confirming(bot):
    guild, text = _session(bot)  # Panda requested two songs and was in voice; Listener saved one
    run(bot, bot.on_raw_reaction_add(heart(PANDA.id, bot.store.history(1)[0].message_id)))
    assert bot.store.likes(1, PANDA.id) and bot.store.heard_by(1, PANDA.id)

    forgetme = bot.tree.get_command("forgetme")
    asked = SimpleNamespace(user=PANDA, response=SimpleNamespace(send_message=AsyncMock()))
    asyncio.run(forgetme.callback(asked))
    kw = asked.response.send_message.call_args.kwargs
    assert kw["ephemeral"] and "can't be undone" in asked.response.send_message.call_args.args[0]
    confirm, cancel = kw["view"].children

    click = SimpleNamespace(user=PANDA, response=SimpleNamespace(edit_message=AsyncMock()))
    run(bot, confirm.callback(click))
    assert "Deleted 1 saved song" in click.response.edit_message.call_args.kwargs["content"]
    assert bot.store.likes(1, PANDA.id) == [] and bot.store.heard_by(1, PANDA.id) == []
    assert all(p.requester_id != PANDA.id for p in bot.store.history(1))
    assert len(bot.store.history(1)) == 2  # the server's play history stays
    assert bot.deleted_dms  # their DM card was removed too
    assert [l.title for l in bot.store.likes(1, LISTENER.id)] == ["9MM (KURT COBAIN)"]  # others untouched


def test_welcome_post_on_join_explains_there_is_nothing_to_set_up(bot):
    def chan(name, ok=True):
        p = SimpleNamespace(view_channel=ok, send_messages=ok, embed_links=ok, read_message_history=ok,
                            add_reactions=ok)
        return SimpleNamespace(name=name, permissions_for=lambda me: p, send=AsyncMock())

    rules, general, music = chan("rules", ok=False), chan("general"), chan("music-requests")
    guild = SimpleNamespace(id=3, name="new", me=None, system_channel=rules, voice_channels=[],
                            stage_channels=[], text_channels=[rules, general, music])
    asyncio.run(bot.on_guild_join(guild))
    rules.send.assert_not_awaited()  # can't post in the system channel → a music channel instead
    general.send.assert_not_awaited()
    embed = music.send.call_args.kwargs["embed"]
    assert "nothing to set up" in embed.description and "p!help" in embed.description
    assert "Jockie and Musico don't need it" in embed.description
    assert "/setupcheck" in embed.description  # #rules is hidden from it, so it says so

    locked = SimpleNamespace(id=4, name="locked", me=None, system_channel=None, voice_channels=[],
                             stage_channels=[], text_channels=[chan("staff", ok=False)])
    asyncio.run(bot.on_guild_join(locked))  # nowhere to post: no error


def test_musicbot_add_says_jockie_needs_no_setup(bot):
    add = bot.tree.get_command("musicbot").get_command("add")
    interaction = SimpleNamespace(guild_id=1, response=SimpleNamespace(send_message=AsyncMock()))
    asyncio.run(add.callback(interaction, JOCKIE2, None))
    assert "already followed automatically" in interaction.response.send_message.call_args.args[0]
    assert bot.store.music_bots(1) == []


def test_usage_is_owner_only_and_sent_by_dm(bot, monkeypatch):
    guild, text = _session(bot)
    run(bot, bot.on_raw_reaction_add(heart(PANDA.id, bot.store.history(1)[0].message_id)))
    bot._owner_ids = {PANDA.id}
    bot._connection._guilds = {1: SimpleNamespace(id=1, name="Lo-Fi Lounge", member_count=42),
                               2: SimpleNamespace(id=2, name="Quiet Place", member_count=7,
                                                  preferred_locale=discord.Locale.russian)}

    asked = msg(guild, text, PANDA, content="p!usage")
    asyncio.run(bot.on_message(asked))
    asked.add_reaction.assert_awaited_once_with("📬")
    asked.reply.assert_not_awaited()  # nothing about other servers is posted in the channel
    report = PANDA.dms[-1].embed.description
    assert "**2** servers" in report
    assert "**Lo-Fi Lounge** · 42 members · ? · 2 plays/wk · 2 saves" in report
    assert "**Quiet Place** · 7 members · ru · no songs yet" in report

    dms_before = len(LISTENER.dms)
    stranger = msg(guild, text, LISTENER, content="p!usage")
    asyncio.run(bot.on_message(stranger))
    assert len(LISTENER.dms) == dms_before
    assert "Unknown command" in stranger.reply.call_args.args[0]


def test_usage_totals_and_older_databases(tmp_path):
    import sqlite3
    from jockie_companion.usage import usage

    old = tmp_path / "old.db"
    with sqlite3.connect(old) as conn:  # a database from before likes, music bots etc. existed
        conn.execute("CREATE TABLE plays (guild_id INTEGER, played_at REAL, requester_id INTEGER,"
                     " title TEXT, artist TEXT)")
        conn.executemany("INSERT INTO plays VALUES (?, ?, ?, ?, ?)",
                         [(1, 9e9, 7, "A", "x"), (1, 9e9, 8, "a", "X"), (2, 1, None, "B", None)])
    u = usage(sqlite3.connect(f"file:{old}?mode=ro", uri=True), now=9e9 + 60)
    assert (u.servers_active, u.servers_7d, u.plays, u.plays_7d, u.requesters, u.saves) == (2, 1, 3, 2, 2, 0)
    assert u.servers[1].plays == 2 and u.servers[2].last_play == 1
    assert u.top_week == [("A", "x", 2)]


def _blind_setup(bot, listeners=(PANDA.id,)):
    me = SimpleNamespace(id=999)
    allowed = SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)
    vc = FakeVoice(77, "VC", members=[JOCKIE.id, *listeners])
    vc.permissions_for = lambda member: allowed
    vc.guild = SimpleNamespace(id=1, me=me, system_channel=None, text_channels=[])
    return vc


def test_music_bot_in_voice_with_no_messages_gets_one_notice_a_week(bot):
    vc = _blind_setup(bot)
    assert asyncio.run(bot.check_blind(JOCKIE, vc, time_now() - 400, delay=0))
    [notice] = vc.sent
    assert "Jockie Music (1)** has been in here for a few minutes" in notice.content and "/setupcheck" in notice.content
    assert not asyncio.run(bot.check_blind(JOCKIE, vc, time_now() - 400, delay=0))  # not again this week
    assert len(vc.sent) == 1


def test_no_notice_when_its_messages_were_seen_or_nobody_listens(bot):
    vc = _blind_setup(bot)
    bot._music_seen[1] = time_now()
    assert not asyncio.run(bot.check_blind(JOCKIE, vc, time_now() - 400, delay=0))
    empty = _blind_setup(bot, listeners=())
    bot._music_seen.clear()
    assert not asyncio.run(bot.check_blind(JOCKIE, empty, time_now() - 400, delay=0))
    assert not vc.sent and not empty.sent


def test_voice_join_starts_one_check_per_server(bot, monkeypatch):
    started = []

    async def fake_check(member, channel, joined_at, delay=0):
        started.append(channel.id)
    monkeypatch.setattr(bot, "check_blind", fake_check)
    vc = _blind_setup(bot)
    jockie = SimpleNamespace(id=JOCKIE.id, name=JOCKIE.name, bot=True, guild=vc.guild)
    person = SimpleNamespace(id=PANDA.id, name="pandafan42", bot=False, guild=vc.guild)
    left, joined = SimpleNamespace(channel=None), SimpleNamespace(channel=vc)

    async def go():
        await bot.on_voice_state_update(person, left, joined)  # people don't trigger it
        await bot.on_voice_state_update(jockie, left, joined)
        await bot.on_voice_state_update(jockie, left, joined)  # already checking this server
        await asyncio.sleep(0)
    asyncio.run(go())
    assert started == [77]


def test_empty_results_point_to_setupcheck_until_a_song_is_logged(bot):
    music = SimpleNamespace(id=20, name="music")
    guild = make_guild(text_channels=[music])
    top = msg(guild, music, PANDA, content="p!history")
    asyncio.run(bot.on_message(top))
    assert "/setupcheck" in top.reply.call_args.kwargs["embed"].description

    _session(bot)
    again = msg(guild, music, PANDA, content="p!history 1h")
    asyncio.run(bot.on_message(again))
    assert "/setupcheck" not in (again.reply.call_args.kwargs["embed"].description or "")


def time_now():
    import time
    return time.time()


MUSICO = FakeUser(810540985032900648, "Musico", "Musico", bot=True)


def musico_post(guild, channel, *texts, by=None):
    """Musico posts in the newer component layout: a container of text displays (as captured)."""
    m = msg(guild, channel, MUSICO)
    m.components = [SimpleNamespace(children=[SimpleNamespace(content=t) for t in texts])]
    if by:  # its reply to someone's /play
        m.interaction_metadata = SimpleNamespace(user=by)
    return m


def test_musico_is_followed_everywhere_and_its_songs_are_logged(bot):
    text = SimpleNamespace(id=20, name="music")
    vc = FakeVoice(77, "Chill VC", members=[MUSICO.id, PANDA.id])
    guild = make_guild(vc, text_channels=[text])
    assert bot.is_music_bot(MUSICO, 1) and bot.is_music_bot(MUSICO, 2)  # no /musicbot add needed

    queued = musico_post(guild, text, "**#2 Track Queued - 03:21**",
                         "**[Weezer - Island In The Sun](https://musicobot.xyz)** has been added", by=PANDA)
    np = musico_post(guild, text, "### <:Soundbar_white:1395127270506631199> NowPlaying",
                     "[Weezer - Island In The Sun (Official Music Video)](https://musicobot.xyz)\n"
                     "> Duration: `03:21`  \n> Requested by pandafan42")

    async def run():
        await bot.on_message(queued)
        await bot.on_message(np)
    asyncio.run(run())

    play = bot.store.play_by_message(np.id)
    assert (play.title, play.artist, play.voice_channel_id) == ("Island In The Sun", "Weezer", 77)
    assert play.requester_id == PANDA.id  # from the /play reply, though Musico's post only prints a name
    assert play.url is None and play.length_seconds == 201
    np.add_reaction.assert_awaited_once_with("❤️")
    [card] = vc.sent
    assert card.embed.title == "Island In The Sun"


def test_musicbot_add_says_musico_needs_no_setup(bot):
    add = bot.tree.get_command("musicbot").get_command("add")
    interaction = SimpleNamespace(guild_id=1, response=SimpleNamespace(send_message=AsyncMock()))
    asyncio.run(add.callback(interaction, MUSICO, None))
    assert "already followed automatically" in interaction.response.send_message.call_args.args[0]
    assert bot.store.music_bots(1) == []


def test_backfill_counts_musico_queued_posts_since_it_deletes_now_playing(bot):
    from datetime import datetime, timezone

    perms = SimpleNamespace(view_channel=True, read_message_history=True)
    base = 1_700_000_000

    def queued(title, minutes_ago, by=None):
        m = musico_post(None, None, "**#2 Track Queued - 03:21**",
                        f"**[{title}](https://musicobot.xyz)** has been added", by=by)
        m.created_at = datetime.fromtimestamp(base - minutes_ago * 60, tz=timezone.utc)
        return m

    history = [  # newest first; Musico's NowPlaying posts are already gone
        queued("Caught Live", 10),
        queued("Weezer - Island In The Sun", 30, by=PANDA),
    ]

    class Channel:
        id, name = 30, "music"
        def permissions_for(self, member):
            return perms
        def history(self, limit):
            async def gen():
                for m in history[:limit]:
                    yield m
            return gen()

    channel = Channel()
    guild = SimpleNamespace(id=1, name="g", me=SimpleNamespace(id=999), text_channels=[channel],
                            voice_channels=[], stage_channels=[], get_channel=lambda cid: None)
    for m in history:
        m.guild, m.channel = guild, channel
    # "Caught Live" was logged from its now-playing post a few minutes after it was queued
    live = parse_np("Caught Live")
    bot.store.record_play(1, 30, 1, live, at=base - 10 * 60 + 240)

    assert asyncio.run(bot.backfill(guild)) == (1, 1)
    plays = bot.store.history(1)
    assert [(p.title, p.artist) for p in plays] == [("Caught Live", None), ("Island In The Sun", "Weezer")]
    weezer = plays[1]
    assert (weezer.requester_id, weezer.played_at, weezer.length_seconds) == (PANDA.id, base - 30 * 60, 201)
    assert bot.store.pop_pending(1, "Island In The Sun") is None  # old posts don't wait for a now-playing post
    assert asyncio.run(bot.backfill(guild)) == (1, 0)  # running it again adds nothing


def parse_np(title):
    from jockie_companion.parser import Kind, Track
    return Track(kind=Kind.NOW_PLAYING, title=title)


def _slash(guild_id, kind=discord.InteractionType.application_command):
    return SimpleNamespace(guild_id=guild_id, type=kind,
                           response=SimpleNamespace(send_message=AsyncMock()))


def test_account_installs_in_servers_without_pandabot_get_an_add_button(bot, monkeypatch):
    # someone added PandaBot to their account and ran /history in a server PandaBot isn't in
    away = _slash(4242)
    assert asyncio.run(bot.tree.interaction_check(away)) is False
    kw = away.response.send_message.call_args.kwargs
    assert kw["ephemeral"] and "not in this server" in away.response.send_message.call_args.args[0]
    [button] = kw["view"].children
    assert button.url.endswith("&permissions=117824&guild_id=4242")

    # DMs, autocomplete, and servers PandaBot is in go through untouched
    monkeypatch.setattr(bot, "get_guild", lambda gid: SimpleNamespace(id=gid) if gid == 1 else None)
    for ok in (_slash(None), _slash(1), _slash(4242, discord.InteractionType.autocomplete)):
        assert asyncio.run(bot.tree.interaction_check(ok)) is True
        ok.response.send_message.assert_not_awaited()


def test_admin_commands_are_only_offered_to_server_installs(bot):
    def installs(name):
        return bot.tree.get_command(name).to_dict(bot.tree).get("integration_types")

    for admin in ("setupcheck", "musicbot", "announce", "backfill"):
        assert installs(admin) == [0], admin  # 0 = installed to a server
    for everyone in ("history", "likes", "invite", "dms"):
        assert installs(everyone) is None, everyone  # follows the app's install settings
