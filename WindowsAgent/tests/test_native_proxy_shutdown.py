"""The owned byte proxy must exit even when stdout is backpressured."""
import asyncio
import contextlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from native_bridge.proxy_transport import ProxyWebSocket


class ProxyShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdout_flood_and_ignored_terminate_do_not_block_kill_or_shutdown(self):
        code = (
            "import os,signal,time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "os.write(2,b'synthetic-ready\\n')\n"
            "payload=b'x'*65536\n"
            "for _ in range(64): os.write(1,payload)\n"
            "time.sleep(60)\n"
        )
        process = await asyncio.create_subprocess_exec(sys.executable, '-u', '-c', code,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        socket = ProxyWebSocket(process)
        try:
            self.assertEqual(await asyncio.wait_for(process.stderr.readline(), 2), b'synthetic-ready\n')
            # No protocol reader consumes stdout: the child fills the pipe before close.
            await asyncio.sleep(.05)
            await asyncio.wait_for(socket.close(), 4.5)
            self.assertIsNotNone(process.returncode)
            self.assertTrue(socket._closed)
        finally:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
            transport = getattr(process, '_transport', None)
            if transport:
                transport.close()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), 1)
            if not socket._opened.done():
                socket._opened.cancel()
            elif not socket._opened.cancelled():
                socket._opened.exception()


if __name__ == '__main__':
    unittest.main()
