"""Resolve a public Spotify track to a conservative, attributed YouTube match.

Spotify is used only for public catalogue metadata. No Spotify audio,
preview audio, credentials or decryption keys are requested.
"""
from __future__ import annotations
from dataclasses import dataclass
from html.parser import HTMLParser
import json
import math
import re
import unicodedata
from urllib.parse import urlsplit


class SpotifyError(ValueError):
    def __init__(self, message):
        self.user_message = message
        super().__init__(message)


@dataclass(frozen=True)
class Track:
    id: str
    title: str
    artists: tuple[str, ...]
    duration: float
    explicit: bool | None = None

    @property
    def name(self):
        return " – ".join((", ".join(self.artists), self.title))

    @property
    def url(self):
        return "https://open.spotify.com/track/" + self.id


def track_id(url):
    try:
        p = urlsplit(url)
        if p.scheme != "https" or p.hostname != "open.spotify.com" or p.username or p.password or p.port not in (None, 443):
            raise ValueError()
        match = re.fullmatch(r"/(?:(?:intl-[a-zA-Z-]+|embed)/)?track/([A-Za-z0-9]{22})/?", p.path)
        if not match:
            raise ValueError()
        return match[1]
    except ValueError:
        raise SpotifyError("Enganxa l’enllaç complet d’una cançó de Spotify. De moment, els àlbums i les llistes no estan disponibles.") from None


class EmbedParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.active = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "__NEXT_DATA__":
            self.active = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.active = False

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)


def parse_embed(page, expected_id):
    try:
        parser = EmbedParser()
        parser.feed(page)
        data = json.loads("".join(parser.parts))
        entity = data["props"]["pageProps"]["state"]["data"]["entity"]
        if entity.get("type") != "track" or entity.get("uri") != "spotify:track:" + expected_id:
            raise ValueError()
        title = entity.get("name") or entity.get("title")
        artists = tuple(a["name"].strip() for a in entity["artists"] if isinstance(a, dict) and isinstance(a.get("name"), str))
        duration = entity["duration"]
        if not isinstance(title, str) or not title.strip() or len(title) > 400:
            raise ValueError()
        if not artists or len(artists) > 30 or any(not a or len(a) > 200 for a in artists):
            raise ValueError()
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or not 1000 <= duration <= 21600000:
            raise ValueError()
        explicit = entity.get("isExplicit")
        return Track(expected_id, title.strip(), artists, duration / 1000,
                     explicit if isinstance(explicit, bool) else None)
    except (KeyError, TypeError, ValueError):
        raise SpotifyError("No s’ha pogut llegir aquesta cançó de Spotify. Comprova l’enllaç o torna-ho a provar més tard.") from None


def fetch_track(url, ydl):
    from yt_dlp.networking import Request
    ident = track_id(url)
    try:
        with ydl.urlopen(Request("https://open.spotify.com/embed/track/" + ident,
                                 headers={"Accept": "text/html"})) as response:
            final = urlsplit(response.url)
            if final.scheme != "https" or final.hostname != "open.spotify.com":
                raise ValueError("Unexpected Spotify redirect")
            chunks, size = [], 0
            while True:
                # WinHTTP streams may return a partial read before EOF.
                chunk = response.read(min(65536, 3_000_001 - size))
                if not chunk:
                    break
                size += len(chunk)
                if size > 3_000_000:
                    raise ValueError("Spotify page too large")
                chunks.append(chunk)
            page = b"".join(chunks)
        return parse_embed(page.decode("utf-8"), ident)
    except SpotifyError:
        raise
    except Exception as error:
        raise SpotifyError("No s’ha pogut connectar amb Spotify. Torna-ho a provar més tard.") from error


def norm(text):
    text = unicodedata.normalize("NFKD", str(text)).casefold().replace("’", "'")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"(?<=\w)'(?=\w)", "", text)
    return " ".join(re.sub(r"[^\w]+", " ", text, flags=re.UNICODE).split())


def display_title(text):
    # Presentation labels are removable; musical version labels are retained.
    return re.sub(r"\b(?:official (?:audio|video|music video)|audio only|lyrics video|lyric video|hd|hq|4k)\b", " ", norm(text)).strip()


def versions(text):
    text = norm(text)
    patterns = {
        "live": r"\b(?:live|en directe|en vivo)\b",
        "acoustic": r"\b(?:acoustic|acustic[ao]?)\b",
        "remix": r"\b(?:remix|rework)\b",
        "instrumental": r"\b(?:instrumental|karaoke)\b",
        "cover": r"\bcover\b",
        "speed": r"\b(?:sped|slowed|nightcore|speed up|speedup)\b",
        "radio": r"\bradio (?:edit|version)\b",
        "edit": r"\b(?:edit|extended)\b",
        "remaster": r"\bremaster(?:ed)?\b",
        "clean": r"\b(?:clean|censored)\b",
    }
    return {key for key, pattern in patterns.items() if re.search(pattern, text)}


