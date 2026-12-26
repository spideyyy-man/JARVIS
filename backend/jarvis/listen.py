"""Offline voice input: wake word + speech recognition on this computer, no browser speech service.

Why: the browser's recogniser (Web Speech API) sends audio to an online service; on the owner's laptop it failed with
"Speech recognition error: network". Here everything runs locally:

  microphone (sounddevice, 16 kHz) -> "Hey Jarvis" wake word (openWakeWord, ~1 MB ONNX model, a fraction of one core)
  -> record until the user stops talking (energy endpointing) -> Whisper `small` (faster-whisper, CTranslate2 int8)
  -> text + language, chosen between English and Tamil automatically.

Measured on the owner's laptop (2026-11-19, CPU at 100% from other apps): wake word 1.00 on "Hey Jarvis", 0.00 on other
speech; Whisper small picked the right language on 6/6 Tamil and 3/3 English clips, Tamil character error ~10% (base:
3/6 languages, ~33%). Whisper small uses ~0.5 GB while loaded.

The listener runs in its own thread. It reports through two callbacks (called from that thread): `on_event(type, data)`
and `on_utterance(text, language, info)`. `VoiceService` connects them to JARVIS (event bus + chat) on the server's loop.
"""
from __future__ import annotations

import asyncio
import collections
import concurrent.futures
import contextlib
import difflib
import os
import queue
import re
import threading
import time
from pathlib import Path
from typing import Callable

from .hands import DICTATION_IDLE, Hands, RISKY

RATE = 16000
WAKE_SKIP_FRAMES = 5  # 0.4 s after the wake word: the end of "Jarvis" and the chime are not the request
MIC_LINGER = 60.0  # with the wake word off, the microphone closes this long after its last use (opening it takes ~0.15 s)
PRE_ROLL_FRAMES = 6  # 0.48 s kept before a follow-up starts, so its first word is not cut off
RETRY_BELOW = -0.6  # base.en less sure than this -> ask the bigger model too and keep the more confident text
UNCLEAR_BELOW = -0.95  # still this unsure -> "didn't catch that" instead of acting on it. On the owner's real recordings
#   every garbled transcription scored -0.96..-1.28 ("Return to the pre-order", "...link in the description below") and
#   the right ones -0.05..-0.5 (2026-11-20).
# Tamil, written by the bigger model: real Tamil (6 reference clips + the owner's 3 recordings) scored -0.09..-0.46;
# English speech forced into Tamil -0.39..-0.96, and the owner's garbled "...link in the description below" (heard as
# Tamil, 88%) -0.66. Below this, the English model gets a say; if it is not sure either, "didn't catch that".
TA_UNCLEAR_BELOW = -0.55
ENGLISH_SURE = -0.5  # the English model this sure of a clip "heard as Tamil" -> it was English
# After "Jarvis" the English model hears Tamil as English-looking nonsense, never confidently: every Tamil clip scored
# below -0.6 in English (-0.67..-1.64). So an unsure "Jarvis, <...>" is checked for Tamil before it is given up on.
TA_HINT_BELOW = RETRY_BELOW
HEAD_SECONDS = 1.6  # the start of a segment checked alone for "Jarvis" (0.48 s of lead-in + the wake word)
# Unsure English that the language check gave at least this much Tamil gets a Tamil second opinion, kept only when the
# Tamil model is this sure (real Tamil: -0.09..-0.3 mostly; no English recording forced into Tamil scored above -0.39).
TA_SECOND_OPINION, TA_SURE = 0.2, -0.35
# The Tamil-trained model is far surer of itself (right Tamil -0.01..-0.2; a garbled 12 s recording -0.49), so it has its
# own "unclear" limit - and its confidence cannot tell Tamil from English: it wrote the owner's English as Tamil-script
# English at -0.12..-0.42 ("Can you talk in Tamil" -> கேன்யூ டாக்கின் தமிழ்). With it, the language check alone decides.
TA_TRAINED_UNCLEAR_BELOW, TA_TRAINED_SURE = -0.4, None
TIE = 0.15  # a Tamil share within 0.35..0.65 is too close to call: the conversation's language decides
SHRUTI_ROUTE_BELOW = 0.45  # ask the bilingual model to recheck a weak Whisper language decision
# Prompt for the plain-"Jarvis" check: naming the look-alikes lets the model tell them apart. Measured on 9 cases
# (synthetic voices + the owner's real "JARVIS, I want you..." and "Hey JARVIS"): 9/9 with this prompt; 5/9 with no
# prompt ("Jair is", "Jardus"); a prompt starting "Jarvis," made it write "Jarvis" before "Javascript is fun".
# "Spidey" (2026-12-25), 4-5 Windows voices: heard 11 of 12 with "hey spider" accepted; 0 false wakes on JavaScript, speedy,
# "I spied", service. Known false wake: "Spider in the kitchen" was written "Spidey ..." for 3 of 4 voices; Jarvis 4 of 5.
# With Spidey first in the prompt it wrote "Jarvis script is fun". Not measured on the owner's voice.
VERIFY_PROMPT = "Jarvis, Travis, JavaScript, service, nervous. Spidey, spider, speedy."
RETRY_MARGIN = 0.15
VERIFY_GAP = 1.0  # s between plain-"Jarvis" checks, so background chatter cannot keep the CPU busy
# Plain "Jarvis" is caught by a streaming keyword spotter (sherpa-onnx, zipformer trained on GigaSpeech, 3.3M parameters,
# ~17 MB). The Whisper check it replaces took a median 15 s per check on the owner's overloaded laptop (up to 57 s), so
# they had to call 5-10 times (2026-11-21). Measured: all 6 of the owner's real "Jarvis" recordings caught, 0 false wakes
# in 184 s of their ordinary English and Tamil speech, ~0.16 s of CPU per second of audio. It misses some robotic
# synthetic Indian voices. Whisper checking stays only as the fallback when the spotter is not installed.
KWS_FOLDER = "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
KWS_TAG = "epoch-12-avg-2-chunk-16-left-64"
KWS_BOOST, KWS_THRESHOLD = 2.0, 0.2
KWS_KEYWORDS = ("\u2581JA R VI S @JARVIS", "\u2581HE Y \u2581JA R VI S @HEY_JARVIS",
                "\u2581SP ID E Y @SPIDEYY", "\u2581SP ID Y @SPIDY", "\u2581HE Y \u2581SP ID E Y @HEY_SPIDEYY")  # the model's BPE pieces for the words
KWS_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/"
           "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01.tar.bz2")
KWS_SHA256 = "f170013b4716e41b62b9bfd809687c207cef798ef9bc6534d524e17af9b6561a"
# Second chance: a short separate utterance the spotter did not take is checked by the English model in a background
# thread (the listening loop never waits for it), at most one at a time. "Jarvis" there still wakes JARVIS, ~1-3 s late,
# instead of not at all (2026-11-21: the owner called "Jarvis" and got no response).
SECOND_CHANCE_MAX = 2.5  # s of speech checked whole; longer utterances are checked by their first HEAD_SECONDS only
# Personal-model score at which a segment is a likely call: checked first, even right after other speech, and Whisper's
# spelling only has to sound like "Jarvis". On the owner's recordings (2026-11-27): live calls 9/10 (Whisper's exact
# "Jarvis" alone 7/10, the personal model's own 0.99 alone 4/10), 0 false wakes on 67 room clips and requests.
PERSONAL_CANDIDATE = 0.85


def sounds_like_jarvis(text: str, name: str = "jarvis") -> int | None:
    """Where a word that sounds like "Jarvis" ends in the first three words of `text`, or None. How Whisper spelled the
    owner's "Jarvis": Jarrus, Dharis, Darvish, Jodders, "And Jodabis" (two words joined). Only used when the personal
    model also thinks it was the owner's call - alone, a sound-alike is not enough."""
    words = list(re.finditer(r"[A-Za-z]+", text))[:3]
    for i, w in enumerate(words):
        options = [(w.group().lower(), w.end())]
        if i + 1 < len(words):
            options.append((w.group().lower() + words[i + 1].group().lower(), words[i + 1].end()))
        for word, end in options:
            if len(word) >= 4 and difflib.SequenceMatcher(None, word, name).ratio() >= 0.6:
                return end
    return None
# On the owner's live calls (2026-11-21) the keyword spotter caught 0/2 at every setting, even where it already woke on
# their ordinary requests; the second chance caught 2/2 in ~1 s. So every separate utterance gets this check.
WAKE_SAMPLES = 40  # short unanswered utterances kept (this computer only) to see why a call was missed
ENROLL_CALLS = 10  # "learn my voice": how many times the owner says "Jarvis"
ENROLL_TIMEOUT = 120.0  # s for the whole enrolment
RETRAIN_AFTER = 5  # confirmed live calls collected before the personal model is trained again
WAKE_PREFILTER = 0.03  # any hint of "jarvis" in a speech segment -> confirm with the English model (ordinary speech: 0.00)
WAKE_WHILE_TALKING = 0.85  # while JARVIS speaks, only a very clear wake word counts (it must not wake itself)
MIN_WAKE_FRAMES = 4  # 0.32 s: shorter sounds are not "Jarvis"
SEG_END_FRAMES = 6  # 0.48 s of quiet ends a speech segment
SEG_MAX_FRAMES = 100  # 8 s: longer speech is conversation, not "Jarvis, <request>" (Tamil requests run longer than English)
WAKE_START = re.compile(r"^\W*(?:(?:hey|hi|ok|okay|yo)\W+)?(?:(?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))|jervis|jarvi|jarves|javis|(?<=hey, )spider|(?<=hey )spider)\b\W*", re.I)
FOLLOW_START = 0.6  # speech probability that starts a follow-up (stricter than VAD_START: no wake word to confirm it)
PTT_TAIL_FRAMES = 3  # 0.24 s recorded after the talk key is released
CHIME_FRAMES = 3  # 0.24 s after the wake word: the chime (speak.Speaker.chime, 0.18 s) is not the user's speech
STALE_AFTER = 20.0  # s: a request heard this slowly is not acted on (on the laptop one took 912 s while the CPU was full)
FAST_TEXT_LANGUAGES = {"en"}
# The words people say to JARVIS, given to the English model as context. Measured on today's real commands spoken by
# Windows' Indian-English voices through a simulated laptop mic: 12.3% word errors without it, 2.3% with it; silence
# still comes out empty (no invented words).
VOCABULARY = ("Spidey, JARVIS, what time is it? Open Notepad, Claude, Chrome, Google, YouTube. Create a file, a folder, on my Desktop, "
              "Documents, Downloads. index.html, notes.txt, hi.txt. Search the web. Volume, brightness. Remind me. Delete, rename, move. "
              "Can you talk in Tamil? Weather, timer, alarm. Maths exam, accountancy, business studies project. Browser control. "
              "Fill this form. Set up the browser connector. Show numbers. Click 5. Minimize window. Take a screenshot.")  # "Fill this form" was heard as "Film this phone" (2026-11-22)
# "talk in Tamil" was heard as "dock in the mill", "maths exam" as "Maxx exam" (2026-11-20)
# English is decoded with beam search (5 candidates): 2.8% -> 2.3% word errors on the Indian-English test clips for ~8% more
# time, and on the owner's recordings "I'm glad to go" -> "I'm not going to let it go", "Ejaris" -> "Hey JARVIS" (2026-11-21)
ENGLISH_BEAM = 5
VAD_START, VAD_STAY = 0.5, 0.35  # speech probability to start talking / to keep counting as talking
SPEECH_END_VAD = 0.5  # s of non-speech that ends an utterance with the speech detector (0.7 s with loudness only)
KEEP_SAMPLES = 30  # the last utterances are kept (only on this computer) to tune recognition on the user's real voice
FRAME = 1280  # 80 ms: what openWakeWord expects per call
FRAME_S = FRAME / RATE


# -- pieces that are pure logic (unit-tested without a microphone or models) ------------------------------------------
RETRY_FIRST, RETRY_LAST = 10.0, 300.0  # seconds before listening is restarted after a crash (doubles up to the last)


