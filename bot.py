import dataclasses
import json
import os
import random
import urllib.parse
import urllib.request
from typing import Optional

import discord
import yt_dlp
from discord import app_commands
from discord.ext import commands

TOKEN = os.getenv("DISCORD_TOKEN", "ВАШ_ТОКЕН_БОТА")
GUILD_ID = os.getenv("GUILD_ID", "")  # опционально: ID сервера для мгновенных слэш-команд

YDL_OPTS = {
    "format": "bestaudio/best",
    "quiet": True,
    "no_warnings": True,
    "nocheckcertificate": True,
    "default_search": "ytsearch1",   # поиск на YouTube — один лучший результат
    "extract_flat": "in_playlist",   # плейлисты обрабатываем быстро («лениво»)
}

FFMPEG_OPTS = {
    "before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
    "options": "-vn",
}


# ==================== МОДЕЛИ ====================

@dataclasses.dataclass
class Song:
    title: str
    webpage_url: str
    requester: str = ""
    duration: int = 0
    thumbnail: str = ""
    stream_url: Optional[str] = None  # None — достанем прямо перед проигрыванием


class GuildMusic:
    """Состояние плеера для одного сервера"""

    def __init__(self):
        self.queue: list[Song] = []
        self.now: Optional[Song] = None
        self.source: Optional[discord.PCMVolumeTransformer] = None
        self.volume: float = 0.5
        self.text_channel: Optional[discord.abc.Messageable] = None


music_states: dict[int, GuildMusic] = {}


def get_music(guild_id: int) -> GuildMusic:
    if guild_id not in music_states:
        music_states[guild_id] = GuildMusic()
    return music_states[guild_id]


