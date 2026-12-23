import unittest
from unittest.mock import AsyncMock, call

from fluxgrip_interface import FluxGripInterface, normalize_demag_values


class TestFluxGrip(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.device = FluxGripInterface()
        self.device._run = AsyncMock()
        self.device.remote = 65
        self.device.iface = "slcan0"
        self.off = dict(state=-2, magnetized=False, remagnetization=0, error_code=0)
        self.on = dict(self.off, state=2, magnetized=True)

    async def test_commands(self):
        self.device.feedback = AsyncMock(side_effect=[self.off, self.on, self.on, self.off])
        await self.device.magnetize()
        await self.device.demagnetize()
        self.assertEqual(self.device._run.await_args_list, [
            call("pub", "-t", "3", "command.i8", "--", r"\x01"),
            call("pub", "-t", "3", "command.i8", "--", r"\x00"),
        ])

    async def test_fault_and_already_off(self):
        self.device.feedback = AsyncMock(side_effect=[self.off, dict(self.off, state=-4)])
        await self.device.demagnetize()
        with self.assertRaises(RuntimeError):
            await self.device.magnetize()
        self.device._run.assert_not_awaited()

    async def test_ambiguous_bus(self):
        self.device._run.return_value = [
            {"name": f"com.zubax.fluxgrip/{uid}/zubax.manage"} for uid in ("a", "b")
        ]
        with self.assertRaisesRegex(RuntimeError, "Expected one"):
            await self.device._discover()

    async def test_wrong_sender(self):
        self.device._run.return_value = [{"_meta_": {"remote": 12}}]
        with self.assertRaises(RuntimeError):
            await self.device.feedback()

    async def test_configuration(self):
        old = dict(version=2, can_bitrate=1000000, ds=[0] * 64)
        new = dict(old, ds=[1] * 64)
        self.device._request = AsyncMock(side_effect=[{"config": old.copy()}, {"success": {}}, {"config": new}])
        self.device._restart = AsyncMock()
        await self.device.set_demag_values(new["ds"])
        self.assertEqual(self.device._request.await_args_list[1].args[0], {"configure": [new]})
        self.device._restart.assert_awaited_once_with(False)
        await self.device.factory_reset()
        self.device._restart.assert_awaited_with(True)

    def test_sequence_bounds(self):
        for values in ([0] * 63, [128] * 64, [-129] * 64):
            with self.assertRaises(ValueError):
                normalize_demag_values(values)

    async def test_force_waits_for_new_cycle_and_completion(self):
        before = dict(self.on, cycles_on_off=[11, 10])
        after = dict(self.on, cycles_on_off=[12, 10])
        self.device.feedback = AsyncMock(side_effect=[before, before, dict(after, state=1), after])
        await self.device.force_magnetize()
        self.device._run.assert_awaited_once_with("pub", "-t", "3", "command.i8", "--", r"\x02")
        self.assertEqual(self.device.feedback.await_count, 4)

    async def test_force_requires_magnetized_state(self):
        self.device.feedback = AsyncMock(return_value=self.off)
        with self.assertRaises(RuntimeError):
            await self.device.force_magnetize()
        self.device._run.assert_not_awaited()
