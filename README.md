# innodigym

A local client for the Innodigym P1 Max smart gym, replacing the vendor's VT Fit app. It talks to
the machine directly over Bluetooth LE from a Mac; nothing goes to a server.

The protocol was worked out from the owner's own machine and app session. See
[PROTOCOL.md](PROTOCOL.md) for the frame format, commands and what is observed versus inferred.

## Setup

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

macOS will ask to allow Bluetooth for the terminal on first use.

## Workouts

```
./workout              # today's session, from the schedule in plans/program.yaml
./workout a            # a specific one: a = Lift A (Mon), b = Lift B (Wed), c = Lift C (Fri)
./workout a --test     # real machine, every set at 5 kg, throwaway log
./workout --dry-run    # no machine; a button on the page stands in for the handle button
./workout --terminal   # no web page; everything in the terminal
./workout demo         # the try-it page for guests (below)
```

`workout` starts a small web app on this Mac and opens it in the browser: the day's title, the
current exercise and set, the weight, the rep target, a large live rep count and a photo of the
movement. Under load the photo follows the cable, switching about halfway through each direction;
between sets the two photos alternate, with the starting position tagged. It listens on 127.0.0.1 only, and each run uses a one-time
token so no other page can send it commands.

While `workout` runs it keeps the Mac's screen on (macOS's own `caffeinate`, which stops with the
program however it ends). `keep_screen_on: false` in `plans/program.yaml` turns that off.

For each set the app sets the weight and waits. You press the handle button to load, it counts
reps from the machine, and the set ends when you press the button again. A rest countdown
follows every set, the last set of an exercise included: that one runs with the next exercise
already on the page (`rest_between_exercises_seconds`), counted from the moment the set ended.
The countdown is advisory: pressing the handle button starts the next set whenever you are
ready. The page can change the weight (never while loaded), end a set, skip an exercise, skip
the rest, correct the reps just logged and end the session.

Unloading before the low end of the rep range does not end the set, since that is usually a
slipped grip or a stray press. The set pauses with the count kept: press the handle button again
to carry on from the same number, or **End set here** (`e` in the terminal) to log the reps you
got. End set here also works before a set starts, which logs it as skipped. Either way the set is
marked `ended_early` in the log and never counts toward raising the weight.

An exercise with `timed_seconds` in its plan is done off the machine: press Start (or Enter in the
terminal), work against the countdown, then type the reps you got. The page shows last session's
counts as the numbers to beat.

When the session is complete the page says "great job" in a language from somewhere in the
world (`plans/praise.yaml`: the phrase, how to say it, what it means; a different one each
session) over a burst of confetti, and shows one note about the session. Most phrases have a
speaker button beside "Say it" that plays the phrase; see [Sounds](#sounds).

The note is worked out from the log by fixed rules in `innodigym/analysis.py`, with no AI and
nothing sent anywhere. The rules run in order and the first with something to say wins: a weight
that is too heavy (two or more sets cut short), a new best, a completed week, weights that move
up next time, more reps than last time, being a few reps from moving up, uneven sides, fading
across sets, rests far from the plan, a first session's baselines, and the session's totals.
`cli review` (below) prints every note that applied to a day, and `--json` the numbers behind
them. The thresholds at the top of that file are first guesses, to be tuned against real sessions.

Each set's row in the log also keeps what could not be worked out afterwards: when it started
and ended, the time under load, the rest actually taken since the set before, the moment each rep
was counted, and how many times it was paused. Every reply the machine gave during the set goes
to `logs/samples/`, one file a day. Nothing reads those yet; they are there for finer analysis
later (tempo, range of motion, slowing down within a set).

Sets are logged to `logs/sessions.jsonl` as they finish, so ending a session early loses nothing:
running `workout` again the same day picks up at the next set, and exercises you skipped stay
skipped. Next session's weight goes up by `step_kg` once every set hits the top of its rep range.
With no argument it starts the lift scheduled for today; on a ruck or rest day it shows that
day's note and offers a lift missed earlier in the week. Settings (weight ceiling, rest time,
start date, port) are in `plans/program.yaml`.

If the machine leaves a request unanswered the app asks again, and after five in a row it reopens
the Bluetooth link, trying for up to 30 seconds. The page says "Lost the machine. Reconnecting…"
and keeps the count up; the machine goes on counting reps by itself, so the set carries on with
the right number. If it does not come back, a set that had reached the low end of its rep range
is logged with the reps counted so far and marked `interrupted`, and a shorter one is left to do
again. Every unanswered request, reconnect and error goes to `logs/errors.log` with the exercise,
the set and the machine's last reply.

## Demo

`./workout demo` opens a page for someone trying the machine for the first time: 22 exercises,
the long-bar ones as one group and the handle ones as another, each with its two photos
alternating. Fourteen are the machine movements from the plans. The other eight (deadlift,
bent-over row, overhead press, upright row, shrug, calf raise, hammer curl, front raise) are in
no lift yet; shrugs and calf raises move the cable so little that the machine may not count
them. Clicking an exercise sets the machine to
a light weight for it and shows a rep count, nothing else: no targets, no rest, no log. The count
runs from the moment the handle button loads the machine until it is pressed again, stays up
afterwards, and starts from 0 on the next go. As in a workout, only the person turns the weight
on, and the weight, the exercise and "All exercises" cannot be changed while it is on.