def fmt_duration(sec: int) -> str:
    m, s = divmod(int(sec), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def now_playing_embed(song: Song) -> discord.Embed:
    em = discord.Embed(
        title="🎵 Сейчас играет",
        description=f"[{song.title}]({song.webpage_url})",
        color=discord.Color.green(),
    )
    if song.duration:
        em.add_field(name="Длительность", value=fmt_duration(song.duration))
    em.add_field(name="Заказал", value=song.requester or "—")
    if song.thumbnail:
        em.set_thumbnail(url=song.thumbnail)
    return em


# ==================== ПОИСК / ИЗВЛЕЧЕНИЕ ====================

def _extract(query: str) -> list[dict]:
    """yt-dlp: один dict (видео) или список dict (поиск / плейлист)."""
    with yt_dlp.YoutubeDL(YDL_OPTS) as ydl:
        info = ydl.extract_info(query, download=False)
    if not info:
        return []
    entries = info.get("entries")
    return [info] if entries is None else [e for e in entries if e]


def _song_from(entry: dict, requester: str) -> Song:
    """Полные записи сразу содержат stream-url, «плоские» — нет."""
    full = entry.get("_type") in (None, "video")
    page = entry.get("webpage_url") or entry.get("url") or ""
    if not page and entry.get("id"):
        page = f"https://www.youtube.com/watch?v={entry['id']}"
    return Song(
        title=entry.get("title") or page or "Без названия",
        webpage_url=page,
        requester=requester,
        duration=int(entry.get("duration") or 0),
        thumbnail=entry.get("thumbnail") or "",
        stream_url=entry.get("url") if full else None,
    )


def _spotify_title(url: str) -> Optional[str]:
    """Название трека из ссылки Spotify через публичный oEmbed (без API-ключа)."""
    try:
        api = f"https://open.spotify.com/oembed?url={urllib.parse.quote(url)}"
        with urllib.request.urlopen(api, timeout=5) as resp:
            return json.loads(resp.read().decode()).get("title")
    except Exception:
        return None


# ==================== БОТ ====================

class MusicBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True  # для префиксных команд (!play)
        super().__init__(command_prefix="!", intents=intents)

        # Чтобы слэш-команды появились мгновенно на одном сервере, используйте:
        # guild = discord.Object(id=ВАШ_ID_СЕРВЕРА)
        # self.tree.copy_global_to(guild=guild); await self.tree.sync(guild=guild)

    async def setup_hook(self):
        # Мгновенный синк слэш-команд на один сервер, если задан GUILD_ID
        if GUILD_ID and GUILD_ID.isdigit():
            guild = discord.Object(id=int(GUILD_ID))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            print(f"✅ Слэш-команды синхронизированы на guild {GUILD_ID}")
        else:
            await self.tree.sync()
            print("✅ Слэш-команды синхронизированы")


bot = MusicBot()


@bot.event
async def on_ready():
    print(f"Бот запущен: {bot.user}")


async def _play_next(guild: discord.Guild):
    music = get_music(guild.id)
    voice = guild.voice_client

    while voice is not None and music.queue:
        song = music.queue.pop(0)

        # «Ленивая» загрузка: прямую ссылку берём перед самым проигрыванием
        if not song.stream_url:
            entries = await bot.loop.run_in_executor(None, _extract, song.webpage_url)
            if not entries or not entries[0].get("url"):
                if music.text_channel:
                    await music.text_channel.send(f"⚠️ Не загрузился, пропускаю: **{song.title}**")
                continue
            song.stream_url = entries[0]["url"]
            song.duration = song.duration or int(entries[0].get("duration") or 0)
            song.thumbnail = song.thumbnail or entries[0].get("thumbnail") or ""

        music.source = discord.PCMVolumeTransformer(
            discord.FFmpegPCMAudio(song.stream_url, **FFMPEG_OPTS),
            volume=music.volume,
        )
        music.now = song
        voice.play(music.source, after=lambda e: (
            print(f"[player] {e}") if e else None,
            bot.loop.create_task(_play_next(guild)),
        ))
        if music.text_channel:
            await music.text_channel.send(embed=now_playing_embed(song))
        return

    music.now = None


async def _ensure_voice(ctx: commands.Context) -> Optional[discord.VoiceClient]:
    if ctx.voice_client:
        return ctx.voice_client
    if ctx.author.voice:
        return await ctx.author.voice.channel.connect()
    await ctx.send("❌ Зайдите в голосовой канал!")
    return None


# ==================== КОМАНДЫ ====================

@bot.hybrid_command(name="join", description="Бот заходит в ваш голосовой канал")
async def join(ctx: commands.Context):
    if await _ensure_voice(ctx):
        await ctx.send("✅ Подключился!")


@bot.hybrid_command(name="play", description="Играть музыку: название, ссылка YouTube/Spotify или плейлист")
@app_commands.describe(query="Название трека, ссылка на YouTube или Spotify")
async def play(ctx: commands.Context, *, query: str):
    if ctx.guild is None:
        return await ctx.send("❌ Только для серверов")

    music = get_music(ctx.guild.id)
    music.text_channel = ctx.channel

    voice = await _ensure_voice(ctx)
    if not voice:
        return

    # Spotify → находим этот трек на YouTube
    if "open.spotify.com" in query:
        title = await bot.loop.run_in_executor(None, _spotify_title, query)
        if not title:
            return await ctx.send("❌ Не удалось распознать ссылку Spotify")
        query = f"{title} audio"

    await ctx.defer()
    async with ctx.typing():
        entries = await bot.loop.run_in_executor(None, _extract, query)
        if not entries:
            return await ctx.send("❌ Ничего не найдено")

        songs = [_song_from(e, ctx.author.display_name) for e in entries]
        started = music.now is None and not voice.is_playing()
        music.queue.extend(songs)

        if started:
            await _play_next(ctx.guild)          # отправит embed «Сейчас играет»
        elif len(songs) > 1:
            await ctx.send(f"➕ Плейлист добавлен: **{len(songs)}** треков")
        else:
            await ctx.send(f"➕ **{songs[0].title}** — в очереди "
                           f"(позиция {len(music.queue)})")


@bot.hybrid_command(name="pause", description="Поставить на паузу")
async def pause(ctx: commands.Context):
    if ctx.voice_client and ctx.voice_client.is_playing():
        ctx.voice_client.pause()
        await ctx.send("⏸️ Пауза")
    else:
        await ctx.send("❌ Сейчас ничего не играет")


@bot.hybrid_command(name="resume", description="Продолжить воспроизведение")
async def resume(ctx: commands.Context):
    if ctx.voice_client and ctx.voice_client.is_paused():
        ctx.voice_client.resume()
        await ctx.send("▶️ Продолжаю")
    else:
        await ctx.send("❌ На паузе ничего нет")


@bot.hybrid_command(name="skip", description="Пропустить текущий трек")
async def skip(ctx: commands.Context):
    if ctx.voice_client and (ctx.voice_client.is_playing() or ctx.voice_client.is_paused()):
        ctx.voice_client.stop()  # after() сам запустит следующий трек
        await ctx.send("⏭️ Пропускаю")
    else:
        await ctx.send("❌ Нечего пропускать")


@bot.hybrid_command(name="stop", description="Очистить очередь и выйти из канала")
async def stop(ctx: commands.Context):
    if ctx.guild:
        get_music(ctx.guild.id).queue.clear()
        get_music(ctx.guild.id).now = None
    if ctx.voice_client:
        await ctx.voice_client.disconnect()
    await ctx.send("👋 Очередь очищена, я пошёл")


@bot.hybrid_command(name="leave", description="Бот выходит из канала")
async def leave(ctx: commands.Context):
    if ctx.voice_client:
        await ctx.voice_client.disconnect()
        await ctx.send("👋 Пока!")
    else:
        await ctx.send("❌ Я не в голосовом канале")


@bot.hybrid_command(name="nowplaying", aliases=["np"], description="Что сейчас играет")
async def nowplaying(ctx: commands.Context):
    if ctx.guild is None:
        return await ctx.send("❌ Только для серверов")
    song = get_music(ctx.guild.id).now
    if not song:
        return await ctx.send("📭 Сейчас ничего не играет")
    await ctx.send(embed=now_playing_embed(song))


@bot.hybrid_command(name="queue", aliases=["q"], description="Показать очередь")
async def queue_cmd(ctx: commands.Context):
    if ctx.guild is None:
        return await ctx.send("❌ Только для серверов")
    music = get_music(ctx.guild.id)
    if not music.now and not music.queue:
        return await ctx.send("📭 Очередь пуста")

    lines = []
    if music.now:
        lines.append(f"**▶ Сейчас:** {music.now.title}")
    for i, s in enumerate(music.queue[:10], 1):
        dur = f" ({fmt_duration(s.duration)})" if s.duration else ""
        lines.append(f"`{i}.` {s.title}{dur}")
    if len(music.queue) > 10:
        lines.append(f"... и ещё **{len(music.queue) - 10}**")

    total = sum(s.duration for s in music.queue)
    em = discord.Embed(title="📃 Очередь", description="\n".join(lines),
                       color=discord.Color.blurple())
    if total:
        em.set_footer(text=f"Всего в очереди: {fmt_duration(total)}")
    await ctx.send(embed=em)


@bot.hybrid_command(name="volume", description="Громкость 0-100")
@app_commands.describe(level="Громкость от 0 до 100")
async def volume(ctx: commands.Context, level: int):
    if ctx.guild is None:
        return await ctx.send("❌ Только для серверов")
    music = get_music(ctx.guild.id)
    music.volume = max(0.0, min(1.0, level / 100))
    if music.source:
        music.source.volume = music.volume
    await ctx.send(f"🔊 Громкость: **{level}%**")


@bot.hybrid_command(name="shuffle", description="Перемешать очередь")
async def shuffle(ctx: commands.Context):
    if ctx.guild is None:
        return await ctx.send("❌ Только для серверов")
    music = get_music(ctx.guild.id)
    if not music.queue:
        return await ctx.send("📭 Очередь пуста")
    random.shuffle(music.queue)
    await ctx.send("🔀 Очередь перемешана")


@bot.hybrid_command(name="clear", description="Очистить очередь (без выхода)")
async def clear(ctx: commands.Context):
    if ctx.guild is None:
        return await ctx.send("❌ Только для серверов")
    get_music(ctx.guild.id).queue.clear()
    await ctx.send("🧹 Очередь очищена")


if __name__ == "__main__":
    if TOKEN == "ВАШ_ТОКЕН_БОТА":
        raise SystemExit("❌ Вставьте токен в TOKEN")
    bot.run(TOKEN)
