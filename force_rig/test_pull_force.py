#!/usr/bin/env python3
"""Measure peak tension with FluxGrip magnetized. Positive force is compression."""
import argparse
import asyncio
import math
import signal
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pull_report import save_report

from fluxgrip_interface import FluxGripConfig, FluxGripInterface
from force_rig_interface import ForceRigConfig, ForceRigInterface


DETACH_MIN_PEAK_N = 10.0
DETACH_REMAINING_FRACTION = 0.20
DETACH_SAMPLES = 3


@dataclass(frozen=True)
class PullResult:
    contact_n: float
    peak_n: float
    elapsed_s: float
    limited: bool
    detached: bool


class PullRig(ForceRigInterface):
    def __init__(self, config=None, **kwargs):
        super().__init__(config, **kwargs)
        self.samples = []

    @asynccontextmanager
    async def moving(self, direction):
        drive = self._require_step_drive()
        try:
            await self._physical_move(direction)("slow")
            yield time.monotonic()
        finally:
            await drive.stop()

    async def sample(self):
        async with asyncio.timeout(1):
            value = await self.total_force_n()
        if not math.isfinite(value):
            raise ValueError("Invalid force reading")
        return value

    async def touchdown(self):
        async with self.moving("down"):
            deadline = asyncio.timeout(self.config.touch_timeout_s)
            try:
                async with deadline:
                    while True:
                        force = await self.sample()
                        if force >= self.config.touch_force_n:
                            return force
            except TimeoutError as exc:
                if deadline.expired():
                    raise TimeoutError("Touchdown timed out") from exc
                raise

    async def pull(self):
        self.samples.clear()
        peak = 0.0
        limited = False
        low_samples = 0
        async with self.moving("up") as start:
            deadline = asyncio.timeout(self.config.pull_timeout_s)
            try:
                async with deadline:
                    while True:
                        tension = -(await self.sample())
                        peak = max(peak, tension)
                        self.samples.append((time.monotonic() - start, tension, peak))
                        if peak >= self.config.max_pull_force_n:
                            limited = True
                            break
                        if peak > DETACH_MIN_PEAK_N and tension <= peak * DETACH_REMAINING_FRACTION:
                            low_samples += 1
                            if low_samples == DETACH_SAMPLES:
                                break
                        else:
                            low_samples = 0
                        print(f"\rPeak tension {peak:.3f} N", end="", flush=True)
            except TimeoutError:
                if not deadline.expired():
                    raise
            elapsed = time.monotonic() - start
        print(f"\rPeak tension {peak:.3f} N", flush=True)
        return peak, elapsed, limited, low_samples == DETACH_SAMPLES

    async def shutdown(self):
        # A missing STOP acknowledgement must not prevent the Off attempt.
        try:
            if self._step_drive is not None:
                await self._step_drive.stop()
        finally:
            if self._fluxgrip is None:
                self._fluxgrip = FluxGripInterface(self.config.fluxgrip)
            magnet = self._fluxgrip
            for attempt in range(2):
                try:
                    if magnet.remote is None:
                        await magnet.start()
                    await magnet.demagnetize()
                    break
                except Exception as exc:
                    if attempt:
                        raise RuntimeError(f"DEMAGNETIZATION UNCONFIRMED: {exc}") from exc
                    # Retry with the same device identity if already connected.
                    continue
            print("FluxGrip confirmed demagnetized.", flush=True)

    async def finish(self):
        cleanup = asyncio.create_task(self.shutdown())
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await cleanup
            raise

    async def measure(self):
        try:
            return await self._measure()
        finally:
            await self.finish()

    async def _measure(self):
        print("Taring the unloaded platform...", flush=True)
        await self.tare_force_sensors()
        print("Lowering to contact...", flush=True)
        contact = await self.touchdown()
        print(f"Stopped at {contact:+.3f} N. Settling before connecting to FluxGrip.", flush=True)
        await asyncio.sleep(self.config.settle_after_touch_s)
        magnet = self._require_fluxgrip()
        await magnet.start()
        await magnet.magnetize()
        print("Magnetized. Requesting a second magnetization cycle...", flush=True)
        await magnet.force_magnetize()
        await asyncio.sleep(self.config.magnetized_hold_s)
        print("Raising the plate...", flush=True)
        try:
            peak, elapsed, limited, detached = await self.pull()
        except BaseException:
            print()
            raise
        if limited:
            print(f"Limit reached at {peak:.3f} N. Returning for {elapsed:.3f} s.", flush=True)
            async with self.moving("down"):
                await asyncio.sleep(elapsed)
        elif detached:
            print(f"Detachment detected {elapsed:.3f} s into the lift. Motor stopped.", flush=True)
        return PullResult(contact, peak, elapsed, limited, detached)


