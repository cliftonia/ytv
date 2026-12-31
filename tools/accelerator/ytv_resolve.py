#!/usr/bin/env python3
"""Resolve YouTube ids to playable urls, ahead of anyone asking for them.

This is an ACCELERATOR, never a dependency. The televisions resolve perfectly well on their own
with NewPipeExtractor; they simply take a couple of seconds doing it, and a channel change should
not take a couple of seconds. So this does the same work in advance, and a set that cannot reach
it carries on exactly as before, a little slower. Nothing here is allowed to become load-bearing -
the last machine that was died, and took the whole dial with it.

The win is not the endpoint, it is the PRE-WARMING. The dial is deterministic: what is on air on
every channel at any instant is a pure function of the wall clock and channels.json, both of which
this can read. So it resolves what is on air across the whole dial before a viewer touches the
remote, and a channel change becomes a lookup - including a jump from the picker, which no amount
of on-device prefetching can help because the app cannot know where you are about to go.

  GET /health          instant, so the app can decide in milliseconds whether to bother
  GET /resolve?v=<id>  the tiers for one clip, warm if it was pre-resolved

Not public. It listens on every interface and the host firewall decides who reaches it: the
house LAN at home, the tailnet from the car. There is no auth because there is nothing to
authenticate against. The units that run it are in systemd/ beside this file.
"""
import io
import tempfile
import bisect
import datetime
import glob
import json
import os
import re
import shlex
import subprocess
import threading
import time
import urllib.request
import zoneinfo

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse

LINEUP_URL = "https://raw.githubusercontent.com/cliftonia/ytv/main/channels.json"

# An id is eleven characters of a known alphabet. Anything else is not a request worth making a
# subprocess for, and this is the only untrusted input the service takes.
ID_PATTERN = r"^[A-Za-z0-9_-]{11}$"

# googlevideo signs urls for about six hours. A tier is retired early so a set is never handed
# something that dies while it is being played.
SAFETY_MARGIN_SECONDS = 300

# One background lookup per this many seconds. Measured 2026-11-01: 107 clips
# in 90 seconds put the home address back on Google's /sorry page, and YouTube Music stops playing
# while it stands. Music matters more than a warm dial, so the dial gets what this rate allows.
# 31 Dec 2026: 30s around the clock (warm + survey) got the home address bot-flagged three times
# in December, 3-4 clean days then 2-7 blocked, and the televisions share that address.
MIN_GAP_SECONDS = 120

# Heights, matching TierLadder on the device. Keep the two in step: a rung named there and not
# published here is simply skipped, which is a silent loss of quality.
TIERS = (("uhd", 1081, 2160), ("hd", 721, 1080), ("sd", 0, 720))

# What YouTube says once it has stopped trusting this address. Retrying only prolongs it, and the
# block lands on everything else in the house too: 214,276 failures from here put the home address
# on Google's /sorry page in October and took Music Assistant's YouTube Music down with it.
BLOCKED = ("not a bot", "HTTP Error 429")

# A removed, private or age-gated clip stays that way, and asking again every sweep is how the
# flood above began. Six hours, because a lineup can carry a clip that comes back.
RETRY_FAILED_SECONDS = 6 * 3600
GONE = ("Private video", "Video unavailable", "has been removed", "confirm your age", "not available")
RETRY_OTHER_SECONDS = 600

app = FastAPI(title="ytv-resolve")

_cache = {}          # video id -> {"tiers": {...}, "resolved_at": epoch}
_cache_lock = threading.Lock()
_dial = {"channels": [], "fetched_at": 0}
_stats = {"hits": 0, "misses": 0, "resolved": 0, "failed": 0}
_blocked = False     # set by any blocked reply, cleared only by the hourly canary
_failed = {}         # video id -> epoch before which it is not worth asking again
_announced = None    # what the owner was last told /health says; None until the first look
_announce_lock = threading.Lock()

# Whether extraction actually works right now, re-checked periodically.
#
# This exists because the copy of yt-dlp on this machine sat broken for six months and nothing
# said so: YouTube had changed, extraction returned four storyboards and no streams, and the only
# reason it surfaced was somebody happening to build a service on top of it. A tool that silently
# stops working is worse than one that is absent, because absence is obvious.
_extractor = {"ok": None, "checked_at": 0, "detail": "not checked yet", "version": "?"}

# Big Buck Bunny, from Blender: Creative Commons, no age gate, no region block, every rendition
# from 144p to 4K. If extraction works at all it works on this, so a failure here is the tool
# rather than the clip.
CANARY_ID = "aqz-KE-bpKQ"

# What language each clip declares, as YouTube reports it.
#
# This is the only authoritative answer to "is this in English". Four separate title-based
# detectors were tried first - script ranges, foreign stopwords, two-tier markers, absence of
# English - and each failed differently, because a title is a name rather than a sentence:
# "Sarah McLachlan: Tiny Desk Concert" contains no English function word, and "Kung Fu Chaos"
# contains a Filipino one. The declared language cannot be fooled by a loanword or a surname.
#
# It is not complete. Measured over a real search, 8 clips in 14 declared a language and 6
# declared nothing, so this REPLACES nothing - it catches what titles cannot, and the title rules
# still handle everything that stays silent.
_languages = {}
_languages_lock = threading.Lock()
_languages_dirty = False   # learned something since the last save
_languages_loaded = True   # False when the saved file exists but could not be read

# On disk, because this service restarts whenever it is updated - weekly, by its own timer. Held
# only in memory, every restart threw away what had been learned, and the nightly publish then
# withdrew the foreign verdicts that rested on it.
LANGUAGES_FILE = os.path.expanduser("~/.ytv-languages.json")

# What counts as English. YouTube writes regional tags, so the prefix is what matters.
ENGLISH_PREFIX = "en"


