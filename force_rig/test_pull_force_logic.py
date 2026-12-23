"""Offline tests. No serial ports or CAN adapters are opened."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

from test_pull_force import ForceRigConfig, PullRig


class PullTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.rig = PullRig(ForceRigConfig(max_pull_force_n=50, pull_timeout_s=0.02))
        self.events = Mock()
        self.rig._step_drive = AsyncMock()
        self.rig._fluxgrip = AsyncMock()
        self.rig.tare_force_sensors = AsyncMock()
        self.events.attach_mock(self.rig._step_drive, "motor")
        self.events.attach_mock(self.rig._fluxgrip, "magnet")
        self.events.attach_mock(self.rig.tare_force_sensors, "tare")
        self.rig._physical_move = lambda direction: getattr(self.rig._step_drive, direction)

    async def test_limit_and_return(self):
        self.rig.total_force_n = AsyncMock(side_effect=[0.1, 0.3, 1, -15, -50])
        with patch("test_pull_force.asyncio.sleep", new_callable=AsyncMock) as sleep:
            self.events.attach_mock(sleep, "sleep")
            result = await self.rig.measure()
        self.assertEqual(result.peak_n, 50)
        self.assertTrue(result.limited)
        self.assertEqual(self.events.mock_calls, [
            call.tare(), call.motor.down("slow"), call.motor.stop(), call.sleep(0.5),
            call.magnet.start(), call.magnet.magnetize(), call.magnet.force_magnetize(), call.sleep(1.0),
            call.motor.up("slow"), call.motor.stop(), call.motor.down("slow"),
            call.sleep(result.elapsed_s), call.motor.stop(), call.motor.stop(), call.magnet.demagnetize(),
        ])

    async def test_live_peak_holds_when_tension_drops(self):
        self.rig.total_force_n = AsyncMock(side_effect=[-8, -3, -51])
        with patch("builtins.print") as display:
            await self.rig.pull()
        self.assertEqual(display.call_args_list, [
            call("\rPeak tension 8.000 N", end="", flush=True),
            call("\rPeak tension 8.000 N", end="", flush=True),
            call("\rPeak tension 51.000 N", flush=True),
        ])

    @patch("builtins.print")
    async def test_timeout_records_peak_without_return(self, display):
        samples = iter([55, -8, -3])

        async def sample():
            await asyncio.sleep(0)
            return next(samples, 0)

        self.rig.total_force_n = sample
        peak, _, limited, detached = await self.rig.pull()
        self.assertEqual((peak, limited, detached), (8, False, False))
        self.rig._step_drive.stop.assert_awaited_once()
        self.rig._step_drive.down.assert_not_awaited()

    async def test_invalid_force(self):
        self.rig.total_force_n = AsyncMock(return_value=float("nan"))
        with self.assertRaises(ValueError):
            await self.rig.touchdown()
        self.rig._step_drive.stop.assert_awaited_once()

    async def test_sensor_timeout(self):
        self.rig.total_force_n = AsyncMock(side_effect=TimeoutError)
        with self.assertRaises(TimeoutError):
            await self.rig.pull()
        self.rig._step_drive.stop.assert_awaited_once()

    async def test_cancel(self):
        self.rig.total_force_n = AsyncMock(side_effect=asyncio.CancelledError)
        with self.assertRaises(asyncio.CancelledError):
            await self.rig.pull()
        self.rig._step_drive.stop.assert_awaited_once()

    async def test_missing_move_ack(self):
        self.rig._step_drive.up.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            await self.rig.pull()
        self.rig._step_drive.stop.assert_awaited_once()

    async def test_timeout_demagnetizes_without_return(self):
        self.rig.touchdown = AsyncMock(return_value=0.3)
        self.rig.pull = AsyncMock(return_value=(8, 15, False, False))
        with patch("test_pull_force.asyncio.sleep", new_callable=AsyncMock):
            await self.rig.measure()
        self.rig._step_drive.down.assert_not_awaited()
        self.rig._fluxgrip.demagnetize.assert_awaited_once()

    async def test_cancel_during_magnetization(self):
        self.rig.touchdown = AsyncMock(return_value=0.3)
        self.rig._fluxgrip.magnetize.side_effect = asyncio.CancelledError
        with patch("test_pull_force.asyncio.sleep", new_callable=AsyncMock):
            with self.assertRaises(asyncio.CancelledError):
                await self.rig.measure()
        self.assertEqual(self.events.mock_calls[-2:], [call.motor.stop(), call.magnet.demagnetize()])

    async def test_early_failure_connects_for_cleanup(self):
        self.rig.tare_force_sensors.side_effect = ValueError
        self.rig._fluxgrip.remote = None
        with self.assertRaises(ValueError):
            await self.rig.measure()
        self.rig._fluxgrip.start.assert_awaited_once()
        self.rig._fluxgrip.demagnetize.assert_awaited_once()

    async def test_stop_failure_still_demagnetizes(self):
        self.rig._step_drive.stop.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            await self.rig.finish()
        self.rig._fluxgrip.demagnetize.assert_awaited_once()

    async def test_unconfirmed_off_fails_loudly(self):
        self.rig._fluxgrip.demagnetize.side_effect = TimeoutError
        with self.assertRaisesRegex(RuntimeError, "DEMAGNETIZATION UNCONFIRMED"):
            await self.rig.finish()
        self.assertEqual(self.rig._fluxgrip.demagnetize.await_count, 2)

    async def test_detachment_stops_without_return_and_demagnetizes(self):
        self.rig.touchdown = AsyncMock(return_value=0.3)
        self.rig.total_force_n = AsyncMock(side_effect=[-40, -8, -6, -1])
        with patch("test_pull_force.asyncio.sleep", new_callable=AsyncMock):
            result = await self.rig.measure()
        self.assertTrue(result.detached)
        self.assertFalse(result.limited)
        self.assertEqual(result.peak_n, 40)
        self.assertEqual(self.events.mock_calls[-4:], [
            call.motor.up("slow"), call.motor.stop(), call.motor.stop(), call.magnet.demagnetize(),
        ])
        self.rig._step_drive.down.assert_not_awaited()

    async def test_small_peak_and_brief_dips_do_not_trigger(self):
        self.rig.total_force_n = AsyncMock(side_effect=[
            -10, 0, 0, 0, -30, -5, -5, -7, -5, -5, -50,
        ])
        peak, _, limited, detached = await self.rig.pull()
        self.assertEqual((peak, limited, detached), (50, True, False))

    async def test_force_cycle_failure_prevents_lift(self):
        self.rig.touchdown = AsyncMock(return_value=4)
        self.rig._fluxgrip.force_magnetize.side_effect = TimeoutError
        with patch("test_pull_force.asyncio.sleep", new_callable=AsyncMock):
            with self.assertRaises(TimeoutError):
                await self.rig.measure()
        self.rig._step_drive.up.assert_not_awaited()
        self.rig._fluxgrip.demagnetize.assert_awaited_once()
