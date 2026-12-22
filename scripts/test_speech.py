"""IN SIMPLE WORDS:
Test of the REAL speech model (the speech service must be running). It sends one recording per language
(data/voice_samples/en.wav, hi.wav, mr.wav, ta.wav, bn.wav) and compares the text with the sentence that was spoken,
then sends bad audio. The current samples are synthetic voices, which are clearer than people on a phone: record the
same sentences yourself to test real voices. Any other audio file: --file my.ogg --language mr prints its text.
FLOW: recording -> POST /transcribe -> text -> similarity + time
Run:  .venv\\Scripts\\python scripts\\test_speech.py   [--url http://127.0.0.1:8096] [--dir <folder>]"""

from __future__ import annotations

import argparse
import difflib
import io
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import wave
from pathlib import Path

parser = argparse.ArgumentParser(description="Real speech-to-text / text-to-speech test")
parser.add_argument("--url", default="http://127.0.0.1:8096")
parser.add_argument("--dir", default=str(Path(__file__).resolve().parents[1] / "data" / "voice_samples"))
parser.add_argument("--file", help="only write down this audio file")
parser.add_argument("--language", help="language of --file: en hi mr ta bn (empty = detect)")
args = parser.parse_args()

# (language, spoken text, expected language of the transcript, minimum similarity)
SENTENCES = [
    ("en", "Someone called me and said my bank account will be blocked today.", "en", 0.8),
    ("hi", "किसी ने फोन करके कहा कि मेरा बैंक खाता आज बंद हो जाएगा।", "hi", 0.7),
    ("mr", "कोणीतरी फोन करून सांगितले की माझे बँक खाते आज बंद होईल.", "mr", 0.7),
    ("ta", "என் வங்கிக் கணக்கு இன்று முடக்கப்படும் என்று ஒருவர் போனில் சொன்னார்.", "ta", 0.7),
    ("bn", "কেউ ফোন করে বলেছে যে আমার ব্যাংক অ্যাকাউন্ট আজ বন্ধ হয়ে যাবে।", "bn", 0.7),
]
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global failed
    failed += not ok
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  -> {detail}" if detail else ""))


def call(path: str, body: bytes, ctype: str) -> tuple[int, bytes, float]:
    started = time.monotonic()
    req = urllib.request.Request(args.url + path, data=body, headers={"Content-Type": ctype})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return r.status, r.read(), time.monotonic() - started
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), time.monotonic() - started


def plain(text: str) -> str:
    return re.sub(r"[\s.,!?।\"'-]+", " ", unicodedata.normalize("NFC", text)).strip().lower()


def silence(seconds: float) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\0\0" * int(8000 * seconds))
    return out.getvalue()


def main() -> int:
    if args.file:
        query = f"?language={args.language}" if args.language else ""
        print(call("/transcribe" + query, Path(args.file).read_bytes(), "application/octet-stream")[1].decode("utf-8"))
        return 0
    for lang, text, expected, minimum in SENTENCES:
        path = Path(args.dir) / f"{lang}.wav"
        if not path.is_file():
            check(f"{lang}: {path} is missing", False)
            continue
        audio = path.read_bytes()
        status, body, t_hear = call(f"/transcribe?language={lang}", audio, "audio/wav")
        heard = json.loads(body)
        score = difflib.SequenceMatcher(None, plain(text), plain(heard.get("text", ""))).ratio()
        check(f"{lang}: {heard.get('duration_seconds')} s audio, written in {t_hear:.1f} s, similarity {score:.2f}, "
              f"confidence {heard.get('confidence')}", heard.get("language") == expected and score >= minimum, heard.get("text", str(heard)))
        if lang in ("en", "hi", "ta"):  # Marathi and Bengali are known to be taken for Hindi without a language
            heard = json.loads(call("/transcribe", audio, "audio/wav")[1])
            check(f"{lang}: language detected ({heard.get('language_probability')})", heard.get("language") == expected)
    check("silence -> no_speech", b"no_speech" in call("/transcribe", silence(3), "audio/wav")[1])
    check("not audio -> 415", call("/transcribe", b"MZ" + b"\0" * 500, "audio/wav")[0] == 415)
    check("playlist (could open other files) -> 415", call("/transcribe", b"#EXTM3U\nfile:///C:/Windows/win.ini\n", "audio/wav")[0] == 415)
    check("broken file -> 422", call("/transcribe", b"\x1aE\xdf\xa3" + b"\0" * 500, "audio/webm")[0] == 422)
    check("longer than the limit -> 413", call("/transcribe", silence(125), "audio/wav")[0] == 413)
    check("empty -> 422", call("/transcribe", b"", "audio/wav")[0] == 422)
    print(f"\nRESULT: {'all passed' if not failed else str(failed) + ' failed'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
