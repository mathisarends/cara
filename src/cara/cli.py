import argparse
import asyncio
import logging
from pathlib import Path

from harnessed.kernel import PluginBase

from cara.agent import CaraAgent
from cara.config import CaraConfig
from cara.plugins.clock import Clock
from cara.plugins.memory import memory_plugins
from cara.plugins.text import Terminal
from cara.plugins.weather import Weather
from cara.plugins.web_search import WebSearch


async def _run(config_path: Path | None, interface: str | None) -> None:
    config = CaraConfig.load(config_path)
    plugins: list[PluginBase]
    if (interface or config.interface) == "text":
        plugins = [Terminal()]
    else:
        from cara.profiles import voice_plugins

        plugins = voice_plugins(config)
    web_search = WebSearch()
    weather = Weather()
    clock = Clock()
    memory_directory = Path.home() / ".cara" / "memory"
    workspace, memory = memory_plugins(memory_directory)
    plugins.extend((web_search, weather, clock, workspace, memory))
    agent = CaraAgent(config.model, plugins=plugins)
    await agent.run()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run Cara with the configured model and channel plugins."
    )
    parser.add_argument("--config", type=Path, help="path to cara.yml")
    parser.add_argument("--interface", choices=("text", "voice"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(_run(args.config, args.interface))
    except KeyboardInterrupt:
        pass
    except FileNotFoundError as error:
        parser.exit(1, f"Could not open the configured file: {error}\n")