def _load_languages():
    """Restore what was learned. No file yet is a first start; an unreadable one is not.

    After a failed read nothing is saved and /languages refuses to answer: saving would replace
    the whole history with the handful learned since, and the nightly publish would then take
    that near-empty answer as the truth and withdraw every foreign verdict.
    """
    global _languages_loaded
    try:
        with io.open(LANGUAGES_FILE, encoding="utf-8") as handle:
            loaded = json.load(handle)
    except FileNotFoundError:
        return
    except Exception as exc:
        _languages_loaded = False
        print("[ALERT] could not read %s: %s" % (LANGUAGES_FILE, exc), flush=True)
        return
    with _languages_lock:
        _languages.update(loaded)
    print("[lang] restored %d from disk" % len(loaded), flush=True)


def _save_languages():
    """Write the whole map out, atomically.

    A temporary file and a rename, because this is written from the warming thread while
    requests keep arriving: a reader arriving mid-write would otherwise find a truncated file and
    lose everything, which is the failure this persistence exists to prevent.
    """
    global _languages_dirty
    if not _languages_loaded:
        return
    with _languages_lock:
        snapshot = dict(_languages)
        _languages_dirty = False
    try:
        partial = LANGUAGES_FILE + ".part"
        with io.open(partial, "w", encoding="utf-8") as handle:
            json.dump(snapshot, handle)
        os.replace(partial, LANGUAGES_FILE)
    except Exception as exc:
        with _languages_lock:
            _languages_dirty = True  # still unsaved: the warming loop tries again
        print("[warn] could not save languages: %s" % exc, flush=True)


def _remember_language(video_id, language):
    """Record what a clip declares - including that it declares nothing, as an empty string.

    About four clips in ten declare no language. A known language is never overwritten by a
    later silence.
    """
    global _languages_dirty
    with _languages_lock:
        if (language or video_id not in _languages) and _languages.get(video_id) != (language or ""):
            _languages[video_id] = language or ""
            _languages_dirty = True


def _resolve(video_id, canary=False):
    """Ask yt-dlp for every progressive rendition, and sort them into tiers."""
    global _blocked
    if not canary:
        if _blocked:
            return None, "blocked by YouTube, waiting for the canary"
        # A television asking directly is held to this as well as the warming loop: one retrying
        # a channel whose scheduled clip is private would otherwise launch yt-dlp on every try.
        if _failed.get(video_id, 0) > time.time():
            return None, "failed recently; not asking YouTube again yet"
    # --write-pages keeps YouTube's raw player reply beside the json, in a scratch directory that
    # is gone again before this returns. It is the only place YouTube's loudness figure appears -
    # yt-dlp reads the reply but does not carry the figure into its json - and the televisions
    # need it to play every clip at the same level. Costs a file write, no extra request.
    with tempfile.TemporaryDirectory(prefix="ytv-pages-") as pages:
        try:
            out = subprocess.run(
                ["yt-dlp", "https://www.youtube.com/watch?v=%s" % video_id,
                 "--dump-single-json", "--no-warnings", "--no-playlist", "--write-pages"],
                capture_output=True, text=True, timeout=90, cwd=pages)
        except Exception as exc:
            return None, "yt-dlp failed: %s" % exc
        loudness = _loudness(pages)
    if out.returncode != 0:
        if any(sign in (out.stderr or "") for sign in BLOCKED):
            _blocked = True
            _announce()
        else:
            # The long wait only for a clip YouTube says is gone. Anything else - a 503, a
            # timeout - may be over in a minute, and six hours of refusing a good clip is not.
            gone = any(sign in (out.stderr or "") for sign in GONE)
            _failed[video_id] = time.time() + (RETRY_FAILED_SECONDS if gone else RETRY_OTHER_SECONDS)
        return None, (out.stderr or "").strip()[:200]
    try:
        info = json.loads(out.stdout)
    except ValueError as exc:
        return None, "unreadable json: %s" % exc

    _remember_language(video_id, info.get("language"))

    formats = info.get("formats") or []
    video = [f for f in formats
             if f.get("vcodec") not in (None, "none") and f.get("acodec") == "none"
             and f.get("protocol") in ("https", "http")]
    audio = [f for f in formats
             if f.get("acodec") not in (None, "none") and f.get("vcodec") == "none"
             and f.get("protocol") in ("https", "http")]
    if not audio:
        return None, "no progressive audio"

    # ENGLISH first, then bitrate. YouTube ships several audio tracks on one video now - an
    # English original with German, Spanish and Hindi dubs beside it - and sorting on bitrate
    # alone took whichever dub happened to be fattest. A creator who is always in English would
    # arrive in German with nothing about the dial having changed, which is what was reported from
    # the sofa and what no amount of filtering the lineup could ever have fixed.
    #
    # An untagged track counts as English: a video with one audio track does not label it, and
    # that is most videos. Only an explicit claim of another language demotes a track.
    #
    # `descriptive` is refused outright - it is the audio-description track for blind viewers, a
    # narrator talking over the action, and unmistakably wrong on a television nobody asked on.
    def english(fmt):
        tag = (fmt.get("language") or "").lower()
        return not tag or tag == "en" or tag.startswith("en-") or tag.startswith("en_")

    def descriptive(fmt):
        note = ((fmt.get("format_note") or "") + " " + (fmt.get("language") or "")).lower()
        return "descript" in note

    audio = [f for f in audio if not descriptive(f)]
    if not audio:
        return None, "only a descriptive audio track"
    audio.sort(key=lambda f: (1 if english(f) else 0,
                              (f.get("abr") or 0),
                              1 if f.get("ext") == "m4a" else 0))
    best_audio = audio[-1]

    caption = _english_caption(info)

    tiers = {}
    for name, low, high in TIERS:
        band = [f for f in video if low <= (f.get("height") or 0) <= high]
        if not band:
            continue
        # Highest in the band, then h264 ahead of an equal-height vp9 - every device has decoded
        # h264 in hardware for fifteen years, and preferring it costs nothing.
        band.sort(key=lambda f: ((f.get("height") or 0),
                                 1 if str(f.get("vcodec", "")).startswith("avc") else 0))
        chosen = band[-1]
        tiers[name] = {
            "video": chosen["url"],
            "audio": best_audio["url"],
            "expires": _expiry(chosen["url"], best_audio["url"]),
        }
    if not tiers:
        return None, "no progressive video"
    if caption:
        tiers["caption"] = caption
    if loudness is not None:
        tiers["loudness_db"] = loudness
    return tiers, None


