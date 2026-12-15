"""Docker Desktop probe only. Forward one test endpoint on the private network."""

import asyncio
import sys


async def copy(reader, writer):
    try:
        while chunk := await reader.read(65536):
            writer.write(chunk)
            await writer.drain()
    finally:
        writer.close()


async def relay(reader, writer):
    try:
        source, target = await asyncio.open_connection(sys.argv[1], 8000)
        await asyncio.gather(copy(reader, target), copy(source, writer))
    finally:
        writer.close()


async def main():
    server = await asyncio.start_server(relay, "0.0.0.0", 8090)
    async with server:
        await server.serve_forever()


asyncio.run(main())
