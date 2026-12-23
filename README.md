# PollBench

PollBench measures how fast a game controller really reports to a Windows PC,
and how evenly. It shows the rate live, says in plain words whether the result
is good, and helps you compare ports, cables and settings.

![The live screen of PollBench: a DualSense at 250 Hz, with a verdict, the most important numbers and a chart](docs/live.png)

*The controllers in these pictures are made up.*

## Install

PollBench is made for Windows 11; Windows 10 should work too. With [uv](https://docs.astral.sh/uv/getting-started/installation/),
which also fetches a suitable Python if you have none:

```
uv tool install "pollbench @ https://github.com/nobackhand/gamepad-pollbench/archive/refs/heads/main.zip"
```

Or with pip, if you have Python 3.12 or newer:

```
python -m pip install "https://github.com/nobackhand/gamepad-pollbench/archive/refs/heads/main.zip"
```

## First run

Connect your controller with a USB cable and type:

```
pollbench
```

Keep a stick moving in slow circles, because many controllers only send
something when something changes. After about ten seconds the numbers have
settled. Press `q` to finish.

No controller at hand? `pollbench selftest` works without one and checks
whether PollBench and your PC can keep up with 8,000 reports per second.

## Reading the result

The big number is the rate: how many reports reach the PC per second.

| Rate | A new report every | |
|---|---|---|
| 125 Hz | 8 ms | the slowest usual rate |
| 250 Hz | 4 ms | normal for many controllers |
| 500 Hz | 2 ms | quick |
| 1,000 Hz | 1 ms | fast |
| 2,000 to 8,000 Hz | 0.5 to 0.125 ms | very fast; each step saves less than the one before |

The verdict below it starts with one of these:

| Verdict | What it means |
|---|---|
| STEADY AT, HOLDING | Good. Nothing to do. |
| NOT HOLDING | Slower than the rate you gave with `--expect`. |
| UNEVEN | The rate is right, but reports often come late. Try another port or cable, or keep the stick moving. |
| REPORTS ARE GETTING LOST | Some reports never arrived. One in many thousands is hard to notice; if it keeps happening, try another port or cable. |
| PC TOO BUSY FOR A FAIR RESULT | The PC was held up while measuring, so PollBench gives no opinion about the controller. Close heavy programs and measure again. |
| NO CLEAR RATE, NOT ENOUGH DATA YET | Usually the controller was not sending all the time. Keep a stick moving. |

And the numbers:

- **Jitter**: how much the time between two reports varies. 90 % of the reports
  are within this range. Small compared with the time between reports is good.
- **99.9 % arrive within**: only one report in a thousand takes longer.
- **Gaps over ... ms**: how often no report came for longer than 2 ms and for
  nearly two normal intervals.
- **Controller's counter**: a DualSense or DualSense Edge on a USB cable numbers
  its reports, so PollBench can count the missing ones. Other controllers don't
  get this line.
- **PC held up**: how much of the time Windows was late in waking PollBench.
  Above 1 %, uneven results say more about the PC than about the controller.

While measuring, the numbers cover the last 16,384 reports, which is about one
minute at 250 Hz and two seconds at 8,000 Hz. Gaps and lost reports are counted
from the start. The summary at the end covers the whole run (at most the last
3 million reports).

## Is one port better than the other?

Record both, for 30 seconds or more each and equally long, then compare:

```
pollbench record front-port --duration 60
pollbench record usb-hub --duration 60
pollbench diff front-port usb-hub
```

![A table comparing two recordings, and a sentence saying that the front port is better because fewer reports got lost](docs/diff.png)

If you set your controller to a certain rate, add it, and PollBench checks
whether the controller keeps to it:

```
pollbench --expect 1000
```

## While you play

```
pollbench play
```

Start it, play, and press `Ctrl+C` in its window when you are done, or type
`pollbench stop` in another window. When something feels laggy, press
`Ctrl+Alt+M` in the game. The report shows minute by minute what was measured,
and what happened around the moments you marked.

![The report after four minutes of play: a table with one row per minute and a verdict](docs/play.png)

If another program already uses that key, PollBench takes a different one and
says which. PollBench does not touch the game. It only asks Windows which
program is in front, so that you can tell losses in the game from losses on
the desktop.

## All commands

| Command | |
|---|---|
| `pollbench` | measure the connected controller, live |
| `pollbench list` | show connected controllers and their numbers |
| `pollbench --device 1` | measure another one than the first |
| `pollbench record NAME` | measure and save |
| `pollbench sessions` | show what is saved |
| `pollbench diff A B` | compare two saved results |
| `pollbench --baseline NAME` | measure and compare with a saved result at the same time |
| `pollbench export NAME` | write every interval to a CSV file |
| `pollbench play` | measure while you play |
| `pollbench stop` | finish `play` from another window |
| `pollbench loadtest` | does the rate hold while half of the processor is busy? |
| `pollbench mouse` | measure a mouse; keep it moving |
| `pollbench selftest` | check PollBench and the PC |

`pollbench COMMAND --help` shows the options of a command.

For scripts, `pollbench --duration 10 --json` prints one JSON object and nothing
else. Then the exit code is 0 for holding, 3 not holding or losing reports,
4 uneven, 5 PC too busy, 6 not enough data, 2 an error, 130 stopped with
Ctrl+C.

## Common problems

**"No controller found".** Some USB cables only charge; try another one.
DS4Windows and HidHide can hide the real controller. `pollbench list --all`
shows every input device Windows reports.

**"Could not open".** Another program keeps the controller for itself. PollBench
names the usual ones if they are running: DS4Windows, Steam, reWASD, HidHide,
DSX, DualSenseX.

**It measures the wrong controller.** Tools such as DS4Windows and Steam add a
virtual controller. `pollbench list` shows all of them; choose with
`--device`.

**"NO REPORTS".** Move a stick. A wireless controller may be asleep: press a
button. That time is not counted.

**The controller was unplugged.** Plug it in again and the measurement
continues. The time in between is not counted.

**"pollbench" is not recognized.** Open a new terminal window. If that doesn't
help, run `uv tool update-shell` and open another one.

**Windows blocks `pollbench.exe`.** If you installed it with
pip, `python -m pollbench` does the same without that file.

## What it does not do

- It does not make your controller faster and changes no settings.
- It does not measure the whole way from button to screen. It only sees when
  reports reach a program on your PC, so a good result here does not rule out
  lag in the game, the graphics card or the screen.
- It can't always say who is at fault. The controller's counter shows that
  reports went missing, not where. That is why comparing two setups tells you
  more than one measurement.
- It is an ordinary program, not a measuring instrument on the cable. Windows
  and PollBench themselves add small delays, usually far below a millisecond
  and more on a busy PC. `pollbench selftest` shows how large they are on yours.
- Bluetooth controllers can be measured, but lost reports can't be counted
  there.
- It does not measure on Linux or macOS. Only `selftest`, `sessions`, `diff` and
  `export` work there.

## Privacy

PollBench sends nothing over the network. It needs no administrator rights and
installs no driver.

It saves only what you ask it to save, in the folder `.pollbench` in your home
folder: the numbers, the date, the name you chose and the model of the
controller. Serial numbers are not saved. Neither are button presses, mouse
movements or the names of programs shown in the `play` report. To find out why
a controller can't be opened, it looks in the list of running programs for the
tools named above.

To remove everything: `uv tool uninstall pollbench` or
`python -m pip uninstall pollbench`, then delete the `.pollbench` folder.

## Working on it

```
uv run pytest
```

The tests use made-up controllers from [tests/standin](tests/standin/hid.py) and
need no hardware. You can use these yourself, on any system: put that folder on
`PYTHONPATH` and describe the controllers in `POLLBENCH_STANDIN`.

## Licence

[MIT](LICENSE)