def _loudness(pages):
    """YouTube's loudness for the clip, in dB above its -14 LKFS reference, or None.

    Read from the player reply yt-dlp saved. `playerConfig.audioConfig.loudnessDb` when present;
    otherwise derived from `perceptualLoudnessDb` against the target, which agree exactly where
    both appear. The television turns it into a gain of min(1, 10^(-dB/20)) - quieter clips are
    never boosted - so a wrong or missing figure costs at most the clip playing unlevelled.
    """
    for path in glob.glob(os.path.join(pages, "*player*.dump")):
        try:
            text = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        found = re.search(r'"audioConfig"\s*:\s*\{[^{}]*?"loudnessDb"\s*:\s*(-?\d+(?:\.\d+)?)', text)
        if found:
            return round(float(found.group(1)), 2)
        perceptual = re.search(r'"perceptualLoudnessDb"\s*:\s*(-?\d+(?:\.\d+)?)', text)
        target = re.search(r'"loudnessTargetLkfs"\s*:\s*(-?\d+(?:\.\d+)?)', text)
        if perceptual:
            return round(float(perceptual.group(1)) - float(target.group(1) if target else -14), 2)
    return None


def _english_caption(info):
    """An English subtitle track, asked for as WebVTT.

    The televisions cannot do this for themselves once this server is reachable: the accelerator
    answers every resolve, so the on-device caption picking never runs. Captions were switched on
    in front of a television and nothing appeared for exactly that reason - the fast path had no
    field to carry them in.

    Manual before automatic, but automatic is not a last resort: measured over sixteen clips on
    the channels that need captions, fourteen had English and only four were hand-authored.

    yt-dlp hands these back as ttml, which mpv cannot read at all. The `fmt` parameter is
    REPLACED rather than appended, because a second one is ignored.
    """
    manual = (info.get("subtitles") or {})
    auto = (info.get("automatic_captions") or {})
    for source in (manual, auto):
        for tag, tracks in source.items():
            if not tag.lower().startswith("en"):
                continue
            for track in tracks or []:
                url = track.get("url")
                if not url:
                    continue
                return re.sub(r"([?&])fmt=[^&]*", r"\1fmt=vtt", url) if "fmt=" in url \
                    else url + ("&" if "?" in url else "?") + "fmt=vtt"
    return None


EXPIRE = re.compile(r"[?&]expire=(\d+)")


def _expiry(video_url, audio_url):
    """The earlier of the two stated expiries - the pair is useless the moment either dies."""
    stated = [int(m.group(1)) for m in
              (EXPIRE.search(video_url), EXPIRE.search(audio_url)) if m]
    return min(stated) if stated else int(time.time()) + 3600


def _fresh(entry, now):
    # `caption` sits alongside the tiers and is a plain string, so it is skipped here - it has no
    # expiry of its own and treating it as a tier would raise on the first lookup.
    tiers = [t for k, t in entry["tiers"].items() if isinstance(t, dict)]
    return bool(tiers) and min(t["expires"] for t in tiers) - SAFETY_MARGIN_SECONDS > now


def _remember(video_id, tiers):
    with _cache_lock:
        _cache[video_id] = {"tiers": tiers, "resolved_at": int(time.time())}


def _lookup(video_id, now):
    with _cache_lock:
        entry = _cache.get(video_id)
        if entry and not _fresh(entry, now):
            # Dropped rather than served: a url past its expiry is a channel that plays nothing,
            # which is worse than the two seconds of resolving it again.
            del _cache[video_id]
            entry = None
    return entry


def _notify(message):
    """Tell the owner, through whatever command the unit names in YTV_ALERT_COMMAND.

    Without one this is a no-op. The [ALERT] line below sat in the journal for most of December
    while the dial was dark, because the journal is somewhere nobody looks from the sofa.
    False when the command was there and failed, so the caller can try again later.
    """
    command = os.environ.get("YTV_ALERT_COMMAND")
    if not command:
        return True
    try:
        subprocess.run(shlex.split(command) + [message], timeout=30, check=True)
        return True
    except Exception as exc:
        print("[warn] could not send the alert: %s" % exc, flush=True)
        return False


def _usable():
    """Whether this is worth asking - what /health reports as `ok`."""
    return _extractor["ok"] is not False and not _blocked


def _changed(before, now_ok):
    """What to tell the owner when that answer moves, or None when it has not.

    A healthy first look after a restart is not news; a broken one is.
    """
    if now_ok == before or (before is None and now_ok):
        return None
    return ("YTV: YouTube is answering the resolver again." if now_ok
            else "YTV: the resolver cannot get clips from YouTube; the YouTube dial is likely dark.")


def _announce():
    """Tell the owner, once, each time what /health reports changes.

    Called wherever that can change - a refused request as well as the hourly check. Comparing
    only the hourly checks missed a refusal that began and lifted between two of them.
    """
    global _announced
    with _announce_lock:
        now_ok = _usable()
        message = _changed(_announced, now_ok)
        # Remembered as told only once it was: an alert that failed to send is sent at the next
        # look, rather than leaving a recovery message for an outage nobody heard about.
        if not message or _notify(message) is not False:
            _announced = now_ok