def positive(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("Expected a finite positive number")
    return number


async def run(args):
    started = datetime.now().astimezone()
    args.results_dir.mkdir(parents=True, exist_ok=True)
    rig = PullRig(build_config(args))
    outcome = "Incomplete test"
    try:
        result = await operate(rig)
        outcome = "Force limit" if result.limited else "Detached" if result.detached else "Pull timeout"
        return result
    except (KeyboardInterrupt, asyncio.CancelledError):
        outcome = "Interrupted"
        raise
    finally:
        if rig.samples:
            pending_error = sys.exc_info()[0]
            try:
                folder = save_report(args.results_dir, started, rig.samples, outcome)
                print(f"Pull report saved in {folder.resolve()}", flush=True)
            except Exception as exc:
                print(f"Could not save pull report: {exc}", file=sys.stderr)
                if pending_error is None:
                    raise


def build_config(args):
    return ForceRigConfig(
        force_port=args.force_port, drive_port=args.drive_port,
        fluxgrip=FluxGripConfig(can_iface=args.can_iface),
        max_pull_force_n=args.max_pull_force, pull_timeout_s=args.pull_timeout,
        touch_timeout_s=args.touch_timeout, touch_force_n=args.touch_force,
        settle_after_touch_s=args.settle_after_touch, magnetized_hold_s=args.magnetized_hold,
    )


async def operate(rig):
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    interrupted = False

    def interrupt():
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            task.cancel()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, interrupt)
    try:
        try:
            await rig.start()
        except BaseException:
            await rig.finish()
            raise
        return await rig.measure()
    finally:
        await rig.close()


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        epilog="Only the force limit triggers a timed return. "
               "Every exit attempts to stop and confirm demagnetization.",
    )
    parser.add_argument("--results-dir", type=Path, default=Path(__file__).resolve().parents[1] / "pull_results",
                        help="Store a separate CSV, PNG graph and summary for each pull")
    parser.add_argument("--force-port", default=ForceRigConfig.force_port)
    parser.add_argument("--drive-port", default=ForceRigConfig.drive_port)
    parser.add_argument("--can-iface", help="Cynic CAN interface")
    parser.add_argument("--touch-force", type=positive, default=4, help="Contact threshold in N")
    parser.add_argument("--touch-timeout", type=positive, default=ForceRigConfig.touch_timeout_s, help="Descent timeout in seconds")
    parser.add_argument("--settle-after-touch", type=positive, default=0.5, help="Contact settling seconds")
    parser.add_argument("--magnetized-hold", type=positive, default=1, help="Settling seconds after the second magnetization")
    parser.add_argument("--max-pull-force", "--max-pulling-force", type=positive, default=700,
                        help="Tension limit in N")
    parser.add_argument("--pull-timeout", type=positive, default=200, help="Maximum upward travel time in seconds")
    args = parser.parse_args()
    try:
        result = asyncio.run(run(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("Interrupted. Check motor and magnet state before handling the plate.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"Test failed ({type(exc).__name__}) {exc}. Check motor and magnet state.", file=sys.stderr)
        return 1
    print(f"Touchdown {result.contact_n:+.3f} N | Peak tension {result.peak_n:.3f} N | "
          f"Upward motion {result.elapsed_s:.3f} s")
    if result.limited:
        print("Limit reached. Timed return complete.")
    elif result.detached:
        print(f"Detachment detected at {result.elapsed_s:.3f} s.")
    else:
        print("Pull timeout reached without detecting detachment.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