class Endpointer:
    """Decides when an utterance has started and ended from per-frame loudness (RMS of int16 samples).

    The noise floor is learned while waiting for the wake word, so a fan or a noisy room raises the bar."""

    def __init__(self, noise: float = 120.0, start_timeout: float = 7.0, end_silence: float = 0.7, max_length: float = 15.0, min_speech: float = 0.35):
        self.noise, self.start_timeout, self.end_silence, self.max_length, self.min_speech = noise, start_timeout, end_silence, max_length, min_speech
        self.reset()

    def reset(self) -> None:
        self.elapsed = self.speech = self.silence = 0.0
        self.started = False

    def learn(self, rms: float) -> None:
        """Background level while idle: follows quiet frames quickly and loud ones (speech, music) slowly."""
        rate = 0.05 if rms < self.noise else 0.01
        self.noise = max(30.0, self.noise + (rms - self.noise) * rate)

    @property
    def threshold(self) -> float:
        return max(self.noise * 2.5, 250.0)

    def feed(self, rms: float) -> str:
        """Loudness-based (the fallback when the speech detector is unavailable): see feed_speech."""
        return self.feed_speech(rms >= self.threshold)

    def feed_speech(self, is_speech: bool) -> str:
        """'wait' (nothing said yet), 'speech', 'done' (finished talking), 'timeout' (never started)."""
        self.elapsed += FRAME_S
        if is_speech:
            self.speech += FRAME_S
            self.silence = 0.0
            if self.speech >= 0.16:
                self.started = True
        else:
            self.silence += FRAME_S
            if not self.started and self.silence >= 0.3:
                self.speech = 0.0  # scattered noise must not add up to "speech started"
        if not self.started:
            return "timeout" if self.elapsed >= self.start_timeout else "wait"
        if self.elapsed >= self.max_length:
            return "done"
        if self.silence >= self.end_silence:
            if self.speech >= self.min_speech:
                return "done"
            # Only a short sound before the pause - the end of "Jarvis", a cough: not the request. Keep waiting for it
            # (it used to end here, so JARVIS stopped listening before the user had said anything; 2026-11-20).
            self.started, self.speech, self.silence = False, 0.0, 0.0
            return "timeout" if self.elapsed >= self.start_timeout else "wait"
        return "speech"


WAKE_PREFIX = re.compile(r"^\s*(?:(?:hey|hi|ok|okay|ஹே)[\s,.!]*)?(?:(?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))|ஜார்விஸ்|ஜார்வீஸ்)[\s,.!?:]*", re.I)
# What Whisper tends to "hear" in silence or noise.
HALLUCINATIONS = {"", "you", "thank you", "thanks", "thank you for watching", "thanks for watching", "bye", "okay", "ok", "so", "uh", "um",
                  "subtitles by the amara.org community", "please subscribe", "like and subscribe", "oh", "நன்றி"}
HALLUCINATION_PARTS = ("link in the description", "subscribe to", "thanks for watching", "see you in the next")


def seg_quiet_at_end(frames: list, n: int) -> int:
    """A segment always ends with the quiet frames that closed it; they are not speech."""
    return min(n, len(frames))


# "Jarvis" as the Tamil model writes it: ஜார்விஸ், ஜாவிஸ், சார்விஸ், ஜர்விஸ், யார்விஸ், ஜார்வீஸ் (or in English letters)
TA_WAKE = re.compile(r"^[\s,.!?]*(?:(?:hey|hi|ok|okay|ஹே|ஹாய்|ஓகே)[\s,.!]+)?(?:(?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))|[ஜசய]ா?(?:ர்)?வ[ிீ](?:ஸ்|ஷ்|ச்)?|ஸ்?பை[டத][ிீ])(?![஀-௿])[\s,.!?:]*", re.I)


# Once "Jarvis" is confirmed, the Tamil model's first word is its spelling of it when it starts with ஜ (a loanword
# letter rarely starting a request) or J.
TA_WAKE_LOOSE = re.compile(r"^[\s,.!?]*(?:(?:hey|hi|ok|ஹே|ஹாய்|ஓகே)[\s,.!]+)?(?:[ஜJj]|ஸ்?பை)\S*[\s,.!?:]*")


TAMIL_MODEL_URL = "https://huggingface.co/ukta-app/whisper-tamil-ct2/resolve/main/"  # int8 conversion of vasista22/whisper-tamil-small
TAMIL_MODEL_FILES = ("config.json", "preprocessor_config.json", "tokenizer.json", "vocabulary.json", "model.bin")


def resolve_tamil_model(models_dir: Path, choice: str) -> str | None:
    """'tamil-small' -> its folder when installed; a folder path as is; a model size ('small') as is; None if missing."""
    if not choice:
        return None
    if choice == "shruti-tamil":
        model = Path(models_dir) / "whisper-ta" / "shruti-tamil.cact"
        return str(model) if model.is_file() else None
    if choice == "tamil-small":
        folder = Path(models_dir) / "whisper-ta" / "ukta"
        return str(folder) if (folder / "model.bin").is_file() else None
    if Path(choice).is_dir():
        return choice
    return choice if re.fullmatch(r"(?:tiny|base|small|medium|large-v\d)(?:\.en)?", choice) else None