def _check_extractor():
    """Prove extraction still works, on a clip that cannot itself be the problem."""
    global _blocked
    tiers, error = _resolve(CANARY_ID, canary=True)
    if tiers:
        _blocked = False
    try:
        version = subprocess.run(["yt-dlp", "--version"], capture_output=True,
                                 text=True, timeout=30).stdout.strip()
    except Exception:
        version = "?"
    _extractor.update(
        ok=bool(tiers), checked_at=int(time.time()), version=version,
        detail="ok" if tiers else (error or "no tiers"))
    if not tiers:
        print("[ALERT] extraction is broken: %s (yt-dlp %s)" % (error, version), flush=True)
    else:
        print("[canary] extraction ok, yt-dlp %s" % version, flush=True)
    _announce()


def _refresh_dial():
    """Re-read the published lineup. It is rebuilt nightly, so this is checked hourly."""
    try:
        with urllib.request.urlopen(LINEUP_URL, timeout=30) as response:
            dial = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        print("[warn] could not fetch the lineup: %s" % exc, flush=True)
        return
    _dial["channels"] = [c for c in dial.get("channels", []) if c.get("kind") == "youtube"]
    _dial["fetched_at"] = int(time.time())
    print("[dial] %d youtube channels" % len(_dial["channels"]), flush=True)


# ---------------------------------------------------------------------------------------------
# The app's timetable, ported.
#
# What follows answers one question the way a television on its DEFAULT settings answers it:
# which clip is on this channel now, and which comes after. The defaults are SCHEDULE: HALF-HOUR
# and SKIP SPONSORS: ON, so this is the half-hour schedule walking WATCHED time, not the plain
# rotation (the app's ClockRotation) this server used to assume - which, measured, had 4 of the
# 90 on-air clips among the ids it wanted.
#
# The Kotlin is the source of truth and this is a line-for-line port of it, kept in the same
# order and under the same names so the two can be read side by side:
#
#   schedule/Skips.kt             _skip_ranges, _watch_duration
#   schedule/PartPacker.kt        _PartPacker
#   schedule/HalfHourSchedule.kt  _mix, _Cycle, _HalfHourSchedule
#   schedule/Timetable.kt         _schedule_for, _on_air_and_next
#
# Nothing here may be "tidied" on its own. Every rule - largest first to the minute, the seeded
# rotation, the ten-minute card - moves where every later programme starts, so a port that is
# nearly right warms the wrong clip on most channels, which is what this replaced. Only what
# decides WHICH clip is on is carried over: file offsets, cut flags and the guide's words are the
# television's business. In this one file because the unit starts `ytv_resolve:app` from a
# single copied file.
# ---------------------------------------------------------------------------------------------

# The zone the televisions are in. The half hours are the television's own half hours, and the
# parts of its day - breakfast, prime - are local, so the same instant is a different programme
# in a different zone. Named rather than read from this machine, because a server left on UTC
# would then warm ten hours away from the sets it serves. YTV_ZONE overrides it.
TELEVISION_ZONE = os.environ.get("YTV_ZONE", "Australia/Brisbane")

SLOT = 1800
SLOTS_PER_DAY = 48
SHORT = 300                  # five watched minutes: a programme at or above, a filler below
CARD_CAP = 600               # a remainder longer than this is not a card: the next one starts
MAX_DURATION = 12 * 3600     # longer is garbage, and is scheduled as twelve hours
DAY_SHIFT = 2                # the broadcast day starts at 23:00, slot 46 of the calendar day
ANCHOR_DAY = -36525          # broadcast day 1 January 1870, where every cycle counts from
MAX_OPENINGS = 4096          # part-days kept before a cycle is forced closed
UP_NEXT_PROBES = 200         # items walked looking for what comes next
LAID_OUT_DAYS = 4            # laid-out part-days kept per part

# (key, first slot, slots, ordinal). The ordinal is DayPart's position in the Kotlin enum and
# goes into the filler seed, so it must never be renumbered.
DAY_PARTS = (("late", 0, 14, 0), ("breakfast", 14, 12, 1),
             ("afternoon", 26, 12, 2), ("prime", 38, 10, 3))
ALL_DAY = ("all", 0, 48, 4)
PART_KEYS = tuple(part[0] for part in DAY_PARTS)

PROGRAMME, TOP_UP, CARD = "programme", "top-up", "card"

_MASK = (1 << 64) - 1


def _skip_ranges(stream):
    """The sponsor ranges of a clip, sanitised: clamped to it, sorted, merged, empties dropped."""
    skip = stream.get("skip") or []
    if not skip:
        return []
    length = float(max(stream["duration"], 0))
    clean = []
    for pair in skip:
        if len(pair) < 2:
            continue
        start = min(max(float(pair[0]), 0.0), length)
        end = min(max(float(pair[1]), 0.0), length)
        # `!=` itself is the NaN test: a malformed range is dropped, never thrown about.
        if start != start or end != end or end <= start:
            continue
        clean.append((start, end))
    clean.sort(key=lambda r: r[0])
    merged = []
    for start, end in clean:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _watch_duration(stream):
    """How long a clip is on screen with its sponsor ranges skipped, in whole seconds.

    Floored, as the app floors it. Added up one range at a time rather than with sum(), which
    compensates for rounding where Kotlin does not: one ulp either way is a second on the clock,
    and a second moves every programme after it.
    """
    ranges = _skip_ranges(stream)
    if not ranges:
        return stream["duration"]
    skipped = 0.0
    for start, end in ranges:
        skipped += end - start
    return int(max(0.0, stream["duration"] - skipped))


def _mix(value):
    """SplitMix64's finaliser, as HalfHourSchedule.mix: the fixed hash behind the filler order.

    Kotlin's Long wraps at 64 bits and Python's int does not, hence the masks. The result is
    the same 64 bits, read unsigned.
    """
    z = (value + 0x9E3779B97F4A7C15) & _MASK
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _MASK
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK
    return z ^ (z >> 31)


