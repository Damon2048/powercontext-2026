"""Local seekdb server with a byte-transparent MySQL TCP-to-Unix transport.

All SQL, storage and ranking execute in the genuine seekdb runtime. This relay
only exposes the binding's Unix socket to the JavaScript SDK's server mode.
"""
import asyncio
import os
import signal
from pathlib import Path

import pylibseekdb


async def main():
    path = Path(os.environ.get("SEEKDB_DATA_DIR", Path(__file__).resolve().parents[1] / ".work/store"))
    path.mkdir(parents=True, exist_ok=True)
    instance = pylibseekdb.open(str(path / "seekdb"))
    try:
        options = instance.connection_options()
        socket = options["unix_socket"]

        async def forward(reader, writer):
            try:
                while data := await reader.read(65536):
                    writer.write(data)
                    await writer.drain()
            finally:
                writer.close()

        async def connect(reader, writer):
            upstream_reader, upstream_writer = await asyncio.open_unix_connection(socket)
            await asyncio.gather(forward(reader, upstream_writer), forward(upstream_reader, writer))

        server = await asyncio.start_server(connect, "127.0.0.1", int(os.environ.get("SEEKDB_PORT", "2889")))
        stopped = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stopped.set)
        print("Real seekdb ready on loopback MySQL port " + os.environ.get("SEEKDB_PORT", "2889"), flush=True)
        async with server:
            await stopped.wait()
    finally:
        instance.close()


asyncio.run(main())
