import asyncio

from backend.engine import CrawlerGateway
from backend.runtime import ProcessManager, RuntimeResolver


def test_real_mediacrawler_help_through_gateway():
    async def scenario():
        manager = ProcessManager()
        handle = await CrawlerGateway(manager, RuntimeResolver()).start_help()
        result = await manager.wait(handle)
        output = "\n".join(line.text for line in handle.logs)

        assert result.success
        assert "Usage" in output

    asyncio.run(scenario())