def youtube_url(info):
    ident = str(info.get("id") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", ident):
        return None
    # A search result can only select a YouTube video, never an arbitrary URL.
    return "https://www.youtube.com/watch?v=" + ident


def match_score(track, info):
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming") or not youtube_url(info):
        return None
    length = info.get("duration")
    if isinstance(length, bool) or not isinstance(length, (int, float)) or not math.isfinite(length):
        return None
    difference = abs(length - track.duration)
    if difference > max(2.5, min(5.0, track.duration * .015)):
        return None
    title = str(info.get("title") or "")
    music_title = str(info.get("track") or "")
    expected = norm(track.title)
    options = {display_title(title), display_title(music_title), norm(music_title)}
    for artist in track.artists:
        prefix = norm(artist) + " "
        for candidate in list(options):
            if candidate.startswith(prefix):
                options.add(candidate[len(prefix):])
    options = {" ".join(option.split()) for option in options}
    if expected not in options:
        return None
    # Using the full video title too prevents a plain metadata track name from
    # masking "(Live)", "(Remix)", etc. in the actual upload's title.
    if versions(track.title) != versions(title + " " + music_title):
        return None
    if track.explicit is True and re.search(r"\b(?:clean|censored|radio edit)\b", norm(title)):
        return None
    if track.explicit is False and re.search(r"\bexplicit\b", norm(title)):
        return None
    channel = str(info.get("channel") or info.get("uploader") or "")
    topic = bool(re.search(r"\s[-–—]\s*Topic$", channel, re.I))
    base_channel = re.sub(r"\s[-–—]\s*Topic$", "", channel, flags=re.I)
    credited = info.get("artists") or ([info["artist"]] if info.get("artist") else [])
    if isinstance(credited, str):
        credited = [credited]
    credited = {norm(a) for a in credited if isinstance(a, str)}
    primary = norm(track.artists[0])
    artist_match = primary in credited or primary == norm(base_channel)
    if not artist_match:
        return None
    description = str(info.get("description") or "")
    generated = "auto-generated by youtube" in description.casefold() and "provided to youtube by" in description.casefold()
    official_audio = (info.get("channel_is_verified") is True
                      and norm(base_channel) == primary
                      and bool(re.search(r"\bofficial audio\b", norm(title))))
    # Topic and Art Tracks rank above an explicitly labelled official audio
    # upload from the verified artist. Music videos are not a fallback.
    if not topic and not generated and not official_audio:
        return None
    if len(track.artists) > 1 and not all(norm(a) in credited or norm(a) in norm(title) for a in track.artists[1:]):
        return None
    return (100 if topic else 90 if generated else 80) + (5 if generated else 0) - difference


def choose(track, candidates):
    ranked = [(score, info) for info in candidates if (score := match_score(track, info)) is not None]
    if not ranked:
        raise SpotifyError("No s’ha trobat una coincidència prou clara a YouTube. Pots enganxar directament l’enllaç de YouTube que vulguis convertir.")
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    # Duplicated uploads of the same recording are acceptable only after all
    # hard artist/title/version/duration checks have passed.
    return ranked[0][1]


def resolve(url, ydl, notify):
    notify("Llegint la cançó de Spotify…")
    track = fetch_track(url, ydl)
    notify("Buscant a YouTube · " + track.name)
    candidates = []
    seen = set()
    # Search text includes both song and artist; a user-controlled title is
    # never used as a URL or command line.
    queries = [f"{track.title} {track.artists[0]} topic",
               f'"{track.title}" "{track.artists[0]}" "Provided to YouTube"']
    failed_searches = 0
    for query in queries:
        try:
            results = ydl.extract_info("ytsearch8:" + query, download=False) or {}
        except Exception:
            failed_searches += 1
            continue
        for entry in results.get("entries") or []:
            if not entry or not (target := youtube_url(entry)) or target in seen:
                continue
            seen.add(target)
            try:
                info = ydl.extract_info(target, download=False)
            except Exception:
                continue
            if info:
                candidates.append(info)
                score = match_score(track, info)
                if score is not None and score >= 100:
                    notify("Coincidència de YouTube trobada · " + track.name)
                    return track, info
        if any(match_score(track, info) is not None for info in candidates):
            break
    if failed_searches == len(queries):
        raise SpotifyError("Ara mateix no s’ha pogut cercar a YouTube. Torna-ho a provar més tard.")
    chosen = choose(track, candidates)
    notify("Coincidència de YouTube trobada · " + track.name)
    return track, chosen
