import asyncio
import time
import logging
from dataclasses import dataclass
from typing import Optional, List

import requests
import feedparser
import vlc

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from winsdk.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as MediaManager
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# Prøv disse feeds (DR ændrer indimellem endpoints; derfor fallback)
RADIOAVISEN_FEEDS: List[str] = [
    "https://api.dr.dk/podcasts/v1/feeds/radioavisen.xml?format=podcast&limit=50",
    "https://drpodcast.nu/radioavisen/feed.xml",
]

@dataclass
class Episode:
    title: str
    audio_url: str
    published: str


async def _get_spotify_session():
    manager = await MediaManager.request_async()
    sessions = manager.get_sessions()
    for s in sessions:
        try:
            appid = (s.source_app_user_model_id or "").lower()
            if "spotify" in appid:
                return s
        except Exception:
            continue
    return None


async def spotify_pause() -> bool:
    s = await _get_spotify_session()
    if not s:
        logging.warning("Kunne ikke finde en Spotify media session. Er Spotify i gang med at afspille?")
        return False
    ok = await s.try_pause_async()
    logging.info(f"Spotify pause: {ok}")
    return bool(ok)


async def spotify_play() -> bool:
    s = await _get_spotify_session()
    if not s:
        logging.warning("Kunne ikke finde en Spotify media session til play.")
        return False
    ok = await s.try_play_async()
    logging.info(f"Spotify play: {ok}")
    return bool(ok)


def fetch_latest_episode() -> Episode:
    last_err = None
    for feed_url in RADIOAVISEN_FEEDS:
        try:
            logging.info(f"Henter feed: {feed_url}")
            r = requests.get(feed_url, timeout=15, headers={"User-Agent": "radioavisen-python/1.0"})
            r.raise_for_status()
            parsed = feedparser.parse(r.content)

            if not parsed.entries:
                raise RuntimeError("Feed har ingen entries")

            e = parsed.entries[0]
            title = e.get("title", "Radioavisen")
            published = e.get("published", "")

            audio_url = None
            # enclosure
            if getattr(e, "enclosures", None):
                audio_url = e.enclosures[0].get("href")

            if not audio_url and "links" in e:
                for link in e.links:
                    if link.get("rel") == "enclosure" and str(link.get("type", "")).startswith("audio"):
                        audio_url = link.get("href")
                        break

            if not audio_url:
                raise RuntimeError("Kunne ikke finde audio-URL (enclosure) i entry")

            return Episode(title=title, audio_url=audio_url, published=published)

        except Exception as ex:
            last_err = ex
            logging.warning(f"Feed fejlede: {ex}")

    raise RuntimeError(f"Kunne ikke hente Radioavisen fra nogen feeds. Sidste fejl: {last_err}")


def play_with_vlc(url: str) -> None:
    logging.info(f"Afspiller i VLC: {url}")
    instance = vlc.Instance()
    player = instance.media_player_new()
    media = instance.media_new(url)
    player.set_media(media)

    player.play()
    time.sleep(0.5)  # giv VLC tid til at starte

    while True:
        state = player.get_state()
        if state in (vlc.State.Ended, vlc.State.Stopped, vlc.State.Error):
            break
        time.sleep(0.5)

    player.stop()


def job_interrupt_with_radioavisen():
    try:
        # Pause Spotify (hvis muligt)
        asyncio.run(spotify_pause())

        ep = fetch_latest_episode()
        logging.info(f"Nyeste: {ep.title} ({ep.published})")

        play_with_vlc(ep.audio_url)

    except Exception as ex:
        logging.exception(f"Job fejlede: {ex}")

    finally:
        # Start Spotify igen (hvis muligt)
        try:
            asyncio.run(spotify_play())
        except Exception:
            pass


def main():
    # Kør en test med det samme (valgfrit):
    job_interrupt_with_radioavisen()

    scheduler = BlockingScheduler()
    scheduler.add_job(
        job_interrupt_with_radioavisen,
        trigger=CronTrigger(minute=0),  # hver hele time
        id="radioavisen_hourly",
        replace_existing=True,
        max_instances=1,
        misfire_grace_time=60,
    )

    logging.info("Kører: Afbryder Spotify og spiller nyeste Radioavisen hver hele time.")
    logging.info("Tip: Start Spotify og afspil noget, så sessionen findes.")
    scheduler.start()


if __name__ == "__main__":
    main()
