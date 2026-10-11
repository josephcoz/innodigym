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
./workout --dry-run    # no machine, simulated reps
```

With no argument it starts the lift scheduled for today. On a ruck or rest day it shows that
day's note and offers a lift missed earlier in the week. Running it again the same day picks the
session back up where the log left off.

For each set the runner sets the weight, waits for Enter or the handle button to load, counts
reps from the machine, and unloads when you press Enter or the handle button again. Sets are
logged to `logs/sessions.jsonl`; next session's weight goes up by `step_kg` once every set hits
the top of its rep range. Settings (weight ceiling, rest time, start date) are in
`plans/program.yaml`.

## Commands

```
.venv/bin/python -m innodigym.cli scan                      # find the machine ("P1 MAX")
.venv/bin/python -m innodigym.cli info "P1 MAX"             # list services and characteristics
.venv/bin/python -m innodigym.cli set-weight "P1 MAX" 20 --max-kg 30
.venv/bin/python -m innodigym.cli watch "P1 MAX" --load     # load, show live rep counts, unload
.venv/bin/python -m innodigym.cli unload "P1 MAX"
.venv/bin/python -m unittest discover -s tests -t .          # tests
```

Only one app can hold the machine at a time: close VT Fit on the Mac and phone first.

## Safety

The machine is a motor that pulls up to 75 kg per side. The client sends only commands seen from
the official app (plus one telemetry query, noted in PROTOCOL.md), never firmware or settings
commands, and refuses weights above the `--max-kg` ceiling.