`plans/demo.yaml` lists the exercises and their starting weights (per cable): 10 kg on the long
bar for the big lifts, which is an empty barbell's 44 lb in all; 5 kg for curls, the overhead
press, the upright row and handles; 3 kg for raises and flys. Deleting an exercise's line takes
it off the page. − / + on the page moves 1 kg at a time up to `max_kg` (20),
and the weight goes back to the starting one each time an exercise is picked.
`./workout demo --dry-run` runs it without the machine.

## Commands

```
.venv/bin/python -m innodigym.cli scan                      # find the machine ("P1 MAX")
.venv/bin/python -m innodigym.cli info "P1 MAX"             # list services and characteristics
.venv/bin/python -m innodigym.cli set-weight "P1 MAX" 20 --max-kg 30
.venv/bin/python -m innodigym.cli watch "P1 MAX"            # show load state and live rep counts
.venv/bin/python -m innodigym.cli unload "P1 MAX"
.venv/bin/python -m innodigym.cli review                    # notes on the latest logged session
.venv/bin/python -m innodigym.cli review --date 2026-10-12 --json   # the numbers behind a day's notes
.venv/bin/python -m unittest discover -s tests -t .          # tests
```

Only one app can hold the machine at a time: close VT Fit on the Mac and phone first.

## Safety

The machine is a motor that pulls up to 75 kg per cable, 150 kg with both. The number it shows,
and every weight in this app, is per cable.

- **The software never turns resistance on.** Only the person does, with the button on the handle
  or the machine. The load command is deliberately not implemented.
- The weight and mode are never changed while the machine is loaded.
- Only commands documented in PROTOCOL.md are sent; never firmware or settings commands.
- Weights above `max_kg` are refused.

## What works on this machine

Exercises in the plans follow three rules; `tests/test_workout.py` guards the first two.

- **On the platform, cable pulling upward.** The machine is not fastened down, so nothing may
  pull sideways against it: no seated rows, no ankle-strap work.
- **Nothing pulls down from above.** The cables come from floor level and there is no high
  pulley: no pulldowns, pushdowns, face pulls or kneeling cable crunches.
- **Machine first, but not only.** The machine is preferred because it records real data. Timed
  bodyweight rounds are fine, and there are 20 lb dumbbells if a plan ever needs them.

## Pictures

`pictures/` holds a start and a finish photo for every movement in the plans and the demo, and
`pictures/index.json` maps each movement name to its two files. For machine movements it also
says which photo shows the cable short, which long, and where the exercise starts (`cable`). They come from
[yuhonas/free-exercise-db](https://github.com/yuhonas/free-exercise-db) (public domain, Unlicense).
Cable versions are used where that set has one; the rest are the free-weight equivalent.

The page's fonts (Barlow, SIL Open Font License) are bundled in `innodigym/static/fonts/` so it
works offline.

## Sounds

`sounds/` holds a short clip for 13 of the 34 phrases in `plans/praise.yaml`, and each phrase's
`audio` entry says what its clip is. The page plays the stored file when the speaker button is
pressed; nothing is spoken on its own, and no speech model runs during a workout. Joe listened
to every candidate on 2026-10-11 and chose these. A phrase with no clip he approved has no
button: Māori, Irish, Hawaiian, Tongan and Scottish Gaelic had nothing usable, and the Welsh
and Amharic clips were turned down. Fourteen more (Japanese, Hindi, Korean, Dutch, Mandarin,
Turkish, Hebrew, Thai, Polish, Swedish, Arabic, Greek, Indonesian and Hungarian) were approved
as Mac voices. Apple licenses those voices for personal use, so their clips are not in this
repo and those phrases have no button here.

Four are recordings of native speakers from Wikimedia Commons, trimmed, levelled and converted
to mp3:

| Phrase | Speaker | Licence | Source |
|---|---|---|---|
| French, "Chapeau !" | Poslovitch | CC0 | [LL-Q150 (fra)-Poslovitch-chapeau.wav](https://commons.wikimedia.org/wiki/File:LL-Q150_(fra)-Poslovitch-chapeau.wav) |
| German, "Stark!" | Jeuwre | CC BY-SA 4.0 | [De-stark2.ogg](https://commons.wikimedia.org/wiki/File:De-stark2.ogg) |
| Italian, "Grande!" | LangPao | CC BY-SA 4.0 | [LL-Q652 (ita)-LangPao-grande.wav](https://commons.wikimedia.org/wiki/File:LL-Q652_(ita)-LangPao-grande.wav) |
| Finnish, "Hyvä!" | Seqv | CC0 | [LL-Q1412 (fin)-Seqv-hyvä.wav](https://commons.wikimedia.org/wiki/File:LL-Q1412_(fin)-Seqv-hyv%C3%A4.wav) |

The other nine are computer voices, marked "Computer voice" on the page, made with Meta's open
MMS model (`facebook/mms-tts-…`, CC BY-NC 4.0, non-commercial): Swahili, Russian, Spanish,
Persian, Samoan, Yoruba, Portuguese, Tagalog, Icelandic.

`tools/praise_audio.py` makes the computer-voice clips, for auditioning a new phrase or remaking
one. It writes to a folder you name, never straight into `sounds/`, because a remade clip is a
new clip and needs a listen first. `workout` never runs it. It can also make a clip with a Mac
voice (`say`) for your own use; keep those out of the repo.

The clips are shared under the licences named above. The MMS clips are non-commercial, and the
CC BY-SA recordings need their credit kept, so anyone reusing them keeps the credits above.