def download_wake_model(models_dir: Path, log=print) -> bool:
    """The "Jarvis" keyword spotter (~17 MB archive, checksum-checked) into <models>/kws; skips it when present."""
    import hashlib
    import tarfile

    import httpx

    dest = Path(models_dir) / "kws"
    if (dest / KWS_FOLDER / "tokens.txt").is_file():
        return True
    dest.mkdir(parents=True, exist_ok=True)
    archive = dest / "kws.tar.bz2"
    try:
        with httpx.stream("GET", KWS_URL, follow_redirects=True, timeout=httpx.Timeout(120, connect=20)) as r:
            r.raise_for_status()
            with open(archive, "wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != KWS_SHA256:
            raise ValueError("checksum mismatch")
        with tarfile.open(archive, "r:bz2") as t:
            t.extractall(dest, filter="data")
        log("   keyword spotter: ok")
        return True
    except Exception as e:  # noqa: BLE001
        log(f"   keyword spotter: failed ({type(e).__name__}: {e})")
        return False
    finally:
        archive.unlink(missing_ok=True)


def download_tamil_model(models_dir: Path, log=print) -> bool:
    """Whisper small trained on Tamil (Apache-2.0, ~240 MB) into <models>/whisper-ta/ukta; skips files that are there."""
    import httpx

    folder = Path(models_dir) / "whisper-ta" / "ukta"
    folder.mkdir(parents=True, exist_ok=True)
    ok = True
    for name in TAMIL_MODEL_FILES:
        path = folder / name
        if path.is_file() and path.stat().st_size > 0:
            continue
        try:
            with httpx.stream("GET", TAMIL_MODEL_URL + name, follow_redirects=True, timeout=httpx.Timeout(120, connect=20)) as r:
                r.raise_for_status()
                tmp = path.with_suffix(path.suffix + ".part")
                with open(tmp, "wb") as f:
                    for chunk in r.iter_bytes(1 << 20):
                        f.write(chunk)
                tmp.replace(path)
            log(f"   {name}: ok")
        except Exception as e:  # noqa: BLE001
            ok = False
            log(f"   {name}: failed ({type(e).__name__})")
    return ok


def strip_tamil_wake(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return TA_WAKE.sub("", text, count=1).strip()


def clean_transcript(text: str) -> str:
    """Drop a leading "Hey Jarvis" (the wake phrase is often still in the recording) and tidy spacing."""
    text = re.sub(r"\s+", " ", text).strip()
    return strip_tamil_wake(WAKE_PREFIX.sub("", text, count=1).strip())


def is_noise(text: str, no_speech: float, logprob: float) -> bool:
    plain = re.sub(r"[^\w\s]", "", text.lower()).strip()
    if plain in HALLUCINATIONS or any(part in plain for part in HALLUCINATION_PARTS):
        return True
    return no_speech > 0.6 and logprob < -0.8


def pick_language(detected: str, probs: dict[str, float], allowed: tuple[str, ...]) -> str:
    """Whisper's language, limited to the ones the user speaks (it calls Tamil Telugu or Hindi now and then)."""
    if not allowed or detected in allowed:
        return detected
    return max(allowed, key=lambda lang: probs.get(lang, 0.0))


# -- the listener -------------------------------------------------------------------------------------------------------
class LocalListener:
    def __init__(self, models_dir: Path, on_event: Callable[[str, dict], None], on_utterance: Callable[[str, str, dict], None], *,
                 model_size: str = "small", fast_size: str = "base", english_size: str = "base.en", languages: tuple[str, ...] = ("en", "ta"), wake_threshold: float = 0.5,
                 threads: int = 0, accurate_idle: float = 15 * 60, tamil_model: str = ""):
        self.models_dir, self.on_event, self.on_utterance = Path(models_dir), on_event, on_utterance
        # Tamil text: Whisper small trained on Tamil (IIT Madras) when installed - 2.0% character errors on the Tamil test
        # clips where plain small made 9.9%, and it writes the owner's spoken Tamil instead of nonsense (2026-11-20)
        self.shruti_source = (resolve_tamil_model(self.models_dir, "shruti-tamil") or "") if tamil_model == "shruti-tamil" else ""
        # Keep the known Tamil Whisper model available as a failure fallback and for language second opinions.
        self.tamil_source = (resolve_tamil_model(self.models_dir, "tamil-small") or "") if tamil_model == "shruti-tamil" else (resolve_tamil_model(self.models_dir, tamil_model) or "")
        self.tamil_trained = bool(self.tamil_source) and self.tamil_source != model_size
        self._tamil = None
        self._shruti = None
        # all cores: measured on the owner's laptop under load, 8 threads took 4-8 s per request where 4 took ~15 s
        self.model_size, self.languages, self.wake_threshold, self.threads = model_size, languages, wake_threshold, threads or min(8, os.cpu_count() or 4)
        # Two models (measured on the owner's laptop, CPU half busy): base hears the language right and writes English
        # well in ~2.5 s; small takes ~8 s but is needed for Tamil text. So base first, small only for Tamil.
        self.fast_size, self.accurate_idle, self.english_size = fast_size, accurate_idle, english_size
        self._english = None
        self._pool = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="jarvis-stt")  # English decode, beside the language check
        self._ptt_held = self._ptt_tail = 0
        self.keep_samples = True
        self._mic_until = 0.0
        self.wake_on = True  # False: no wake-word work at all; only the shortcut, the Talk button and follow-ups listen
        self._accurate = None
        self._accurate_lock = threading.Lock()
        self._accurate_timer: threading.Timer | None = None
        self.state = "off"  # off | loading | waiting | recording | transcribing | error
        self.error = ""
        self.last: dict = {}
        self._stop = threading.Event()
        self._listen_now = threading.Event()
        self._ptt_start = threading.Event()
        self._ptt_active = threading.Event()
        self._drain = threading.Event()
        self._jarvis_talking = False
        self._spoke_until = 0.0
        self._follow_until = 0.0
        self._trigger = ""
        self._last_lang: str | None = None
        self._thread: threading.Thread | None = None
        self._checker: threading.Thread | None = None
        self._whisper = None
        self._whisper_ready = threading.Event()
        self._frames: queue.Queue = queue.Queue(maxsize=200)
        # what the listener is doing, for the voice log and status: why a "Jarvis" was or was not answered
        self.stats = {"frames": 0, "dropped": 0, "behind_s": 0.0, "max_behind_s": 0.0, "mic_level": 0.0, "level": 0.0, "keyword_hits": 0,
                      "keyword_ignored": 0, "wake_peak": 0.0, "speech_unanswered": 0}
        self.log_path = self.models_dir.parent / "voice-log.jsonl"
        self._model_lock = threading.RLock()  # the speech models are used by the loop and the second-chance thread
        self._second: queue.Queue = queue.Queue(maxsize=1)
        self._late: tuple | None = None  # a "Jarvis" found by the second chance, for the loop to act on
        # the owner's own wake model (wake_personal.py): enrolment + calls the second chance confirmed
        from .wake_personal import PersonalWake

        self.personal = PersonalWake(self.models_dir.parent / "wake-personal")
        self.personal.load()
        self._enroll: dict | None = None
        self._training = threading.Lock()
        from .owner_voice import OwnerVoice

        self.owner = OwnerVoice(self.models_dir / "speaker", self.models_dir.parent / "wake-personal" / "voiceprint.npy")

    def log(self, event: str, **data) -> None:
        """One line per event in <data>/voice-log.jsonl (this computer only; ~0.5 MB, then the older half is dropped)."""
        try:
            import json

            line = json.dumps({"t": round(time.time(), 2), "at": time.strftime("%H:%M:%S"), "event": event, **data}, ensure_ascii=False)
            if self.log_path.exists() and self.log_path.stat().st_size > 512 * 1024:
                keep = self.log_path.read_text(encoding="utf-8").splitlines()[-1500:]
                self.log_path.write_text("\n".join(keep) + "\n", encoding="utf-8")
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:  # noqa: BLE001 - logging must never stop listening
            pass

    @staticmethod
    def missing() -> str:
        """Empty when the packages are installed, else what to install. Only looks them up - importing them loads
        native libraries (seconds, minutes while antivirus scans them), and the floating icon asks twice a second.
        A package that is present but broken shows up as the listener's error when it starts."""
        import importlib.util

        mods = (("sounddevice", "sounddevice"), ("openwakeword", "openwakeword"), ("faster_whisper", "faster-whisper"))
        return " ".join(pkg for mod, pkg in mods if importlib.util.find_spec(mod) is None)

    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> None:
        if self.running():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._supervise, daemon=True, name="jarvis-listener")
        self._thread.start()

    def _supervise(self) -> None:
        """Keeps listening: after a crash (low memory, microphone gone) try again instead of staying deaf."""
        wait = RETRY_FIRST
        while not self._stop.is_set():
            began = time.time()
            try:
                self._run()  # returns on stop, or with state "error" when it cannot go on
            except Exception as e:  # noqa: BLE001
                self.error = f"listener stopped: {type(e).__name__}: {e}"
                self.log("listener crashed", error=self.error)
                self._set("error", error=self.error)
            if time.time() - began > RETRY_LAST:  # it had been working: this is a new problem, retry soon
                wait = RETRY_FIRST
            if self._stop.wait(wait):
                return
            wait = min(wait * 2, RETRY_LAST)
            while not self._frames.empty():  # audio from before the crash is stale
                self._frames.get_nowait()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._set("off")

    def set_talking(self, on: bool) -> None:
        """JARVIS is (not) speaking: while it does, its own voice must not wake it or count as the user's follow-up."""
        self._jarvis_talking = on
        if not on:
            self._spoke_until = time.time() + 0.6  # the room still echoes for a moment

    def _verify_wake(self, audio, loose: bool = False) -> tuple[str, dict] | None:
        """Was this short speech segment "Jarvis ..."? (text after the wake word, info) or None. ~1 s with base.en."""
        if not self._whisper_ready.wait(timeout=0.1) or self._whisper is None:
            return None
        with self._model_lock:
            return self._verify_wake_locked(audio, loose)

    def _second_chance_worker(self) -> None:
        while not self._stop.is_set():
            try:
                audio, stem, personal = self._second.get(timeout=0.5)
            except queue.Empty:
                continue
            t0 = time.time()
            loose = personal >= PERSONAL_CANDIDATE  # the owner's voice model half-recognised it: accept sound-alikes
            try:
                if len(audio) <= SECOND_CHANCE_MAX * RATE:
                    found = self._verify_wake(audio, loose)
                elif self._head_is_jarvis(audio, loose):
                    # "Jarvis, <a longer request>": the start said Jarvis - the whole segment is the request
                    text, lang, info = self.transcribe(audio)
                    found = (text, {**info, "language": lang})
                else:
                    found = None
            except Exception as e:  # noqa: BLE001
                self.log("second chance failed", error=f"{type(e).__name__}: {e}")
                continue
            self.log("second chance", jarvis=found is not None, rest=(found[0][:80] if found else ""), seconds=round(time.time() - t0, 1),
                     personal=round(personal, 3), matched=(found[1].get("matched", "exact") if found else ""))
            if stem is not None:
                self._label_wake_sample(stem, found is not None)
            if found is not None:
                if found[0]:
                    self._add_owner(found[1], audio)
                self._late = found
                if not found[0] and len(audio) <= SECOND_CHANCE_MAX * RATE and found[1].get("matched", "exact") == "exact" and found[1].get("name", "jarvis") == self.personal.word():
                    self._learn_from_call(audio)  # only calls Whisper spelled "Jarvis" itself: the model must not teach itself

    def _add_owner(self, info: dict, audio) -> None:
        """Note on a request how much it sounds like the owner (absent until they have enrolled)."""
        info["voice_checked"] = self.owner.ready()
        info["owner_score"] = self.owner.score(audio)
        if info["voice_checked"]:
            self.log("speaker", score=info["owner_score"], seconds=round(len(audio) / RATE, 1))

    def make_voiceprint(self) -> bool:
        from .wake_personal import load_wav

        try:
            clips = [load_wav(p) for p in sorted((self.models_dir.parent / "wake-personal" / "positives").glob("enroll-*.wav"))]
            done = self.owner.enroll(clips)
        except Exception as e:  # noqa: BLE001
            self.log("voiceprint failed", error=f"{type(e).__name__}: {e}")
            return False
        self.log("voiceprint", made=done, clips=len(clips))
        return done

    def _label_wake_sample(self, stem: Path, jarvis: bool) -> None:
        try:
            import json

            path = stem.with_suffix(".json")
            note = json.loads(path.read_text(encoding="utf-8"))
            note["jarvis"] = jarvis
            path.write_text(json.dumps(note), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    def _learn_from_call(self, audio) -> None:
        """A live "Jarvis" the Whisper check confirmed: one more example of the owner's voice. Every RETRAIN_AFTER of them
        the personal model is trained again in the background (only once the owner has enrolled)."""
        try:
            self.personal.add_positive(audio, "call")
        except Exception:  # noqa: BLE001
            return
        self.retrain_if_due()

    def retrain_if_due(self) -> bool:
        """Retrain once RETRAIN_AFTER confirmed calls were saved since the model was trained. Counted from the files, not
        in memory: the counter used to reset on every restart, so 10 calls saved over several runs (22 Nov) never
        retrained the model. Also called at start-up."""
        if not self.personal.ready() or self.personal.new_calls() < RETRAIN_AFTER:
            return False
        threading.Thread(target=self.train_personal, args=("new calls",), daemon=True, name="jarvis-wake-train").start()
        return True

    def train_personal(self, reason: str = "enrolment") -> dict:
        """Train the owner's wake model on their recordings against room speech (wake samples the Whisper check said
        were not calls) and general speech (downloaded once, ~176 MB). Returns the report (or {"error": ...})."""
        if not self._training.acquire(blocking=False):
            return {"error": "already training"}
        try:
            import json

            from .wake_personal import GENERAL_FILE, download_general, load_wav

            general_dir = self.models_dir / "wake-negatives"
            download_general(general_dir, log=lambda m: self.log("training", note=m))
            negatives = []
            for wav in sorted((self.models_dir.parent / "wake-samples").glob("*.wav")):
                try:
                    note = json.loads(wav.with_suffix(".json").read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    note = {}
                # only what the Whisper check said was not a call - and not when the voice model disagreed: Whisper misses
                # some of the owner's calls ("Jealous", "Masters"), and training on those as negatives taught the model
                # that the owner's own "Jarvis" is not a call
                if note.get("jarvis") is False and note.get("personal", 0.0) < PERSONAL_CANDIDATE:
                    negatives.append(load_wav(wav))
            # the owner's own voice saying other words: their saved requests after the first 2 s (a request recording can
            # start with "Jarvis")
            for wav in sorted((self.models_dir.parent / "voice-samples").glob("*.wav")):
                try:
                    a = load_wav(wav)
                except Exception:  # noqa: BLE001
                    continue
                if len(a) > 2.6 * RATE:
                    negatives.append(a[int(2.0 * RATE):])
            report = self.personal.train(negatives, general=general_dir / GENERAL_FILE)
            report["reason"] = reason
            if reason == "enrolment":
                self.make_voiceprint()
            self.log("personal wake trained", **report)
            self.on_event("voice.personal", report)
            return report
        except Exception as e:  # noqa: BLE001
            self.log("personal wake training failed", error=f"{type(e).__name__}: {e}")
            self.on_event("voice.personal", {"error": str(e), "reason": reason})
            return {"error": str(e)}
        finally:
            self._training.release()

    def start_enrollment(self, calls: int = ENROLL_CALLS) -> bool:
        """"Learn my voice": the next `calls` short utterances are the owner saying "Jarvis" (nothing is acted on meanwhile)."""
        if not self.running():
            return False
        self.personal.start_over("spidey")
        self._enroll = {"needed": calls, "got": 0, "until": time.time() + ENROLL_TIMEOUT}
        self.log("enrolment started", needed=calls)
        return True

    def _head_is_jarvis(self, audio, loose: bool = False) -> bool:
        """Does a longer segment start with "Jarvis"? Only its first HEAD_SECONDS are read (cheap)."""
        if not self._whisper_ready.wait(timeout=0.1) or self._whisper is None:
            return False
        with self._model_lock:
            model = self._english_model() if self.english_size else self._whisper
            head = list(model.transcribe(audio[: int(HEAD_SECONDS * RATE)], language="en", beam_size=1, vad_filter=True,
                                         condition_on_previous_text=False, without_timestamps=True, initial_prompt=VERIFY_PROMPT)[0])
        text = " ".join(x.text.strip() for x in head).strip()
        return bool(WAKE_START.match(text)) or (loose and sounds_like_jarvis(text, self.personal.word()) is not None)

    def _keep_wake_sample(self, audio, note: dict) -> Path | None:
        """Short unanswered utterances in <data>/wake-samples (keep_samples off -> none), the last WAKE_SAMPLES of them."""
        if not self.keep_samples:
            return
        try:
            import json
            import wave

            import numpy as np

            folder = self.models_dir.parent / "wake-samples"
            folder.mkdir(parents=True, exist_ok=True)
            stem = folder / time.strftime("%Y%m%d-%H%M%S")
            with wave.open(str(stem) + ".wav", "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
            stem.with_suffix(".json").write_text(json.dumps(note), encoding="utf-8")
            for old in sorted(folder.glob("*.wav"))[:-WAKE_SAMPLES]:
                old.unlink(missing_ok=True)
                old.with_suffix(".json").unlink(missing_ok=True)
            return stem
        except Exception:  # noqa: BLE001
            return None

    def _verify_wake_locked(self, audio, loose: bool = False) -> tuple[str, dict] | None:
        t0 = time.time()
        model = self._english_model() if self.english_size else self._whisper
        segments = list(model.transcribe(audio, language="en", beam_size=1, vad_filter=True, condition_on_previous_text=False,
                                         without_timestamps=True, initial_prompt=VERIFY_PROMPT)[0])
        text = " ".join(x.text.strip() for x in segments).strip()
        no_speech = max((x.no_speech_prob for x in segments), default=1.0)
        logprob = min((x.avg_logprob for x in segments), default=-9.0)
        m = WAKE_START.match(text)
        matched = "exact"
        if not m and loose and (end := sounds_like_jarvis(text, self.personal.word())) is not None:
            # the personal model already thinks this was the owner's "Jarvis": accept how Whisper spells their voice
            m, matched = re.match(r"^.{%d}" % end, text, re.S), "sound-alike"
        if not m:
            # With a Tamil request after it, the English model may not write "Jarvis" at all ("Jumpers, before this...").
            # When it is unsure of the segment, look at the start alone: only if that is "Jarvis" is the rest checked
            # for Tamil, so Tamil chatter in the room never wakes the slower Tamil model.
            if not ("ta" in self.languages and logprob < TA_HINT_BELOW and len(audio) > HEAD_SECONDS * RATE):
                return None
            head = list(model.transcribe(audio[: int(HEAD_SECONDS * RATE)], language="en", beam_size=1, vad_filter=True,
                                         condition_on_previous_text=False, without_timestamps=True, initial_prompt=VERIFY_PROMPT)[0])
            head_text = " ".join(x.text.strip() for x in head).strip()
            if not WAKE_START.match(head_text):
                return None
            text, rest = head_text, "<more>"  # "Jarvis" and then something the English model could not read
        else:
            rest = text[m.end():].strip()
        info = {"model": self.english_size or self.fast_size, "detected": "en", "probability": 1.0, "language": "en",
                "no_speech": round(no_speech, 2), "logprob": round(logprob, 2), "fast_seconds": 0.0, "matched": matched,
                "name": "spidey" if re.match(r"\W*(?:(?:hey|hi|ok|okay|yo)\W+)?sp", text, re.I) else "jarvis"}
        if rest and "ta" in self.languages:
            # "Jarvis, <request>": always ask which language it was. The English model was confidently wrong on the
            # owner's everyday Tamil ("I'll be able to kill him like that", -0.27, was Tamil; 2026-11-20).
            try:
                probs = dict(self._whisper.detect_language(audio)[2] or [])
            except Exception:  # noqa: BLE001 - no language check: treat it as English, as before
                probs = {}
            share = probs.get("ta", 0.0) / max(1e-9, probs.get("ta", 0.0) + probs.get("en", 0.0))
            if share > 0.5:
                ta_text, ta_info = self._tamil_text(audio)
                info.update(ta_info, detected="ta", probability=round(share, 2), language="ta")
                rest = "" if ta_info.get("unclear") or not ta_text else ta_text
                return rest, {**info, "seconds": round(time.time() - t0, 1), "audio_seconds": round(len(audio) / RATE, 1)}
        if rest and (rest == "<more>" or is_noise(rest, no_speech, logprob) or logprob < UNCLEAR_BELOW):
            rest = ""  # the wake word was clear but the rest was not: just "Jarvis" - listen for the request again
        return rest, {**info, "seconds": round(time.time() - t0, 1), "audio_seconds": round(len(audio) / RATE, 1)}

    def _tamil_text(self, audio) -> tuple[str, dict]:
        """Tamil words of a "Jarvis, ..." segment, without the wake word (written in Tamil or English letters)."""
        model = self._tamil_model() if (self.tamil_trained or self.model_size != self.fast_size) else self._whisper
        segments = list(model.transcribe(audio, language="ta", beam_size=1, vad_filter=True, condition_on_previous_text=False,
                                         without_timestamps=True)[0])
        text = " ".join(x.text.strip() for x in segments).strip()
        no_speech = max((x.no_speech_prob for x in segments), default=1.0)
        logprob = min((x.avg_logprob for x in segments), default=-9.0)
        info = {"model": self.tamil_name, "no_speech": round(no_speech, 2), "logprob": round(logprob, 2)}
        if is_noise(text, no_speech, logprob):
            return "", info
        if logprob < self.ta_unclear_below():
            return "", {**info, "unclear": text}
        stripped = strip_tamil_wake(text)
        if stripped == text:
            # the wake word is known to be there; the Tamil model spells it freely (ஜால்பேச், ஜாவுஐஸ் on real recordings)
            stripped = TA_WAKE_LOOSE.sub("", text, count=1).strip()
        return stripped, info

    def follow_up(self, seconds: float = 8.0) -> None:
        """Conversation mode: for `seconds` the next thing the user says is taken without the wake word. Called when
        JARVIS has finished saying its reply (what the mic heard while it spoke is dropped first)."""
        if not self.running():
            return
        self._drain.set()
        self._follow_until = time.time() + seconds
        if self.state == "waiting":
            self._set("following", seconds=seconds)

    def end_follow_up(self) -> None:
        self._follow_until = 0.0
        if self.state == "following":
            self._set("waiting")

    def _end_follow_up(self) -> None:
        self._follow_until = 0.0
        if self.state == "following":
            self._set("waiting", note="conversation ended - say Spideyy to start again")

    def reply_language(self, lang: str, info: dict) -> str:
        """The language to say "didn't catch that" in: the conversation's; for a first request the detected one only
        when the language check was sure (garbled English was once heard as 88% Tamil)."""
        if self._last_lang:
            return self._last_lang
        return lang if info.get("probability", 0) >= 0.95 else "en"

    def listen_now(self) -> None:
        """Hotkey / Talk button: take the next utterance without the wake word."""
        self._listen_now.set()

    def asleep(self) -> bool:
        """Wake word off and nothing asked for: skip the wake models and speech checks for this frame."""
        return (not self.wake_on and self.state == "waiting" and self._enroll is None
                and not self._ptt_start.is_set() and not self._listen_now.is_set())

    def mic_needed(self) -> bool:
        """False once nothing has needed the microphone for a while. An open one keeps the laptop's audio driver busy
        (~10% of all CPU, measured 2026-12-26), even when every frame is thrown away."""
        now = time.time()
        if not self.asleep():
            self._mic_until = now + MIC_LINGER
        return now < self._mic_until

    def push_to_talk_start(self) -> None:
        """Begin a hold-to-talk capture; audio is submitted when the key is released."""
        self._ptt_active.set()
        self._ptt_start.set()

    def push_to_talk_stop(self) -> None:
        """End a hold-to-talk capture on key release; cancel a press not yet picked up by the audio loop."""
        self._ptt_active.clear()
        if self.state != "recording" or self._trigger != "push-to-talk":
            self._ptt_start.clear()

    def status(self) -> dict:
        model = f"whisper-{self.english_size} (English)" if self.english_size else f"whisper-{self.fast_size}"
        if self.shruti_source:
            model += " + shruti-tamil (Tamil + English)"
        elif self.tamil_trained:
            model += " + tamil-small (Tamil)"
        elif self.model_size != self.fast_size:
            model += f" + {self.model_size} (Tamil)"
        return {"state": self.state, "error": self.error, "model": model,
                "tamil_backend": "shruti-tamil" if self.shruti_source else self.tamil_name,
                "speech_model_ready": self._whisper_ready.is_set(),
                "wake_phrase": "Jarvis", "wake_detector": "keyword spotter" if getattr(self, "spotter_ready", False) else "speech check",
                "talking": self._jarvis_talking, "stats": dict(self.stats), "last": self.last,
                "owner_voice": self.owner.ready(),
                "personal_wake": {"ready": self.personal.ready(), "recordings": len(self.personal.positives()),
                                  "threshold": round(self.personal.threshold, 3) if self.personal.ready() else None,
                                  "report": self.personal.info, "enrolling": dict(self._enroll) if self._enroll else None}}

    # -- internals ---------------------------------------------------------------------------------------------------
    def _set(self, state: str, **data) -> None:
        self.state = state
        try:
            self.on_event("voice.state", {"state": state, **data})
        except Exception:  # noqa: BLE001 - a reporting problem must not stop listening
            pass

    def _load_whisper(self) -> None:
        try:
            from faster_whisper import WhisperModel

            self._whisper = self._model(self.fast_size)
            # The first real decode is slow (it sets everything up); do it now. transcribe() is lazy: consume it.
            list(self._whisper.transcribe(__import__("numpy").zeros(16000, "float32"), language="en")[0])
            if self.english_size:
                self._english = self._model(self.english_size)
                list(self._english.transcribe(__import__("numpy").zeros(16000, "float32"), language="en")[0])
        except Exception as e:  # noqa: BLE001
            self.error = f"speech model failed to load: {e}"
        self._whisper_ready.set()
        if not self.owner.ready():  # enrolled before voiceprints existed: make one from the same recordings
            self.make_voiceprint()
        if self.owner.ready():  # load the speaker model here, not while the microphone loop is listening
            self.owner.score(__import__("numpy").zeros(RATE * 2, "float32"))

    def _model(self, size: str):
        from faster_whisper import WhisperModel

        # the two that run side by side get 2 threads each: 1.9-2.3 s a request against 2.7-3.5 s one after the other (4 cores)
        threads = min(2, self.threads) if size in (self.fast_size, self.english_size) else self.threads
        return WhisperModel(size, device="cpu", compute_type="int8", cpu_threads=threads, download_root=str(self.models_dir / "whisper"))

    def _english_model(self):
        if self._english is None:
            self._english = self._model(self.english_size)
        return self._english

    def _accurate_model(self):
        """The bigger model for Tamil text: loaded on first use (~8 s), given back after quiet minutes (~0.5 GB)."""
        if self.model_size == self.fast_size:
            return self._whisper
        with self._accurate_lock:
            if self._accurate is None:
                self._accurate = self._model(self.model_size)
            if self._accurate_timer:
                self._accurate_timer.cancel()
            self._accurate_timer = threading.Timer(self.accurate_idle, self._drop_accurate)
            self._accurate_timer.daemon = True
            self._accurate_timer.start()
            return self._accurate

    def _drop_accurate(self) -> None:
        with self._accurate_lock:
            self._accurate = None
            self._tamil = None

    def _tamil_model(self):
        """The model that writes Tamil: the Tamil-trained one when installed, else the bigger multilingual one."""
        if not self.tamil_trained:
            return self._accurate_model()
        with self._accurate_lock:
            if self._tamil is None:
                from faster_whisper import WhisperModel

                self._tamil = WhisperModel(self.tamil_source, device="cpu", compute_type="int8", cpu_threads=self.threads)
            if self._accurate_timer:
                self._accurate_timer.cancel()
            self._accurate_timer = threading.Timer(self.accurate_idle, self._drop_accurate)
            self._accurate_timer.daemon = True
            self._accurate_timer.start()
            return self._tamil

    def _shruti_model(self):
        """Lazy-load the lightweight Tamil-English code-switching model; never load it for English requests."""
        if not self.shruti_source:
            raise RuntimeError("Shruti Tamil model is not installed")
        os.environ.setdefault("CACTUS_TELEMETRY", "0")  # keep local speech processing private
        with self._accurate_lock:
            if self._shruti is None:
                from cactus import Whistle

                self._shruti = Whistle(self.shruti_source)
            return self._shruti

    @property
    def tamil_name(self) -> str:
        return "tamil-small" if self.tamil_trained else self.model_size

    def ta_unclear_below(self) -> float:
        return TA_TRAINED_UNCLEAR_BELOW if self.tamil_trained else TA_UNCLEAR_BELOW

    def ta_sure(self) -> float | None:
        return TA_TRAINED_SURE if self.tamil_trained else TA_SURE

    def _load_spotter(self):
        """The "Jarvis" keyword spotter, or None when it is not installed (then Whisper checks speech segments)."""
        folder = self.models_dir / "kws" / KWS_FOLDER
        try:
            import sherpa_onnx

            if not (folder / "tokens.txt").is_file():
                return None
            keywords = self.models_dir / "kws" / "jarvis-keywords.txt"
            keywords.write_text("\n".join(f"{k.split(' @')[0]} :{KWS_BOOST} #{KWS_THRESHOLD} @{k.split(' @')[1]}" for k in KWS_KEYWORDS) + "\n",
                                encoding="utf-8")
            return sherpa_onnx.KeywordSpotter(
                tokens=str(folder / "tokens.txt"), encoder=str(folder / f"encoder-{KWS_TAG}.int8.onnx"),
                decoder=str(folder / f"decoder-{KWS_TAG}.int8.onnx"), joiner=str(folder / f"joiner-{KWS_TAG}.int8.onnx"),
                num_threads=1, keywords_file=str(keywords), keywords_score=KWS_BOOST, keywords_threshold=KWS_THRESHOLD, max_active_paths=4)
        except Exception as e:  # noqa: BLE001 - fall back to Whisper checks
            self.error = f"keyword spotter unavailable ({type(e).__name__}); using the slower check"
            return None

    def _run(self) -> None:
        try:
            import numpy as np
            import openwakeword
            import sounddevice as sd
            from openwakeword.model import Model

            self._set("loading")
            if self._whisper is None:  # already loaded when this is a retry
                threading.Thread(target=self._load_whisper, daemon=True, name="jarvis-whisper-load").start()
            openwakeword.utils.download_models(["hey_jarvis"])  # ~6 MB once; no-op when present
            wake = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
            spotter = self._load_spotter()
            self.spotter_ready = spotter is not None
            if spotter is not None and not (self._checker and self._checker.is_alive()):
                self._checker = threading.Thread(target=self._second_chance_worker, daemon=True, name="jarvis-wake-second-chance")
                self._checker.start()
            spot = spotter.create_stream() if spotter else None
            try:  # Silero speech detector (shipped with openWakeWord): tells speech from fans, typing and music
                from openwakeword.vad import VAD

                vad = VAD()
            except Exception:  # noqa: BLE001 - fall back to loudness
                vad = None
        except Exception as e:  # noqa: BLE001
            self.error = f"could not start: {e}"
            self._set("error", error=self.error)
            return

        def callback(indata, _frames, _time, _status):
            try:
                self._frames.put_nowait(indata[:, 0].copy())
            except queue.Full:  # the processing thread is behind (CPU busy): drop audio rather than lag further
                self.stats["dropped"] += 1

        def open_mic():
            try:
                s = sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=FRAME, callback=callback)
                s.start()
                return s
            except Exception as e:  # noqa: BLE001 - no microphone, or it is blocked in Windows privacy settings
                self._ptt_start.clear()  # a press that could not be heard must not start recording after the retry
                self._listen_now.clear()
                self.error = f"microphone unavailable: {e}"
                self._set("error", error=self.error)
                return None

        endpoint = Endpointer(end_silence=SPEECH_END_VAD if vad else 0.7)
        speaking = False
        stream = open_mic()
        if stream is None:
            return
        self._mic_until = time.time() + MIC_LINGER
        self.error = ""
        self._set("waiting")
        self.retrain_if_due()  # calls saved during earlier runs count too
        recording: list = []
        skip = 0
        cooldown_until = 0.0
        pre: collections.deque = collections.deque(maxlen=PRE_ROLL_FRAMES)  # the moment before a follow-up starts
        recent_personal: collections.deque = collections.deque(maxlen=SEG_MAX_FRAMES + 2 * SEG_END_FRAMES + PRE_ROLL_FRAMES)
        heard_run = 0  # consecutive speech frames seen during a follow-up window
        seg: list = []  # the current speech segment while waiting (checked for a plain "Jarvis")
        seg_score, seg_quiet, quiet_run, seg_after_quiet, next_verify = 0.0, 0, 99, False, 0.0
        try:
            while not self._stop.is_set():
                if not self.mic_needed():
                    if stream is not None:
                        stream.close()
                        stream = None
                        self.stats["level"] = 0.0
                    self._stop.wait(0.05)
                    continue
                if stream is None:
                    pre.clear()
                    while not self._frames.empty():  # from before it was closed
                        self._frames.get_nowait()
                    stream = open_mic()
                    if stream is None:
                        return
                try:
                    frame = self._frames.get(timeout=0.5)
                except queue.Empty:
                    if self._follow_until and time.time() > self._follow_until:
                        self._end_follow_up()
                    continue
                if self._drain.is_set():  # JARVIS was talking: what the mic heard meanwhile is its own voice
                    self._drain.clear()
                    while not self._frames.empty():
                        self._frames.get_nowait()
                    pre.clear()
                    heard_run = 0
                    if vad:
                        vad.reset_states()
                    continue
                rms = float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))
                st = self.stats
                st["frames"] += 1
                st["behind_s"] = round(self._frames.qsize() * FRAME_S, 2)
                st["max_behind_s"] = max(st["max_behind_s"], st["behind_s"])
                st["level"] = round(st["level"] * 0.5 + rms * 0.5, 1)  # quick: the icon's bars follow it
                st["mic_level"] = round(st["mic_level"] * 0.98 + rms * 0.02, 1)
                if self.state in ("waiting", "following"):
                    endpoint.learn(rms)
                    if self.asleep():
                        pre.append(frame)
                        seg, seg_score, seg_quiet = [], 0.0, 0
                        continue
                    score = max(wake.predict(frame).values())
                    prob = vad.predict(frame, frame_size=640) if vad else (1.0 if rms >= endpoint.threshold else 0.0)
                    now = time.time()
                    talking = self._jarvis_talking or now < self._spoke_until  # JARVIS's own voice is in the mic
                    personal = 0.0
                    if self.personal.ready():  # the owner's own wake model: ~0.1 ms on features the wake model just made
                        personal = self.personal.score(wake.preprocessor.get_features(16))
                        st["personal_peak"] = round(max(st.get("personal_peak", 0.0) * 0.995, personal), 3)
                    recent_personal.append(personal)
                    keyword = False
                    if spot is not None:
                        spot.accept_waveform(RATE, frame.astype(np.float32) / 32768.0)
                        while spotter.is_ready(spot):
                            spotter.decode_stream(spot)
                            if spotter.get_result(spot):
                                keyword = not talking  # it must not wake itself ("I'm JARVIS, your assistant")
                                spotter.reset_stream(spot)
                                st["keyword_hits" if keyword else "keyword_ignored"] += 1
                                self.log("keyword", acted=keyword, talking=talking, behind_s=st["behind_s"], state=self.state,
                                         cooldown=now < cooldown_until)
                    pre.append(frame)
                    # Speech segments, for plain "Jarvis" (the ready-made model is trained on "hey jarvis" and scored
                    # plain "Jarvis" anywhere from 0.02 to 1.00 across voices; 2026-11-20).
                    if prob >= (VAD_STAY if seg else VAD_START):
                        if not seg:
                            seg_after_quiet = quiet_run >= SEG_END_FRAMES  # a separate utterance, not mid-conversation
                        seg = seg + [frame] if seg else list(pre)
                        seg_quiet, seg_score, quiet_run = 0, max(seg_score, score), 0
                    else:
                        quiet_run += 1
                        if seg:
                            seg.append(frame)
                            seg_quiet += 1
                    if self._enroll is not None:
                        en = self._enroll
                        if now > en["until"]:
                            self._enroll = None
                            self.log("enrolment timed out", got=en["got"])
                            self.on_event("voice.enroll", {"done": True, "got": en["got"], "needed": en["needed"], "timeout": True})
                        elif seg and seg_quiet >= SEG_END_FRAMES:
                            speech_s = (len(seg) - SEG_END_FRAMES) * FRAME_S
                            if not talking and 0.3 <= speech_s <= 2.5:
                                self.personal.add_positive(np.concatenate(seg).astype(np.float32) / 32768.0, "enroll")
                                en["got"] += 1
                                self.log("enrolment call", got=en["got"], seconds=round(speech_s, 2))
                                done = en["got"] >= en["needed"]
                                self.on_event("voice.enroll", {"done": done, "got": en["got"], "needed": en["needed"]})
                                if done:
                                    self._enroll = None
                                    threading.Thread(target=self.train_personal, args=("enrolment",), daemon=True, name="jarvis-wake-train").start()
                            seg, seg_score, seg_quiet = [], 0.0, 0
                        elif seg and len(seg) >= SEG_MAX_FRAMES:
                            seg, seg_score, seg_quiet = [], 0.0, 0
                        continue
                    trigger = None
                    if self._ptt_start.is_set():
                        trigger = "push-to-talk"
                    elif self._listen_now.is_set():
                        trigger = "hotkey"
                    elif score >= (WAKE_WHILE_TALKING if talking else self.wake_threshold) and now >= cooldown_until:
                        trigger = "wake word"
                    elif keyword and now >= cooldown_until:
                        trigger = "keyword"  # "Jarvis" heard by the keyword spotter: at once, no Whisper check
                    elif personal >= self.personal.threshold and not talking and now >= cooldown_until:
                        trigger = "personal"  # the owner's own "Jarvis", by the model trained on their voice
                        self.log("personal", score=round(personal, 3), threshold=round(self.personal.threshold, 3))
                    elif self.state == "following" and not talking:
                        # conversation mode: the user just keeps talking - no wake word needed
                        heard_run = heard_run + 1 if prob >= FOLLOW_START else 0
                        if heard_run >= 2:
                            trigger = "follow-up"
                    if not trigger and spot is not None and seg and (seg_quiet >= SEG_END_FRAMES or len(seg) >= SEG_MAX_FRAMES):
                        # speech that woke nothing: logged (length, best "hey jarvis" score) to see what a missed call was
                        speech_s = (len(seg) - SEG_END_FRAMES) * FRAME_S
                        if self.state == "waiting" and 3 <= len(seg) - SEG_END_FRAMES <= SEG_MAX_FRAMES:
                            st["speech_unanswered"] += 1
                            audio = np.concatenate(seg).astype(np.float32) / 32768.0
                            note = {"seconds": round(speech_s, 2), "hey_jarvis": round(float(seg_score), 2), "talking": talking,
                                    "after_quiet": seg_after_quiet, "behind_s": st["behind_s"], "level": round(float(np.sqrt(np.mean(audio ** 2))) * 32768)}
                            # every separate utterance gets the check: short ones whole, longer ones by their start
                            seg_personal = max(list(recent_personal)[-len(seg):], default=0.0)  # the peak over the segment
                            # Every separate utterance gets the check while the checker is free. One the owner's voice model
                            # half-recognised is checked even right after other speech (TV, family) and jumps the queue:
                            # those were the calls lost while a slower check was still running.
                            likely = seg_personal >= PERSONAL_CANDIDATE
                            second = not talking and now >= cooldown_until and (likely or (seg_after_quiet and self._second.empty()))
                            stem = self._keep_wake_sample(audio, {**note, "personal": round(seg_personal, 3)}) if speech_s <= 3.0 else None
                            if second:
                                if likely and self._second.full():
                                    with contextlib.suppress(queue.Empty):
                                        self._second.get_nowait()  # drop the waiting ordinary segment for this likely call
                                with contextlib.suppress(queue.Full):
                                    self._second.put_nowait((audio, stem, seg_personal))
                            self.log("speech", second_chance=second, personal=round(seg_personal, 3), **note)
                        seg, seg_score, seg_quiet = [], 0.0, 0  # the spotter listens for "Jarvis"; no Whisper check per segment
                    if not trigger and seg and (seg_quiet >= SEG_END_FRAMES or len(seg) >= SEG_MAX_FRAMES):
                        candidate, cand_score = seg, seg_score
                        seg, seg_score, seg_quiet = [], 0.0, 0
                        speech_len = len(candidate) - seg_quiet_at_end(candidate, SEG_END_FRAMES)
                        worth = cand_score >= WAKE_PREFILTER or (seg_after_quiet and speech_len >= MIN_WAKE_FRAMES and now >= next_verify)
                        if worth and not talking and now >= cooldown_until and len(candidate) < SEG_MAX_FRAMES:
                            next_verify = time.time() + VERIFY_GAP
                            found = self._verify_wake(np.concatenate(candidate).astype(np.float32) / 32768.0)
                            if found is not None:
                                text, info = found
                                if text:  # "Jarvis, what time is it?" in one breath: that is the request - act on it now
                                    self._trigger = "jarvis"
                                    self._follow_until = 0.0
                                    lang = info.pop("language", "en")
                                    self._add_owner(info, np.concatenate(candidate).astype(np.float32) / 32768.0)
                                    self._last_lang = lang
                                    self.on_event("voice.wake", {"trigger": "jarvis", "direct": True})
                                    self.last = {"heard": text, "language": lang, "at": time.time(), **info}
                                    self.on_utterance(text, lang, info)
                                    while not self._frames.empty():
                                        self._frames.get_nowait()
                                    cooldown_until = time.time() + 1.5
                                    pre.clear()
                                    if self.state == "following" and not self._follow_until:
                                        self._set("waiting")
                                    continue
                                trigger = "jarvis"  # just "Jarvis": chime, then listen for the request
                    late, self._late = self._late, None
                    if not trigger and late is not None and not talking and now >= cooldown_until:
                        text, info = late
                        lang = info.pop("language", "en")
                        if text:  # "Jarvis, <request>" found by the second chance: that is the request
                            self._trigger = "jarvis"
                            self._last_lang = lang
                            self.on_event("voice.wake", {"trigger": "second chance", "direct": True})
                            self.log("wake", trigger="second chance", direct=True)
                            self.last = {"heard": text, "language": lang, "at": time.time(), **info}
                            self.on_utterance(text, lang, info)
                            cooldown_until = time.time() + 1.5
                            continue
                        trigger = "jarvis"  # just "Jarvis": chime, then listen
                    if self.state == "following" and now > self._follow_until:
                        self._end_follow_up()
                    if trigger:
                        self._listen_now.clear()
                        self._ptt_start.clear()
                        self._follow_until = 0.0
                        wake.reset()
                        if spot is not None:
                            spotter.reset_stream(spot)
                        endpoint.reset()
                        # follow-ups and "yes"/"no" are short; requests after the wake word get room for a thinking pause
                        endpoint.min_speech = 0.15 if trigger == "follow-up" else 0.35
                        endpoint.end_silence = (SPEECH_END_VAD if vad else 0.7) + (0.0 if trigger == "follow-up" else 0.25)
                        speaking = trigger == "follow-up"
                        if trigger == "follow-up":
                            recording = list(pre)
                            endpoint.feed_speech(True)
                            endpoint.feed_speech(True)  # already talking: the two frames that started it
                        else:
                            # "hey jarvis what time..." in one go: keep what was already said (the wake phrase is
                            # removed from the text later), but count speech afresh from here
                            recording = list(seg) if trigger in ("wake word", "keyword", "personal") and seg else []
                            if trigger == "push-to-talk":
                                recording = [] if talking else list(pre)  # the first syllable beats the key press
                                self._ptt_held = self._ptt_tail = 0
                            if vad:
                                vad.reset_states()
                        pre.clear()
                        seg, seg_score, seg_quiet, heard_run = [], 0.0, 0, 0
                        skip = CHIME_FRAMES if trigger in ("wake word", "hotkey", "jarvis", "keyword", "personal") else 0  # the chime is not speech
                        self._trigger = trigger
                        self.log("wake", trigger=trigger, hey_jarvis=round(float(score), 2), behind_s=st["behind_s"])
                        self._set("recording", trigger=trigger, score=round(float(score), 2))
                        self.on_event("voice.wake", {"trigger": trigger})
                    continue
                if self.state == "recording":
                    recording.append(frame)  # everything is kept; the chime only pauses the end-of-speech count
                    if self._trigger == "push-to-talk":
                        if self._ptt_active.is_set():
                            self._ptt_held += 1
                            continue  # a deliberate pause is not the end: keep recording until the key is released
                        self._ptt_tail += 1
                        if self._ptt_tail < PTT_TAIL_FRAMES:
                            continue  # the last word is often still being said as the key comes up
                        if self._ptt_held >= 5:  # 0.4 s: less is a slip of the finger
                            self._set("transcribing")
                            audio = np.concatenate(recording).astype(np.float32) / 32768.0
                            self._transcribe(audio)
                            while not self._frames.empty():
                                self._frames.get_nowait()
                            wake.reset()
                            cooldown_until = time.time() + 1.5
                            if self.state == "transcribing":
                                self._set("following" if time.time() < self._follow_until else "waiting")
                        else:
                            self._set("waiting", note="nothing said")
                        continue
                    if skip:
                        skip -= 1
                        continue
                    if vad:
                        prob = vad.predict(frame, frame_size=640)
                        speaking = prob >= (VAD_STAY if speaking else VAD_START)  # hysteresis: no flicker inside words
                        verdict = endpoint.feed_speech(speaking)
                    else:
                        verdict = endpoint.feed(rms)
                    if verdict == "timeout":
                        self.log("nothing said", trigger=self._trigger)
                        self.last = {"heard": "", "note": "nothing said", "at": time.time()}
                        self._set("waiting", note="nothing said")
                        cooldown_until = time.time() + 1.0
                    elif verdict == "done":
                        self._set("transcribing")
                        audio = np.concatenate(recording).astype(np.float32) / 32768.0
                        self._transcribe(audio)
                        while not self._frames.empty():  # audio that arrived while transcribing: stale
                            self._frames.get_nowait()
                        wake.reset()
                        cooldown_until = time.time() + 1.5
                        if self.state == "transcribing":
                            self._set("following" if time.time() < self._follow_until else "waiting")
        except MemoryError as e:
            # Native wake-word / audio allocations can fail under system-wide memory pressure.
            # Do not let the daemon thread disappear silently: stop the mic cleanly and expose
            # an actionable error so push-to-talk / browser input remain available.
            self.error = "local wake listener ran out of memory; trying again shortly - closing memory-heavy apps helps"
            with contextlib.suppress(Exception):
                self.log("listener memory exhausted", error=f"{type(e).__name__}: {e}")
            self._set("error", error=self.error)
        finally:
            if stream is not None:
                stream.stop()
                stream.close()

    def transcribe(self, audio, language: str | None = None, prior: str | None = None) -> tuple[str, str, dict]:
        """(text, language, info) for float32 mono 16 kHz audio. Blocks until the speech model is loaded. `language`
        forces the language (no check); `prior` (the conversation's language) only breaks a near-tie of the check."""
        self._whisper_ready.wait()
        with self._model_lock:
            return self._transcribe_locked(audio, language, prior)

    def _transcribe_locked(self, audio, language: str | None = None, prior: str | None = None) -> tuple[str, str, dict]:
        if self._whisper is None:
            raise RuntimeError(self.error or "speech model not loaded")
        t0 = time.time()
        opts = {"beam_size": 1, "vad_filter": True, "condition_on_previous_text": False, "without_timestamps": True}
        # 1. English or Tamil - never anything else. Left to choose freely, the model heard accented English through a
        #    laptop mic as Malay or Indonesian and wrote gibberish (29% word errors on 28 test clips; 28/28 + 12/12 right
        #    when only English and Tamil are allowed).
        ta_share = 0.0
        english = {"initial_prompt": VOCABULARY, "beam_size": ENGLISH_BEAM}
        guess = None  # most requests are English: write it while the language is checked (wasted when it is Tamil)
        if language not in self.languages and self.english_size and self._english is not None and getattr(self, "_last_lang", "") != "ta":
            guess = self._pool.submit(lambda m=self._english: list(m.transcribe(audio, language="en", **{**opts, **english})[0]))
        if language in self.languages:
            detected, probability, lang = language, 1.0, language  # saves a model pass (~1-2 s on the busy laptop)
        else:
            detected, probability, all_probs = self._whisper.detect_language(audio)
            probs = dict(all_probs or [])
            lang = pick_language(detected, probs, self.languages)
            ta_share = probs.get("ta", 0.0) / max(1e-9, probs.get("ta", 0.0) + probs.get("en", 0.0))
            if prior in self.languages and {"en", "ta"} <= set(self.languages) and abs(ta_share - 0.5) < TIE:
                lang = prior  # too close to call: the user most likely kept the conversation's language
        detect_s = time.time() - t0
        # 2. English: English-only Whisper with JARVIS vocabulary and beam search. Tamil: Shruti's tiny
        #    Tamil-English model, with the installed Tamil Whisper model retained as a failure fallback.
        shruti_result = None
        shruti_attempted = False
        # Whisper sometimes labels accented English or Tamil-English speech as unrelated languages (te, id, pt, ...).
        # When its decision is unsupported or weak, let the tiny bilingual model adjudicate before choosing a decoder.
        if self.shruti_source and (detected not in self.languages or probability < SHRUTI_ROUTE_BELOW):
            shruti_attempted = True
            try:
                candidate = self._shruti_model().transcribe(audio)
                candidate_text = str(candidate.get("text", "")).strip()
                candidate_lang = candidate.get("language")
                candidate_has_tamil = bool(re.search(r"[\u0B80-\u0BFF]", candidate_text))
                if not candidate_text or is_noise(candidate_text, 0.0, 0.0):
                    raise ValueError("Shruti returned an empty or noisy transcript")
                if candidate_has_tamil:
                    lang, shruti_result = "ta", candidate
                elif candidate_lang == "en":
                    lang = "en"  # use the stronger English-only decoder for English-only speech
                else:
                    raise ValueError("Shruti did not produce a usable Tamil or English result")
            except Exception as exc:  # noqa: BLE001 - preserve the existing recogniser as fallback
                self.log("Shruti language recheck fallback", error=f"{type(exc).__name__}: {exc}")
        if shruti_result is not None:
            model, model_used, extra = None, "shruti-tamil", {}
            text = str(shruti_result.get("text", "")).strip()
            segments = []
            no_speech, logprob = 0.0, 0.0  # Shruti does not expose Whisper-style confidence values
        elif lang == "en" and self.english_size:
            model, model_used, extra = self._english_model(), self.english_size, english
        elif lang == "ta" and self.shruti_source and not shruti_attempted:
            model, model_used, extra = None, "shruti-tamil", {}
            try:
                shruti_result = self._shruti_model().transcribe(audio)
                text = str(shruti_result.get("text", "")).strip()
                shruti_lang = shruti_result.get("language")
                has_tamil_script = bool(re.search(r"[\u0B80-\u0BFF]", text))
                if not text or is_noise(text, 0.0, 0.0) or (shruti_lang == "ta" and not has_tamil_script):
                    raise ValueError("Shruti returned an empty, noisy, or non-Tamil transcript")
                if shruti_lang == "en" and not has_tamil_script:
                    lang = "en"
                segments = []
                no_speech, logprob = 0.0, 0.0  # Shruti does not expose Whisper-style confidence values
            except Exception as exc:  # noqa: BLE001 - keep the existing Tamil recogniser as a safe fallback
                self.log("Shruti Tamil fallback", error=f"{type(exc).__name__}: {exc}")
                shruti_result = None
                model, model_used, extra = self._tamil_model(), self.tamil_name, {}
        elif lang == "ta" and self.shruti_source:
            model, model_used, extra = self._tamil_model(), self.tamil_name, {}
        elif lang == "ta" and self.tamil_trained:
            model, model_used, extra = self._tamil_model(), self.tamil_name, {}
        elif lang not in FAST_TEXT_LANGUAGES and self.model_size != self.fast_size:
            model, model_used, extra = self._accurate_model(), self.model_size, {}
        else:
            model, model_used, extra = self._whisper, self.fast_size, ({"initial_prompt": VOCABULARY} if lang == "en" else {})
        if shruti_result is None:
            if guess is not None and lang == "en" and model_used == self.english_size:
                segments = guess.result()
            else:
                segments = list(model.transcribe(audio, language=lang, **{**opts, **extra})[0])
            text = " ".join(s.text.strip() for s in segments)
            no_speech = max((s.no_speech_prob for s in segments), default=1.0)
            logprob = min((s.avg_logprob for s in segments), default=-9.0)
        if (lang == "en" and logprob < RETRY_BELOW and ta_share >= TA_SECOND_OPINION and "ta" in self.languages and self.ta_sure() is not None
                and (self.tamil_trained or self.model_size != self.fast_size) and not is_noise(text, no_speech, logprob)):
            # unsure English, and the language check was not sure it was English either: it may have been Tamil (the
            # bigger model would otherwise translate it: "இப்போது நேரம் என்ன?" came back as "What is time now?")
            alt = list(self._tamil_model().transcribe(audio, language="ta", **opts)[0])
            alt_lp = min((x.avg_logprob for x in alt), default=-9.0)
            if alt and alt_lp >= self.ta_sure() and alt_lp > logprob + RETRY_MARGIN:
                segments, logprob, model_used, lang = alt, alt_lp, self.tamil_name, "ta"
                text = " ".join(x.text.strip() for x in alt)
                no_speech = max((x.no_speech_prob for x in alt), default=1.0)
        if lang == "en" and logprob < RETRY_BELOW and self.model_size not in (self.english_size, self.fast_size):
            # unsure: the bigger model hears some of these right ("What is the weather right now?"), others worse -
            # keep whichever is more confident
            alt = list(self._accurate_model().transcribe(audio, language="en", **opts, initial_prompt=VOCABULARY)[0])
            alt_lp = min((x.avg_logprob for x in alt), default=-9.0)
            if alt and alt_lp > logprob + RETRY_MARGIN:  # clearly more confident only ("Follow me" -> "Ah, mama" was not)
                segments, logprob, model_used = alt, alt_lp, self.model_size
                text = " ".join(x.text.strip() for x in alt)
                no_speech = max((x.no_speech_prob for x in alt), default=1.0)
        if lang == "ta" and logprob < self.ta_unclear_below() and self.english_size and not is_noise(text, no_speech, logprob):
            # unsure Tamil: it may have been English the language check got wrong (accented, noisy) - ask the English model
            alt = list(self._english_model().transcribe(audio, language="en", **opts, initial_prompt=VOCABULARY)[0])
            alt_lp = min((x.avg_logprob for x in alt), default=-9.0)
            if alt and alt_lp >= ENGLISH_SURE:
                segments, logprob, model_used, lang = alt, alt_lp, self.english_size, "en"
                text = " ".join(x.text.strip() for x in alt)
                no_speech = max((x.no_speech_prob for x in alt), default=1.0)
        info_out = {"seconds": round(time.time() - t0, 1), "audio_seconds": round(len(audio) / RATE, 1), "detected": detected,
                    "probability": round(probability, 2), "no_speech": round(no_speech, 2), "logprob": round(logprob, 2),
                    "model": model_used, "fast_seconds": round(detect_s, 1)}
        if shruti_attempted:
            info_out["language_recheck"] = "shruti-tamil"
        if shruti_result is not None and shruti_result.get("decode_tps") is not None:
            info_out["decode_tps"] = round(float(shruti_result["decode_tps"]), 1)
        if is_noise(text, no_speech, logprob):
            return "", lang, info_out
        if logprob < (UNCLEAR_BELOW if lang == "en" else self.ta_unclear_below()):
            info_out["unclear"] = text  # what it thought it heard, for the log - not acted on
            return "", lang, info_out
        return clean_transcript(text), lang, info_out

    def _keep_sample(self, audio, text: str, lang: str, info: dict) -> None:
        """Keep the last utterances (audio + what was heard) in <data>/voice-samples, on this computer only, so
        recognition can be measured on the user's real voice. The voice setting keep_samples=false turns it off."""
        if not self.keep_samples:
            return
        try:
            import wave

            import numpy as np

            folder = self.models_dir.parent / "voice-samples"
            folder.mkdir(parents=True, exist_ok=True)
            stem = folder / time.strftime(f"%Y%m%d-%H%M%S-{lang}")
            with wave.open(str(stem) + ".wav", "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
            (stem.with_suffix(".txt")).write_text(f"{text}\n{info}\n", encoding="utf-8")
            for old in sorted(folder.glob("*.wav"))[:-KEEP_SAMPLES]:
                old.unlink(missing_ok=True)
                old.with_suffix(".txt").unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 - keeping a sample must never break listening
            pass

    def _transcribe(self, audio) -> None:
        try:
            # The language is checked on every request (~0.3-1 s). Skipping it for English follow-ups made the
            # English model write nonsense for the owner's Tamil ("Monday, look at this" for உனக்கு மண்டையில்
            # பிரச்சனையா; 2026-11-20). The conversation's language only breaks a near-tie.
            prior = self._last_lang if self._trigger == "follow-up" else None
            text, lang, info = self.transcribe(audio, prior=prior) if prior else self.transcribe(audio)
            if text and lang == "ta" and self._trigger in ("keyword", "wake word", "personal") and text == strip_tamil_wake(text):
                text = TA_WAKE_LOOSE.sub("", text, count=1).strip() if re.match(r"^\W*(?:[ஜJj]|ஸ்?பை)", text) else text
            if text:
                self._last_lang = lang
        except Exception as e:  # noqa: BLE001
            self.error = f"transcription failed: {e}"
            self.on_event("voice.state", {"state": "error", "error": self.error})
            return
        self.last = {"heard": text, "language": lang, "at": time.time(), **info}
        self.log("heard", text=text[:120], language=lang, unclear=info.get("unclear", "")[:80], seconds=info.get("seconds"),
                 audio_seconds=info.get("audio_seconds"), model=info.get("model"), logprob=info.get("logprob"))
        self._keep_sample(audio, text, lang, info)
        if text and info["seconds"] > STALE_AFTER:  # the user has long moved on: say so instead of acting on it
            self.last["note"] = f"too slow ({info['seconds']:.0f} s) - not acted on"
            self.on_event("voice.slow", {"text": text, "seconds": info["seconds"], "language": lang})
            return
        if not text:
            if info.get("unclear"):
                self.last["note"] = f"unclear (heard {info['unclear'][:40]!r}) - asked to repeat"
                self.on_event("voice.unclear", {"guess": info["unclear"], "logprob": info.get("logprob"), "language": self.reply_language(lang, info)})
            self.on_event("voice.state", {"state": "waiting", "note": "didn't catch that"})
            return
        self._add_owner(info, audio)
        self.on_utterance(text, lang, info)


FOLLOW_UP_SECONDS = 5.0  # after a spoken reply, how long the next request is taken without the wake word
CONVERSATION_ENDS = re.compile(r"^(?:thanks?|thank you|that'?s all|that is all|never ?mind|stop|bye|goodbye|cancel|ok(?:ay)? thanks?)"
                               r"(?: (?:jarvis|sp[iy]d(?:e*y+|ie|ee|i)))?[.!]*$"
                               # Tamil: thanks, enough, stop, that's all, leave it, bye, okay thanks
                               r"|^(?:சரி\s*)?(?:ரொம்ப\s*)?(?:நன்றி|தேங்க்ஸ்|போதும்|நிறுத்து\S*|அவ்வளவு\s*தான்|அவ்வளவுதான்|விடு|பரவாயில்லை|பை|டாட்டா|போயிட்டு\s*வா)"
                               r"(?:\s*(?:ஜார்விஸ்|ஸ்பைடி|(?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))))?[.!]*$", re.I)
# Said when an answer has not started HOLD_ON_AFTER s after a spoken request (it was heard; the model is thinking)
HOLD_ON_AFTER = 3.0
REPEAT = re.compile(r"^\W*(?:(?:jarvis|sp[iy]d(?:e*y+|ie|ee|i))\W+)?(?:(?:can you )?(?:say|repeat) (?:that|it)(?: again)?|what did you (?:just )?say|come again|pardon)(?: please)?\W*$", re.I)
HOLD_ON = {"en": "One moment.", "ta": "ஒரு நிமிஷம்."}
STILL_WORKING = {"en": "I'm still working on that. I'll show the answer on screen.",
                 "ta": "இன்னும் செஞ்சுட்டு இருக்கேன். பதில் ஸ்க்ரீன்ல காட்டுறேன்."}
# Said when a long task is done that JARVIS stopped waiting for aloud: (ready, needs approval)
READY = {"en": ("That's ready. It's on screen.", "I need your approval for that. It's on screen."),
         "ta": ("அது ரெடி. ஸ்க்ரீன்ல பாருங்க.", "அதுக்கு உங்க அனுமதி வேணும். ஸ்க்ரீன்ல பாருங்க.")}
# What JARVIS says when it could not make out the request / was too slow to hear it, by language
SORRY = {"en": ("Sorry, I didn't catch that. Please say it again.", "Sorry, I was too slow to catch that. Please say it again."),
         "ta": ("மன்னிச்சுக்கோங்க, சரியா கேட்கல. திரும்ப சொல்லுங்க.", "மன்னிச்சுக்கோங்க, கேட்க லேட் ஆயிடுச்சு. திரும்ப சொல்லுங்க.")}


def is_echo(heard: str, recent: list, within: float = 60.0) -> bool:
    """Is `heard` JARVIS's own words (said in the last `within` s) coming back through the microphone?"""
    import difflib

    def words(t: str) -> str:
        return " ".join(re.findall(r"\w+", t.lower()))
    h = words(heard)
    if len(h.split()) < 3:
        return False  # "yes", "okay": too short to tell, and the user says them too
    now = time.time()
    said = [words(s) for at, s in recent if now - at <= within]
    # one sentence, or a stretch across two (the microphone does not stop at JARVIS's sentence ends)
    for s in said + [f"{a} {b}" for a, b in zip(said, said[1:])]:
        if s and (h in s or difflib.SequenceMatcher(None, h, s).ratio() >= 0.75):
            return True
    return False


# -- connection to JARVIS -----------------------------------------------------------------------------------------------
class VoiceService:
    """Owns the listener and the speaker and turns what is heard into chat turns. Lives on the server's event loop; the
    listener's and speaker's callbacks arrive on their own threads and are handed over with call_soon_threadsafe."""

    CONVERSATION_IDLE = 10 * 60  # a new spoken request after 10 quiet minutes starts a new conversation
    RESPONSE_TIMEOUT = 30.0  # then stop waiting aloud: the work goes on and a late reply is shown, never spoken

    def __init__(self, app, speaker=None):
        self.app = app
        self.hands = Hands(app)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.listener: LocalListener | None = None
        self.conversation: str | None = None
        self.last_used = 0.0
        self._tasks: set = set()
        self.last_reply = ""  # for "say that again"
        self._late: dict[str, asyncio.Task] = {}  # long tasks still working, by conversation
        self._tasks_lock = threading.Lock()  # listener and event-loop threads both add/remove voice futures
        self._asked = False  # the open answer window follows a question we asked unprompted
        self._follow_pending = False
        self._hushed: set[str] = set()  # conversations whose current reply the owner paused (stop_speaking)
        self.speaker = speaker  # made in start(): only the desktop app speaks out loud (never tests or the bare server)

    def enabled(self) -> bool:
        """On unless the user switched the voice engine to the browser's recogniser."""
        return self.app.db.get_setting("voice", {}).get("engine", "local") == "local"

    def available(self) -> str:
        """Empty when local listening can run, else why not."""
        missing = LocalListener.missing()
        return f"not installed: pip install {missing}" if missing else ""

    def status(self) -> dict:
        base = {"enabled": self.enabled(), "unavailable": self.available(), "running": bool(self.listener and self.listener.running()),
                "voices": self.speaker.voices() if self.speaker else {}}
        if self.listener:
            base.update(self.listener.status())
        return base

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> bool:
        self.loop = loop or self.loop or asyncio.get_running_loop()
        if not self.enabled() or self.available():
            return False
        if self.speaker is None:
            from .speak import Speaker

            self.speaker = Speaker(self._speaking, self.engines()) if Speaker.supported() else None
            if self.speaker and self.speaker.engines and self.speaker.engines[0].name != "windows":
                first = self.speaker.engines[0]  # load the neural voice now, not on the first reply (~2 s)
                threading.Thread(target=lambda: first.wav("Ready.", "en", 1.0), daemon=True, name="jarvis-voice-warm").start()
        if self.listener is None:
            s = self.app.settings
            self.listener = LocalListener(s.data_dir / "models", self._event, self._utterance, model_size=s.stt_local_model, fast_size=s.stt_fast_model,
                                          english_size=s.stt_english_model, tamil_model=s.stt_tamil_model)
            self.listener.keep_samples = self.app.db.get_setting("voice", {}).get("keep_samples", True)
            self.listener.wake_on = self.app.db.get_setting("voice", {}).get("wake_on_start", True)
        self.listener.start()
        return True

    def engines(self) -> list:
        """Voices for spoken replies: the user's choice (voice setting local_tts, else JARVIS_LOCAL_TTS), then Windows'."""
        from .speak import make_engines

        s = self.app.settings
        voice = self.app.db.get_setting("voice", {})
        return make_engines(voice.get("local_tts") or s.local_tts, s.data_dir / "models", s.piper_voice, s.kokoro_voice,
                            voice.get("tamil_voice") or "female")

    def set_engine(self) -> None:
        if self.speaker:
            self.speaker.stop()
            self.speaker.engines = self.engines()

    def stop(self) -> None:
        if self.speaker:
            self.speaker.stop()
        if self.listener:
            self.listener.stop()

    def stop_speaking(self) -> bool:
        """The icon's pause button: stop talking now and keep the rest of the current reply silent (the answer itself
        still arrives as text). The JARVIS window is told to stop its own speech too (`voice.stop`).
        Returns True when something was being said."""
        talking = bool(self.speaker and (self.speaker.speaking or not self.speaker.idle()))
        self.hands.until = 0.0  # stop, pause and Esc Esc end dictation too: nothing said afterwards gets typed
        self.hands.hide_numbers()
        if self.conversation:
            self._hushed.add(self.conversation)
        self._follow_pending = False
        if self.speaker:
            self.speaker.stop()
        self.app.bus.emit("voice.stop")
        from .tools import desktop

        desktop.halt()  # the stop button stops actions as well as speech
        return talking

    def stop_all(self) -> None:
        """Stop talking, typing and every answer being worked out."""
        self.stop_speaking()
        for cid in list(self.app._chat_tasks):
            self.app.cancel(cid)

    def _leave_running(self, turn: asyncio.Task, cid: str, lang: str) -> None:
        """Let a long task finish in the background."""
        self._late[cid] = turn
        if self.conversation == cid:
            self.conversation = None  # the next request must not cancel this one

        def done(t: asyncio.Task) -> None:
            self._late.pop(cid, None)
            if t.cancelled():
                return
            if t.exception():
                if self.listener:
                    self.listener.log("long task failed", error=str(t.exception())[:200])
                return
            asks = bool(t.result().get("pending_approvals"))
            if asks and not self.conversation:
                self.conversation, self.last_used = cid, time.time()  # so that a spoken "yes" reaches it
            self.say_aloud(READY.get(lang, READY["en"])[asks])

        turn.add_done_callback(done)

    def listen_now(self) -> bool:
        if not (self.listener and self.listener.running()):
            return False
        if self.speaker:
            self.speaker.stop()
            self.speaker.chime()
        self.listener.listen_now()
        return True

    def push_to_talk_start(self) -> bool:
        if not (self.listener and self.listener.running()):
            return False
        if self.speaker:
            self.speaker.stop()
        self.listener.push_to_talk_start()
        return True

    def push_to_talk_stop(self) -> None:
        if self.listener:
            self.listener.push_to_talk_stop()

    def enroll(self, lang: str = "en") -> str:
        """"Learn my voice": record the owner saying "Jarvis" ENROLL_CALLS times, then train their wake model. Returns
        what to say (the instructions), or why it cannot start."""
        if not (self.listener and self.listener.running()):
            return ("குரல் கேட்கும் பகுதி இப்போ ஓடல." if lang == "ta" else "My listening isn't running right now, so I can't learn your voice.")
        self._enroll_lang = lang
        if self.speaker:
            self.speaker.stop()
        self.listener.start_enrollment(ENROLL_CALLS)
        if lang == "ta":
            text = f"சரி, உங்க குரலைக் கத்துக்கறேன். ஒவ்வொரு பீப் சத்தத்துக்கும் அப்புறம் \"ஸ்பைடி\"னு சொல்லுங்க - {ENROLL_CALLS} தடவை."
        else:
            text = f"Okay, let's learn your voice. Say \"Spideyy\" the way you normally call me, {ENROLL_CALLS} times - once after each beep."
        if self.speaker and not self.speaker.say(text):  # said here, typed or spoken; the first beep follows (_speaking)
            self._speaking(False)
        return text

    def _enroll_event(self, data: dict) -> None:
        ta = getattr(self, "_enroll_lang", "en") == "ta"
        if data.get("timeout"):
            self.speaker.say("நேரம் ஆயிடுச்சு. அப்புறம் திரும்ப முயற்சி பண்ணலாம்." if ta else
                             f"Let's stop there - I got {data['got']} of {data['needed']}. Say 'learn my voice' to try again.")
        elif data.get("done"):
            self.speaker.say("நன்றி! இப்போ கத்துக்கிட்டு இருக்கேன், ஒரு நிமிஷம்." if ta else "Thanks! Learning your voice now - this takes about a minute.")
        else:
            if data["got"] == data["needed"] // 2:
                self.speaker.say("பாதி முடிஞ்சுது." if ta else "Halfway.")
            self.speaker.chime()  # the beep: say it again

    def _personal_event(self, data: dict) -> None:
        ta = getattr(self, "_enroll_lang", "en") == "ta"
        if data.get("reason") != "enrolment":
            return  # quiet retraining from new calls
        if data.get("error"):
            self.speaker.say("மன்னிச்சுக்கோங்க, கத்துக்க முடியல." if ta else f"Sorry, I couldn't learn your voice: {data['error']}")
        else:
            self.speaker.say("முடிஞ்சுது! இனிமே உங்க \"ஸ்பைடி\" உடனே கேட்கும்." if ta else
                             "Done. I've learned your voice - say Spideyy any time.")

    # called on the listener / speaker threads
    def _event(self, type_: str, data: dict) -> None:
        if type_ == "voice.wake":
            self._follow_pending = False
            if data.get("trigger") != "follow-up":
                self._asked = False  # called on purpose: whatever is said is a request
            # Barge-in must cancel the response coroutine as well as silence its current audio. Otherwise its
            # streaming follower can enqueue another sentence immediately after stop() (especially with the UI closed).
            with self._tasks_lock:
                active = tuple(self._tasks)
            if any(not task.done() for task in active):
                from .tools import desktop

                desktop.halt()  # cancelling the turn does not stop a tool already typing in another thread
            for task in active:
                if not task.done():
                    task.cancel()  # concurrent.futures.Future.cancel is safe from the listener thread
            if self.speaker:
                self.speaker.stop()  # drop queued/playing audio before listening to the new request
                if data.get("trigger") != "follow-up" and not data.get("direct"):
                    self.speaker.chime()  # ...and let the user hear that it is listening (a follow-up is already talking)
        if type_ == "voice.enroll" and self.speaker:
            self._enroll_event(data)
        if type_ == "voice.personal" and self.speaker:
            self._personal_event(data)
        if type_ == "voice.unclear" and self._asked:
            self._asked = False  # background speech after our own question: no apology, no second window
        elif type_ in ("voice.unclear", "voice.slow") and self.speaker:
            lang = data.get("language") if self.speaker.can_speak(data.get("language") or "") else "en"
            unclear, slow = SORRY.get(lang, SORRY["en"])
            if type_ == "voice.unclear":
                self._follow_pending = True  # after the apology, listen again - no wake word needed to repeat it
            self.speaker.say(unclear if type_ == "voice.unclear" else slow)
        if type_ == "voice.state" and data.get("state") == "waiting" and self.hands.dictating() and self.listener:
            # a cough or silence must not close the microphone while dictation is on (the next "Jarvis, ..." was typed)
            self.listener.follow_up(self.hands.until - time.time())
        if self.loop and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(lambda: self.app.bus.emit(type_, **data))

    def _speaking(self, on: bool) -> None:
        if self.listener:
            self.listener.set_talking(on)
            en = getattr(self.listener, "_enroll", None)
            if not on and en is not None and not en.get("beeped") and self.speaker:
                en["beeped"] = True  # the instructions have been said: the first beep - say "Jarvis" now
                en["until"] = time.time() + ENROLL_TIMEOUT
                self.speaker.chime()
        if not on and self._follow_pending and self.listener:  # the whole reply has been said: listen for the next thing
            self._follow_pending = False
            self.listener.follow_up(DICTATION_IDLE if self.hands.dictating() else self.hands.numbers_left() or FOLLOW_UP_SECONDS)
        if self.loop and not self.loop.is_closed():
            def report():
                if on:
                    self.app.bus.set_state("speaking")
                elif self.app.bus.assistant_state == "speaking":
                    self.app.bus.set_state("idle")
            self.loop.call_soon_threadsafe(report)

    def _utterance(self, text: str, lang: str, info: dict) -> None:
        if self.speaker and is_echo(text, getattr(self.speaker, "recent", [])):
            # the microphone heard JARVIS's own reply (speakers, no headset): never act on it
            if self.listener:
                self.listener.last["note"] = "my own voice - ignored"
            self._event("voice.state", {"state": "waiting", "note": "ignored my own voice"})
            return
        if self.loop and not self.loop.is_closed():
            fut = asyncio.run_coroutine_threadsafe(self.handle(text, lang, info), self.loop)
            with self._tasks_lock:
                self._tasks.add(fut)
            fut.add_done_callback(self._discard_task)

    def _discard_task(self, task) -> None:
        with self._tasks_lock:
            self._tasks.discard(task)

    def say_aloud(self, text: str, alert: bool = False) -> bool:
        """Announce something unprompted (a timer, an alarm, a reminder). True when this server said it."""
        from .speak import language_of_text

        if not self.speaks(language_of_text(text)):
            return False
        # Proactive announcements (reminders, alarms, briefings, extension approvals) must never queue behind
        # an active conversation or another utterance: a delayed notification sounds like an unsolicited reply.
        with self._tasks_lock:
            active_turn = bool(self._tasks)
        # a timer or alarm is said even when busy: it is only fired once, so skipping it loses it
        if not alert:
            if active_turn or self.speaker.speaking or not self.speaker.idle():
                return False
            if self.listener and self.listener.state in ("recording", "transcribing"):
                return False  # don't talk over the owner while the microphone is capturing/transcribing
        if alert:
            self.speaker.chime()
        return self.speaker.say(text)

    def listen_for_answer(self) -> None:
        """After a question asked unprompted has been said, hear the answer without the wake word."""
        if self.speaker and not self.speaker.idle():
            self._follow_pending = self._asked = True

    def speaks(self, lang: str) -> bool:
        """True when this server will say the reply out loud (else the JARVIS window does, if it is open)."""
        voice = self.app.db.get_setting("voice", {})
        return bool(self.speaker and voice.get("speak_replies", True) and self.speaker.can_speak(lang))

    def _refuse_voice(self, text: str, info: dict) -> str:
        """Why this speech must not be acted on ("" = act). Voice setting owner_voice: "watch" (default: only log the
        score), "approvals" (only the owner's voice can say yes) or "always" (only the owner's voice does anything)."""
        from .app import AFFIRM, AFFIRM_ALL, STOP
        from .owner_voice import THRESHOLD

        mode = self.app.db.get_setting("voice", {}).get("owner_voice", "watch")
        if mode not in ("approvals", "always") or not info.get("voice_checked") or STOP.match(text):
            return ""  # no voiceprint yet, or "stop": anyone may stop it
        score = info.get("owner_score")
        if score is not None and score >= THRESHOLD:
            return ""
        if AFFIRM.match(text) or AFFIRM_ALL.match(text):
            return "I can't tell that was you. Say yes in a longer sentence, or approve it on screen."
        return "ignored" if mode == "always" else ""

    def _voice_match(self, info: dict) -> bool | None:
        """With the voice setting on and a voiceprint made: True / False (someone else) / None (too short to tell).
        Always True when the check is off."""
        from .owner_voice import THRESHOLD

        mode = self.app.db.get_setting("voice", {}).get("owner_voice", "watch")
        if mode not in ("approvals", "always") or not info.get("voice_checked"):
            return True
        score = info.get("owner_score")
        return None if score is None else score >= THRESHOLD

    async def handle(self, text: str, lang: str, info: dict | None = None) -> dict:
        """A spoken request (see _handle). When it was not recognised as the owner, nothing it leads to runs unasked."""
        from .tools.registry import UNVERIFIED_VOICE

        token = UNVERIFIED_VOICE.set(self._voice_match(info or {}) is not True)
        try:
            return await self._handle(text, lang, info)
        finally:
            UNVERIFIED_VOICE.reset(token)

    async def _handle(self, text: str, lang: str, info: dict | None = None) -> dict:
        """A spoken request: announce it (the window shows it), run it, and say the reply as it streams in."""
        from .app import AFFIRM, AFFIRM_ALL, STOP
        from .db import new_id
        from .speak import SentenceSplitter
        from .tools import desktop

        asked, self._asked = self._asked, False
        if asked and not self.app.care.is_answer(text):
            # we spoke first, so this may be anyone in the room: it must not start a request (and load the model)
            if self.listener:
                self.listener.log("not an answer", text=text[:80])
            return {"text": "", "ignored": True}
        refusal = self._refuse_voice(text, info or {})
        if refusal:
            if self.listener:
                self.listener.log("refused voice", text=text[:80], score=(info or {}).get("owner_score"))
            if refusal != "ignored" and self.speaker:
                self.speaker.say(refusal)
                self._follow_pending = True
            return {"text": refusal, "refused": True}
        if STOP.match(text):
            desktop.halt()
            self.app._voice_offer = None  # a "yes" after "stop" approves nothing
            self.stop_speaking()
            for cid in [self.conversation, *self._late]:
                if cid:
                    self.app.cancel(cid)
            if not self.app.db.query("SELECT 1 FROM approvals WHERE status='pending' AND conversation_id=?", (self.conversation or "",)):
                return {"text": "", "stopped": True}  # with something waiting, "stop" also denies it (the chat turn below)

        # spoken keys run without approval, so a voice that is clearly someone else's may not use them
        # sending (Enter) and dictation need the owner's voice to be recognised, not merely not ruled out
        match = self._voice_match(info or {})
        risky = self.hands._plain(text) in RISKY
        if (match is False or (match is None and risky)) and self.hands.wants(text):
            return {"text": "ignored", "refused": True}

        if REPEAT.match(text) and self.last_reply:
            if not (self.speaker and self.speaker.say(self.last_reply)):
                self.app.bus.emit("voice.say", conversation_id=self.conversation, text=self.last_reply)
            self._follow_pending = True
            return {"text": self.last_reply, "repeated": True}

        was_dictating = self.hands.dictating()
        try:
            done = await asyncio.to_thread(self.hands.act, text)  # dictation and plain keys never reach the model
        except Exception as e:  # noqa: BLE001 - say so; a silent failure looks like it typed
            done = f"I couldn't do that: {e}"
        if done is not None:
            on = self.hands.dictating()
            if done and self.speaker:
                self.speaker.say(done)
                self._follow_pending = True
            else:
                if self.speaker and on != was_dictating:
                    self.speaker.chime()  # dictation started or stopped
                if self.listener:
                    self.listener.follow_up(DICTATION_IDLE if on else self.hands.numbers_left() or FOLLOW_UP_SECONDS)
            return {"text": done, "hands": True}

        now = time.time()
        if not self.conversation or now - self.last_used > self.CONVERSATION_IDLE:
            self.conversation = new_id("c_")
        self.last_used = now
        cid = self.conversation
        self._hushed.discard(cid)  # an earlier stop must not silence this new request
        server_speaks = self.speaks(lang)
        self.app.bus.emit("voice.heard", conversation_id=cid, text=text, language=lang, server_speaks=server_speaks, **(info or {}))
        if not server_speaks:
            turn = asyncio.create_task(self.app.chat(text, cid, source="voice"))
            await asyncio.wait({turn}, timeout=self.RESPONSE_TIMEOUT)
            if turn.done():
                return turn.result()
            self._leave_running(turn, cid, lang)
            notice = STILL_WORKING.get(lang, STILL_WORKING["en"])
            self.app.bus.emit("voice.timeout", conversation_id=cid, seconds=self.RESPONSE_TIMEOUT,
                             text=notice, server_speaks=False)
            return {"text": notice, "timeout": True}
        self.speaker.rate = float(self.app.db.get_setting("voice", {}).get("rate", 1) or 1)
        events, streamed, split = self.app.bus.subscribe(), [], SentenceSplitter()

        async def follow():
            while True:
                e = await events.get()
                if e["type"] == "chat.delta" and e.get("conversation_id") == cid:
                    streamed.append(e.get("text", ""))
                    for sentence in split.feed(e.get("text", "")):
                        if cid not in self._hushed:  # the owner pressed pause: the rest of this reply stays silent
                            self.speaker.say(sentence)

        async def hold_on():
            # The local model can take a minute on the busy laptop (64 s on 2026-11-21): say at once that it was heard,
            # so silence is never the only answer.
            await asyncio.sleep(HOLD_ON_AFTER)
            if not streamed and cid not in self._hushed:
                self.speaker.say(HOLD_ON.get(lang, HOLD_ON["en"]))

        follower = asyncio.create_task(follow())
        holder = asyncio.create_task(hold_on())
        timed_out = False
        turn = asyncio.create_task(self.app.chat(text, cid, source="voice"))
        try:
            await asyncio.wait({turn}, timeout=self.RESPONSE_TIMEOUT)
            if turn.done() or streamed:  # an answer already being spoken is finished, not cut off
                result = await turn
            else:
                timed_out = True
                self._leave_running(turn, cid, lang)
                result = {"text": STILL_WORKING.get(lang, STILL_WORKING["en"]), "timeout": True}
        except asyncio.CancelledError:
            turn.cancel()
            raise
        finally:
            await asyncio.sleep(0)  # let the follower take the last deltas
            follower.cancel()
            holder.cancel()
            self.app.bus.unsubscribe(events)
        if timed_out:
            # Drop queued audio (the "one moment" line) before speaking the notice.
            self.speaker.stop()
            self.app.bus.emit("voice.timeout", conversation_id=cid, seconds=self.RESPONSE_TIMEOUT,
                             text=result["text"], server_speaks=True)
            self.speaker.say(result["text"])
            return result
        if result.get("enroll"):
            return result  # the instructions were already said by enroll(); the beeps follow
        if cid in self._hushed:  # paused: say nothing more and do not open the conversation window either
            self._hushed.discard(cid)
            return result
        so_far = "".join(streamed)
        final = result.get("text", "")
        self.last_reply = final or self.last_reply
        rest = split.rest() + (final[len(so_far):] if final.startswith(so_far) else ("" if so_far else final))
        if rest.strip() and not self.speaker.say(rest):
            self.app.bus.emit("voice.say", conversation_id=cid, text=rest)  # no voice for this language here: the window says it
        # Conversation mode: once the reply has been said, the next thing the user says needs no "Hey Jarvis"
        # (the owner could not hold a conversation: every question needed the wake word again; 2026-11-20).
        if self.listener and not CONVERSATION_ENDS.match(text.strip()):
            if self.speaker.speaking or not self.speaker.idle():
                self._follow_pending = True  # _speaking(False) opens the window when the last sentence has been said
            else:
                self.listener.follow_up(FOLLOW_UP_SECONDS)
        return result
