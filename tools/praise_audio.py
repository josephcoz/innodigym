"""Make the computer-voice clips for the "great job" phrases in plans/praise.yaml.

`workout` never runs this. The page plays the files stored in sounds/, and a clip only goes
there after Joe has listened to it. Use this to audition a voice for a new phrase, or to remake
one that is already approved:

    python tools/praise_audio.py --out /tmp/clips          # every computer-voice clip
    python tools/praise_audio.py --out /tmp/clips ja sw    # just these language tags

What makes a clip is its `audio.source` in the phrase list:

    macOS say              the Mac voice named in `by`, which must be installed
                           (System Settings → Accessibility → Spoken Content → System voice).
                           Apple licenses these for personal use: keep such clips out of the repo.
    facebook/mms-tts-xxx   Meta's open MMS model for that language. It needs torch, transformers
                           and scipy, which the app does not, so run this from a separate
                           environment that has them and pyyaml.

Both need ffmpeg and sox. Recordings of people (kind: human) are not made here; where each came
from is in the README.

A remade clip is a new clip, so listen before it replaces one in sounds/. Run again on
2026-10-11, 20 of the 23 came out as the same sound as the approved files; three Mac voices
(Arabic, Hungarian, Korean) came out slightly different from the night before, same voice and
same text.
"""

import argparse
import pathlib
import subprocess
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent


def mac_voice(voice: str, text: str, raw: pathlib.Path) -> None:
    subprocess.run(["say", "-v", voice, "-o", str(raw), text], check=True)


def open_model(name: str, text: str, raw: pathlib.Path) -> None:
    import scipy.io.wavfile
    import torch
    from transformers import AutoTokenizer, VitsModel

    tokenizer, model = AutoTokenizer.from_pretrained(name), VitsModel.from_pretrained(name)
    spoken = text.strip("¡!? ")  # the model reads letters, not punctuation
    known = tokenizer.get_vocab()
    lost = sorted({letter for letter in tokenizer.normalize_text(spoken) if letter not in known and not letter.isspace()})
    if lost:
        raise SystemExit(f"{name} cannot read {' '.join(lost)} in {text!r}; it would skip them silently")
    torch.manual_seed(0)  # the model adds randomness; fixed, the same text gives the same clip
    with torch.no_grad():
        wave = model(**tokenizer(spoken, return_tensors="pt")).waveform[0].numpy()
    scipy.io.wavfile.write(raw, model.config.sampling_rate, wave)


def to_mp3(raw: pathlib.Path, out: pathlib.Path) -> None:
    """Mono, silence trimmed from both ends, peak at -3 dB, a short breath either side."""
    with tempfile.TemporaryDirectory() as folder:
        wav, trimmed = pathlib.Path(folder) / "a.wav", pathlib.Path(folder) / "b.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(raw), "-ac", "1", "-ar", "44100", str(wav)], check=True)
        subprocess.run(["sox", "-R", str(wav), str(trimmed), "silence", "1", "0.02", "0.3%", "reverse",
                        "silence", "1", "0.02", "0.3%", "reverse", "norm", "-3", "pad", "0.08", "0.15"], check=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(trimmed), "-codec:a", "libmp3lame", "-q:a", "4",
                        str(out)], check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tags", nargs="*", help="language tags from the phrase list (default: every computer voice)")
    parser.add_argument("--out", type=pathlib.Path, required=True, help="folder to write the mp3 files to")
    args = parser.parse_args()
    phrases = yaml.safe_load((ROOT / "plans" / "praise.yaml").read_text(encoding="utf-8"))["phrases"]
    voiced = [entry for entry in phrases if entry.get("audio", {}).get("kind") == "voice"
              and (not args.tags or entry["lang"] in args.tags)]
    if missing := set(args.tags) - {entry["lang"] for entry in voiced}:
        raise SystemExit(f"no computer voice in plans/praise.yaml for: {', '.join(sorted(missing))}")
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        for entry in voiced:
            audio = entry["audio"]
            if audio["source"] == "macOS say":
                raw = pathlib.Path(folder) / "raw.aiff"
                mac_voice(audio["by"], entry["text"], raw)
            else:
                raw = pathlib.Path(folder) / "raw.wav"
                open_model(audio["source"], entry["text"], raw)
            to_mp3(raw, args.out / audio["file"])
            print(f'{audio["file"]}  {entry["language"]}, {audio["by"]}')


if __name__ == "__main__":
    main()
