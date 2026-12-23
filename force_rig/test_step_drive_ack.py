import unittest

from step_drive_control import Packet, StepDirection, StepDriveCommand, StepDriveControl


def frame(direction):
    return Packet(memoryview(StepDriveCommand(direction).to_payload())).compile()


class StreamingPort:
    is_open = True

    def __init__(self):
        self.driver = frame(StepDirection.STOP) * 300
        self.upstream = bytearray(frame(StepDirection.UP) * 24000)
        self.respond = True

    def reset_input_buffer(self):
        self.driver = b""

    def read_all(self):
        data = self.driver + self.upstream[:4095]
        self.driver = b""
        del self.upstream[:4095]
        return data

    def write(self, data):
        if self.respond:
            self.upstream.extend(data)


class StepDriveAckTests(unittest.IsolatedAsyncioTestCase):
    async def test_long_move_backlog(self):
        port = StreamingPort()
        drive = StepDriveControl(port)
        await drive.send(StepDriveCommand(StepDirection.STOP), timeout_s=2)
        self.assertFalse(port.upstream)

    async def test_old_stop_cannot_acknowledge_failed_stop(self):
        port = StreamingPort()
        port.respond = False
        drive = StepDriveControl(port)
        drive._backlog = frame(StepDirection.STOP)
        with self.assertRaises(TimeoutError):
            await drive.send(StepDriveCommand(StepDirection.STOP), timeout_s=0.1)
