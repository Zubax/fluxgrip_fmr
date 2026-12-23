import asyncio
import csv
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from PIL import Image

from test_pull_force import ForceRigConfig, PullResult, run


class ReportTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_runs_keep_independent_reports(self):
        async def replay(rig):
            rig._step_drive = AsyncMock()
            rig.total_force_n = AsyncMock(side_effect=[3, -40, -4, -2, -1])
            peak, elapsed, limited, detached = await rig.pull()
            return PullResult(4, peak, elapsed, limited, detached)

        with tempfile.TemporaryDirectory() as root, patch("test_pull_force.operate", replay), \
                patch("test_pull_force.build_config", return_value=ForceRigConfig(max_pull_force_n=700)):
            args = SimpleNamespace(results_dir=Path(root))
            await run(args)
            await run(args)
            folders = list(Path(root).iterdir())
            self.assertEqual(len(folders), 2)
            for folder in folders:
                summary = json.loads((folder / "summary.json").read_text())
                self.assertEqual(summary["outcome"], "Detached")
                self.assertEqual(summary["peak_tension_N"], 40)
                with (folder / "tension.csv").open() as stream:
                    rows = list(csv.DictReader(stream))
                self.assertEqual([float(row["peak_tension_N"]) for row in rows], [0, 40, 40, 40, 40])
                self.assertEqual(summary["peak_time_s"], float(rows[1]["elapsed_s"]))
                self.assertEqual({p.name for p in folder.iterdir()}, {"summary.json", "tension.csv", "tension.png"})
                with Image.open(folder / "tension.png") as chart:
                    self.assertEqual(chart.format, "PNG")
                    chart.verify()

    async def test_interruption_keeps_partial_samples(self):
        async def interrupt(rig):
            rig.samples.append((0.1, 22, 22))
            raise asyncio.CancelledError

        with tempfile.TemporaryDirectory() as root, patch("test_pull_force.operate", interrupt), \
                patch("test_pull_force.build_config", return_value=ForceRigConfig()):
            with self.assertRaises(asyncio.CancelledError):
                await run(SimpleNamespace(results_dir=Path(root)))
            summary = next(Path(root).glob("*/summary.json"))
            self.assertEqual(json.loads(summary.read_text())["outcome"], "Interrupted")
            with Image.open(summary.with_name("tension.png")) as chart:
                chart.verify()
