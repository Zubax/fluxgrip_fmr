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
