# Force Rig Bring-Up

Use this checklist when setting up the force measurement rig. Run commands from the repository root unless noted
otherwise. Activate the Python virtual environment first:

```shell
source .venv/bin/activate
```

## 1. Create Stable Serial Links

The force sensor and step-drive controllers both enumerate as `/dev/ttyUSB*`, and the numbering can change after
replugging. Create stable symlinks first:

```shell
sudo ./force_rig/setup_serial_links.py
```

The script asks you to disconnect/reconnect the step-drive USB adapter and creates:

```text
/dev/fmr_force_sensor
/dev/fmr_step_drive
```

All force-rig clients use these paths by default.

## 2. Calibrate And Check Force Sensors

Calibrate the two force sensors together. Both sensors are attached to the same platform, so each calibration datapoint
samples both channels at once:

```shell
./force_rig/force_sensor_client.py calibrate --samples 100
```

Use at least two datapoints:

- A known force on the platform.
- A zero-force/no-load datapoint.

After calibration, check that live force readings look correct:

```shell
./force_rig/force_sensor_client.py display
```

Useful options:

```shell
./force_rig/force_sensor_client.py display --no-tare
./force_rig/force_sensor_client.py display --tare-samples 100
```

## 3. Check Step-Drive Control

Make sure the arm has clearance before running these commands.

```shell
./force_rig/step_drive_client.py up --duration 0.5 --speed slow
./force_rig/step_drive_client.py down --duration 0.5 --speed slow
./force_rig/step_drive_client.py stop
```

The move commands show a duration progress bar and always send `STOP` when the command finishes or is interrupted.

## 4. Check FluxGrip Control

The client uses Cyphal 1.1 through Cynic. Install `cn` in `~/fluxgrip_cynic/.venv` or on PATH,
and run `git -C ~/fluxgrip_cynic submodule update --init lib/zubax_dsdl` to install the message definitions.
Set `FLUXGRIP_CYNIC` to use another checkout. The default interface is an existing `slcan0`, falling
back to the first Zubax Babel serial adapter. Use `--can-iface can0` before the subcommand to override it.

Connect only one FluxGrip. The shared `command.i8` topic reaches every subscriber.
The optional target node ID checks the current sender and cannot isolate commands.
Cynic manages the local node ID. Start with a read-only check.

```shell
./force_rig/fluxgrip_client.py status
```

The following commands actuate the magnet and wait for feedback confirming the requested state.

```shell
./force_rig/fluxgrip_client.py magnetize
./force_rig/fluxgrip_client.py demagnetize
```

Use 64 signed 8-bit values for the demagnetization sequence. The client reads the current
configuration, replaces only `ds`, restarts the device and checks the saved configuration.
Use a validated sequence for the connected hardware.

```shell
./force_rig/fluxgrip_client.py set-demag --file demag_values.txt
```

To set values and run a magnetize/demagnetize cycle:

```shell
./force_rig/fluxgrip_client.py cycle --file demag_values.txt --settle 1.0
```

## 5. Measure magnetized pull force

The slower firmware uses a 240-second descent timeout and a 200-second pull timeout here.
The residual force test and optimizer use 240 seconds down and 120 seconds up.

Start with a clear, unloaded platform, calibrated sensors and one FluxGrip on the bus.
Check travel clearance for both directions. This script moves the plate automatically.

```shell
./force_rig/test_pull_force.py --max-pull-force 700 --touch-force 4 --pull-timeout 200
```

The rig tares 50 samples, lowers slowly to +4 N, stops for 0.5 s, then connects
and magnetizes. Once magnetized, the rig sends FORCE (2) to repeat magnetization
without switching off. It verifies that the ON counter advanced and the magnetized
state returned before settling for 1 s. It then raises slowly and displays live peak
tension as a positive magnitude. If confirmation fails, cleanup runs without lifting.
At or above 700 N tension it stops, lowers slowly for the measured upward duration,
stops again and demagnetizes. Sampling and motor response can cause overshoot.
The return is timed and has no position feedback.

After peak tension exceeds 10 N, three consecutive readings at or below 20% of the
peak indicate detachment. The motor stops on the third reading, and the script
reports the detection time from the start of the lift and the peak tension.
Both detachment and timeout stop the motor without reversing.
Every test exit, including errors and Ctrl+C, attempts to stop the motor and confirm
demagnetization through feedback. Cleanup retries once. If power or communication
is lost, treat the magnet as energized until its state is verified.

### Pull reports

Each lift with at least one reading creates a timestamped directory under
`pull_results/` in the repository root. Override the parent directory with `--results-dir PATH`.
Open `tension.png` in a browser to compare measured tension and the running peak.
`tension.csv` contains elapsed seconds and both force traces in newtons. Negative
tension indicates compression. `summary.json` records the peak, its first occurrence,
the sample count and the outcome. Time starts at the upward motion acknowledgement.

The script saves readings after cleanup, including partial lifts on handled errors
or interruptions. A power loss or forced process kill can lose the current run.