def _ceil_to_slot(pos):
    return ((pos + SLOT - 1) // SLOT) * SLOT


class _PartPacker:
    """Lays out one part-day of one part of the day: PartPacker.kt.

    An item is (kind, stream index, start, end, watch base), positions in seconds from the start
    of the part-day. An opening is (next programme, carried programme or -1, seconds of it aired).
    With `items` None nothing is built and only positions are counted, which is all the cycle
    detection needs.
    """

    def __init__(self, channel_number, part, durations, programmes, pool, ordered):
        self.durations = durations
        self.programmes = programmes
        self.ordered = ordered
        self.part_length = part[2] * SLOT
        self.seed_base = _mix(channel_number * 31 + part[3])
        # An ordered channel fills only with its shorts; any other, with anything in the pool.
        fillers = [i for i in pool if durations[i] < SHORT] if ordered else pool
        by_minute = {}
        for index in fillers:
            by_minute.setdefault(durations[index] // 60, []).append(index)
        # Longest minute first, and longest first within the minute. Both sorts are stable, as
        # Kotlin's are: clips of equal length stay in list order.
        self.groups = [sorted(by_minute[minute], key=lambda i: -durations[i])
                       for minute in sorted(by_minute, reverse=True)]
        # Each group's minute, negated so the descending list can be searched as an ascending one.
        self.minus_minutes = [-(durations[group[0]] // 60) for group in self.groups]
        self.shortest = min((durations[i] for i in fillers), default=0)
        self.due = None
        self.due_from = None
        self.non_due_long = 0

    def layout(self, start):
        """The part-day that opens with `start`, laid out, adjacent cards merged into one."""
        items = []
        self.pack(start, items)
        merged = []
        for item in items:
            if item[0] == CARD and merged and merged[-1][0] == CARD:
                merged[-1] = (CARD, -1, merged[-1][2], item[3], 0)
            else:
                merged.append(item)
        return merged

    def _mark_due(self, start):
        """The programmes that may air in the part-day being packed; a filler avoids them."""
        nxt, carry, carried = start
        due = [False] * len(self.durations)
        budget = self.part_length
        if carry >= 0:
            due[self.programmes[carry]] = True
            budget -= self.durations[self.programmes[carry]] - carried
        seen = 0
        while budget > 0 and seen < len(self.programmes):
            due[self.programmes[nxt]] = True
            budget -= self.durations[self.programmes[nxt]]
            nxt = (nxt + 1) % len(self.programmes)
            seen += 1
        self.due = due
        self.non_due_long = sum(1 for i in self.programmes if not due[i])

    def pack(self, start, items):
        """Pack the part-day opening with `start`; returns the opening of the part-day after."""
        programmes, durations, part_length = self.programmes, self.durations, self.part_length
        count = len(programmes)
        self.due = None
        self.due_from = None
        if count == 0:
            self._region(items, 0, -1, -1)
            return start
        if not self.ordered:
            self.due_from = start
        nxt, carry, carried = start
        pos = 0
        last = -1
        if carry >= 0:
            index = programmes[carry]
            remaining = durations[index] - carried
            if remaining > part_length:
                if items is not None:
                    items.append((PROGRAMME, index, 0, part_length, carried))
                return (nxt, carry, carried + part_length)
            if items is not None:
                items.append((PROGRAMME, index, 0, remaining, carried))
            pos = remaining
            last = index
            pos, nxt = self._gap(items, pos, index, nxt)
        while pos < part_length:
            index = programmes[nxt]
            length = durations[index]
            if pos + length <= part_length:
                if items is not None:
                    items.append((PROGRAMME, index, pos, pos + length, 0))
                pos += length
                last = index
                nxt = (nxt + 1) % count
                pos, nxt = self._gap(items, pos, index, nxt)
            elif length > part_length and pos == 0:
                # Longer than the whole part: cut at its end, carried into the part's next day.
                if items is not None:
                    items.append((PROGRAMME, index, 0, part_length, 0))
                return ((nxt + 1) % count, nxt, part_length)
            else:
                # Would cross the end of the part: deferred to the part's next day.
                break
        self._region(items, pos, last, programmes[nxt])
        return (nxt, -1, 0)

    def _gap(self, items, start, previous, nxt):
        """The gap after `previous`, which ended at `start`: chain (ordered), fill, card or not."""
        programmes, durations = self.programmes, self.durations
        boundary = min(_ceil_to_slot(start), self.part_length)
        if boundary == start:
            return start, nxt
        pos = start
        if self.ordered:
            # The next episodes, in order, while they fit: they have aired, so the order goes on.
            while True:
                index = programmes[nxt]
                if pos + durations[index] > boundary:
                    break
                if items is not None:
                    items.append((PROGRAMME, index, pos, pos + durations[index], 0))
                pos += durations[index]
                nxt = (nxt + 1) % len(programmes)
        # Counting positions only: a gap of ten minutes or less ends on the boundary however
        # it is filled.
        if items is None and boundary - pos <= CARD_CAP:
            return boundary, nxt
        exclude = -1 if self.ordered else programmes[nxt]
        pos = self._fill(items, pos, boundary, previous, exclude)
        remaining = boundary - pos
        if remaining == 0:
            return boundary, nxt
        if remaining <= CARD_CAP:
            if items is not None:
                items.append((CARD, -1, pos, boundary, 0))
            return boundary, nxt
        # Too long for a card: the next programme starts now, off the boundary.
        return pos, nxt

    def _region(self, items, start, previous, exclude):
        """The rest of the part with no programme to come: one stretch, then slot by slot."""
        if items is None:
            return
        pos = start
        if self.programmes:
            pos = self._fill(items, pos, self.part_length, previous, exclude)
        while pos < self.part_length:
            boundary = min(_ceil_to_slot(pos + 1), self.part_length)
            filled = self._fill(items, pos, boundary, previous, exclude)
            if filled < boundary:
                items.append((CARD, -1, filled, boundary, 0))
            pos = boundary

    def _fill(self, items, start, to, a, b):
        """Fill start..to with fillers, never clip `a` or `b`; returns where the filling stopped.

        Where it stops is always plain largest first's. Which clips do the filling prefers ones
        not due as programmes today, but only when that reaches exactly the same point.
        """
        plain = self._fill_pass(None, start, to, a, b, None, None)
        if items is None:
            return plain
        if self.due_from is not None:
            due_from, self.due_from = self.due_from, None
            self._mark_due(due_from)
        avoid = self.due
        if avoid is not None and self.non_due_long > 0:
            used = []
            preferred = self._fill_pass(
                None, self._fill_pass(None, start, to, a, b, avoid, used), to, a, b, None, used)
            if preferred == plain:
                used = []
                return self._fill_pass(
                    items, self._fill_pass(items, start, to, a, b, avoid, used), to, a, b, None, used)
        return self._fill_pass(items, start, to, a, b, None, None)

    def _fill_pass(self, items, start, to, a, b, avoid, used):
        """One greedy pass, largest first to the minute, each minute taken in a seeded rotation."""
        durations, groups, shortest = self.durations, self.groups, self.shortest
        pos = start
        if not groups or to - pos < shortest:
            return pos
        seed = _mix(self.seed_base ^ ((a << 32) & _MASK) ^ start)
        if seed >= 1 << 63:
            seed -= 1 << 64  # read as Kotlin's signed Long, so the remainder below is floorMod's
        # Straight to the first group that could fit: groups are longest first.
        first_group = bisect.bisect_left(self.minus_minutes, -((to - pos) // 60))
        for group in groups[first_group:]:
            if to - pos < shortest:
                break
            size = len(group)
            group_shortest = durations[group[-1]]
            if group_shortest > to - pos:
                continue
            first = seed % size
            for step in range(size):
                if to - pos < group_shortest:
                    break
                index = group[(first + step) % size]
                if index == a or index == b or (avoid is not None and avoid[index]):
                    continue
                length = durations[index]
                if pos + length <= to and (used is None or index not in used):
                    if used is not None:
                        used.append(index)
                    if items is not None:
                        items.append((TOP_UP, index, pos, pos + length, 0))
                    pos += length
        return pos


class _Cycle:
    """One part's part-days, from ANCHOR_DAY until an opening repeats: HalfHourSchedule.Cycle.

    Each part-day is a pure function of its opening, so from the first repeat on the sequence is
    periodic and a lookup a century and a half from the anchor is an index, not a replay.
    """

    def __init__(self, packer):
        self.packer = packer
        self.openings = []
        seen = {}
        start = (0, -1, 0)
        while start not in seen and len(self.openings) < MAX_OPENINGS:
            seen[start] = len(self.openings)
            self.openings.append(start)
            start = packer.pack(start, None)
        self.loop_start = seen.get(start, 0)
        self.laid_out = {}

    def items_on(self, day):
        """The items of broadcast day `day`, and their start positions for the search."""
        since_anchor = day - ANCHOR_DAY
        if 0 <= since_anchor < self.loop_start:
            opening = since_anchor
        else:
            period = len(self.openings) - self.loop_start
            opening = self.loop_start + (since_anchor - self.loop_start) % period
        found = self.laid_out.get(opening)
        if found is None:
            if len(self.laid_out) >= LAID_OUT_DAYS:
                self.laid_out.clear()
            items = self.packer.layout(self.openings[opening])
            found = self.laid_out[opening] = (items, [item[2] for item in items])
        return found


def _offset_seconds(zone, now):
    return int(datetime.datetime.fromtimestamp(now, zone).utcoffset().total_seconds())


def _segment(zone, now):
    """The stretch of real time around `now` that runs at one offset: (start, end, offset).

    HalfHourSchedule.segmentAt. Positions in a part-day are wall-clock seconds, and across a
    daylight-saving change the wall clock jumps or repeats; the app clamps every time it hands
    back to the stretch between the zone's transitions, so this must too. Only transitions
    within a day of `now` can matter - a part-day is at most a day long - so that is as far as
    this looks, and a stretch with none in reach is open-ended. Brisbane has had none since 1992.
    """
    reach = 25 * 3600
    offset = _offset_seconds(zone, now)
    start, end = float("-inf"), float("inf")
    if _offset_seconds(zone, now - reach) != offset:
        low, high = now - reach, now       # the offset differs at low and is this one at high
        while high - low > 1:
            middle = (low + high) // 2
            if _offset_seconds(zone, middle) == offset:
                high = middle
            else:
                low = middle
        start = high
    if _offset_seconds(zone, now + reach) != offset:
        low, high = now, now + reach       # this offset at low, another at high
        while high - low > 1:
            middle = (low + high) // 2
            if _offset_seconds(zone, middle) == offset:
                low = middle
            else:
                high = middle
        end = high
    return start, end, offset


class _HalfHourSchedule:
    """One clock channel's day on the half hour: HalfHourSchedule.kt.

    A pure function of (channel number, watched durations, part tags, ordered) and, per question,
    the instant and the zone. `durations` are WATCHED seconds in stream order.
    """

    def __init__(self, channel_number, durations, parts, ordered):
        self.channel_number = channel_number
        self.ordered = ordered
        self.watched = [min(max(d, 0), MAX_DURATION) for d in durations]
        self.parts = parts
        # No playable stream tagged with any part: the day is one part, 23:00 to 23:00.
        self.whole_day = not any(
            self.watched[i] > 0 and any(key in PART_KEYS for key in parts[i])
            for i in range(len(self.watched)))
        self.cycles = {}  # part key -> _Cycle, or None for an empty pool; built when first asked

    def _cycle(self, part):
        if part[0] not in self.cycles:
            playable = [i for i in range(len(self.watched)) if self.watched[i] > 0]
            tagged = [i for i in playable if part[0] in self.parts[i]]
            pool = tagged or playable
            programmes = [i for i in pool if self.watched[i] >= SHORT]
            packer = _PartPacker(self.channel_number, part, self.watched, programmes, pool, self.ordered)
            self.cycles[part[0]] = _Cycle(packer) if pool else None
        return self.cycles[part[0]]

    def _locate(self, now, zone):
        """The item on air at `now`, and what turns its part-day positions back into real time.

        Returns (item, position in the part-day, to_real) or None when nothing can be on.
        """
        segment_start, segment_end, offset = _segment(zone, now)
        local = now + offset
        shifted = local // SLOT + DAY_SHIFT
        day = shifted // SLOTS_PER_DAY
        slot = shifted % SLOTS_PER_DAY
        part = ALL_DAY if self.whole_day else [p for p in DAY_PARTS if slot >= p[1]][-1]
        cycle = self._cycle(part)
        if cycle is None:
            return None
        part_start = (day * SLOTS_PER_DAY - DAY_SHIFT + part[1]) * SLOT
        pos = local - part_start
        items, starts = cycle.items_on(day)
        # Items are contiguous from 0, so the one on air is the last starting at or before.
        item = items[max(bisect.bisect_right(starts, pos) - 1, 0)]
        base = part_start - offset
        return item, pos, lambda p: min(max(base + p, segment_start), segment_end)

    def up_next(self, now, zone):
        """The next programme to START after what is on at `now`, as (index, when), or None.

        HalfHourSchedule.upNext: what the banner's NEXT line names. A top-up is not a programme
        and a carried continuation is not a start, so this can be some way past the clip that
        simply follows.
        """
        here = self._locate(now, zone)
        if here is None:
            return None
        probe = here[2](here[0][3])
        for _ in range(UP_NEXT_PROBES):
            here = self._locate(probe, zone)
            if here is None:
                return None
            item, pos, to_real = here
            if item[0] == PROGRAMME and pos == item[2] and item[4] == 0:
                return item[1], probe
            probe = max(to_real(item[3]), probe + 1)
        return None

    def following(self, now, zone):
        """The clip that comes on when what is on at `now` ends, cards passed over; or None.

        Not a method of the Kotlin class: it is what the tuner arrives at by asking again when a
        clip ends, and again when the card after it does.
        """
        here = self._locate(now, zone)
        if here is None:
            return None
        probe = here[2](here[0][3])
        for _ in range(UP_NEXT_PROBES):
            here = self._locate(probe, zone)
            if here is None:
                return None
            item, _, to_real = here
            if item[0] != CARD:
                return item[1]
            probe = max(to_real(item[3]), probe + 1)
        return None

    def on_air(self, now, zone, up_next):
        """The stream index on air at `now` - for a card, the one it announces - or None.

        HalfHourSchedule.at as Timetable.at reads it: a card names the next programme to start,
        or with none near whatever opens the next slot, or with nothing at all the first stream.
        `up_next` is this schedule's own up_next(now, zone), handed in because the caller has
        already walked for it and the walk is two hundred items on a channel of shorts.
        """
        here = self._locate(now, zone)
        if here is None:
            return None
        item, _, to_real = here
        if item[0] != CARD:
            return item[1]
        if up_next:
            return up_next[0]
        until = to_real(item[3])
        after = self._locate(until, zone)
        return after[0][1] if after and after[0][0] != CARD else 0


_schedules = {}      # channel number -> (what it was built from, _HalfHourSchedule)
_zone = {}           # zone name -> tzinfo, loaded once


def _television_zone():
    """TELEVISION_ZONE as a tzinfo. Without zone data on this machine, Brisbane's fixed +10."""
    if TELEVISION_ZONE not in _zone:
        try:
            _zone[TELEVISION_ZONE] = zoneinfo.ZoneInfo(TELEVISION_ZONE)
        except Exception as exc:
            print("[warn] no zone data for %s (%s); using +10:00" % (TELEVISION_ZONE, exc), flush=True)
            _zone[TELEVISION_ZONE] = datetime.timezone(datetime.timedelta(hours=10))
    return _zone[TELEVISION_ZONE]


def _schedule_for(channel):
    """The channel's half-hour schedule, built once per lineup: Timetable.scheduleFor.

    Finding a cycle is the expensive part - seconds across the dial, in Python - and the warming
    loop asks every channel every time round. Rebuilt when anything it was built from changes,
    which is what the nightly lineup does to it.
    """
    streams = channel.get("streams") or []
    built_from = (
        tuple(_watch_duration(s) for s in streams),
        tuple(tuple(s.get("parts") or ()) for s in streams),
        bool(channel.get("ordered")),
    )
    number = channel.get("number", 0)
    cached = _schedules.get(number)
    if cached is None or cached[0] != built_from:
        cached = (built_from, _HalfHourSchedule(number, list(built_from[0]), *built_from[1:]))
        _schedules[number] = cached
    return cached[1]


def _on_air_and_next(channel, now, zone):
    """The stream indices a television on default settings needs on `channel` around `now`.

    Timetable.at, with SKIP SPONSORS and SCHEDULE both on. In order, without repeats:
      - what is on air; during an "up next" card, the clip the card announces;
      - the clip that follows it, which is what the set tunes to when this one ends;
      - the next PROGRAMME to start, which is what the banner calls NEXT. The same clip as the
        one before unless a filler comes first.
    A channel that is not a clock channel has no place in the day at all: Tuner.kt opens it on
    its first clip whatever the time, and plays the second after it. The nightly check refuses
    to publish one, so this is for a lineup that got past it.
    """
    streams = channel.get("streams") or []
    if channel.get("rotation") != "clock":
        return list(range(min(2, len(streams))))
    schedule = _schedule_for(channel)
    up_next = schedule.up_next(now, zone)
    on_air = schedule.on_air(now, zone, up_next)
    if on_air is None:
        return []
    wanted = (on_air, schedule.following(now, zone), up_next[0] if up_next else None)
    return list(dict.fromkeys(index for index in wanted if index is not None))


def _wanted_from(channels, now, zone):
    """Every id on air at `now`, or about to be, on `channels`: a pure function of its arguments.

    Current and next, because a clip rolling over is the other moment a set needs a url in a
    hurry and the one it cannot anticipate itself. Channel by channel in dial order.
    """
    wanted = []
    for channel in channels:
        streams = channel.get("streams") or []
        try:
            indices = _on_air_and_next(channel, now, zone)
        except Exception as exc:
            # One malformed channel costs that channel its warming, not the dial.
            print("[warn] no timetable for channel %s: %s" % (channel.get("number"), exc), flush=True)
            continue
        for index in indices:
            if streams[index].get("id"):
                wanted.append(streams[index]["id"])
    return wanted


def _wanted_now(now):
    """Every id the televisions have on air right now, or about to, across the whole dial.

    The whole answer at once, for anyone asking what the server means to warm. The loop itself
    goes channel by channel - see _next_to_warm.
    """
    return _wanted_from(_dial["channels"], now, _television_zone())


def _next_to_warm(now, start):
    """The next on-air id with no fresh url, looking round the dial from CHANNEL [start].

    Returns the id and the channel position after it, or None when everything on air is warm.
    One at a time and from where the last one left off: batches of twenty from the top of the
    dial took forty minutes each at this rate, so most were stale when fetched and only the first
    fourteen channels were ever reached.

    The position counts channels, not ids. A channel wants one, two or three ids depending on
    the minute, so a place in the list of ids meant a different channel every time the list
    changed length: replayed over a day, a place saved after channel 87 wrapped to channel 1
    when seven ids dropped out, and channels 88 and 89 were never looked up at all. One id per
    channel per lap, too, so what is on air right across the dial comes before what is next.
    """
    channels = _dial["channels"]
    zone = _television_zone()
    for step in range(len(channels)):
        at = (start + step) % len(channels)
        for video_id in _wanted_from([channels[at]], now, zone):
            if not _lookup(video_id, now) and _failed.get(video_id, 0) <= now:
                return video_id, at + 1
    return None


def _warm_forever():
    """Keep the dial resolved: one lookup every MIN_GAP_SECONDS, round the dial."""
    _refresh_dial()
    _check_extractor()
    last_dial_fetch = time.time()
    last_canary = time.time()
    cursor = 0
    while True:
        try:
            if time.time() - last_dial_fetch > 3600:
                _refresh_dial()
                last_dial_fetch = time.time()
            if time.time() - last_canary > 3600:
                _check_extractor()
                last_canary = time.time()
            # Here rather than on a timer of its own: the service can be restarted at any moment,
            # and a television's direct request learns languages too.
            if _languages_dirty:
                _save_languages()
            pick = _next_to_warm(int(time.time()), cursor) if _usable() else None
            if not pick:
                time.sleep(30)
                continue
            video_id, cursor = pick
            tiers, error = _resolve(video_id)
            if tiers:
                _remember(video_id, tiers)
                _stats["resolved"] += 1
            else:
                _stats["failed"] += 1
                print("[warn] %s: %s" % (video_id, error), flush=True)
            time.sleep(MIN_GAP_SECONDS)
        except Exception as exc:
            print("[warn] sweep failed: %s" % exc, flush=True)
            time.sleep(60)


@app.get("/health")
def health():
    """Instant, and the only thing the app calls to decide whether this is worth using.

    It must never do work: the whole point is that a set on a hotspot in a car discovers in
    milliseconds that this is unreachable and gets on with resolving things itself.
    """
    # `ok` is about whether this service is worth ASKING, which is not the same as whether the
    # process is running. A service whose extractor is broken should be skipped by the
    # televisions in favour of resolving on their own, and saying so here is how they know.
    return {
        "ok": _usable(),
        "blocked": _blocked,
        "cached": len(_cache),
        "channels": len(_dial["channels"]),
        "extractor": {k: _extractor[k] for k in ("ok", "version", "detail", "checked_at")},
        **_stats,
    }


@app.get("/languages")
def languages():
    """Every clip whose language this has seen, and which of them are not English.

    Served rather than acted on: this machine is an accelerator and must never be something the
    dial depends on, so it reports what it has learned and the nightly curation decides what to
    do about it.
    """
    if not _languages_loaded:
        raise HTTPException(status_code=503, detail="the saved languages could not be read")
    with _languages_lock:
        seen = dict(_languages)
    foreign = {k: v for k, v in seen.items()
               if v and not v.lower().startswith(ENGLISH_PREFIX)}
    return {"seen": len(seen), "foreign": foreign}


@app.get("/resolve")
def resolve(v: str = Query(..., pattern=ID_PATTERN)):
    now = int(time.time())
    entry = _lookup(v, now)
    if entry:
        _stats["hits"] += 1
        return JSONResponse({"id": v, "warm": True, **entry["tiers"]})

    # A miss is still worth serving: this machine resolving on demand is no slower than the
    # television doing it, and the answer warms the cache for the next set to ask.
    _stats["misses"] += 1
    tiers, error = _resolve(v)
    if not tiers:
        raise HTTPException(status_code=404, detail=error or "could not resolve")
    _remember(v, tiers)
    return JSONResponse({"id": v, "warm": False, **tiers})


@app.on_event("startup")
def _start():
    """Begun with the server rather than on import, so a test can load this file in peace.

    The saved languages first: /languages feeds the nightly foreign verdicts, and an empty answer
    there withdraws every one of them. The survey that used to fill it - a walk of all nine
    thousand clips - is gone since 31 Dec 2026: it was most of the request volume behind the bot
    flag. Ordinary lookups still add to it.
    """
    _load_languages()
    threading.Thread(target=_warm_forever, daemon=True).start()
