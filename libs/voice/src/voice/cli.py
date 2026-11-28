import argparse
import asyncio
import logging
from pathlib import Path

from voice import VoiceSessionConfig, VoiceSessionFactory


async def _run(config_path: Path | None) -> None:
    if (
        config_path is not None
        or Path("voice.yml").exists()
        or Path("voice.yaml").exists()
    ):
        config = VoiceSessionConfig.from_yaml(config_path or Path("voice.yml"))
    else:
        config = VoiceSessionConfig()
    factory = VoiceSessionFactory(config)
    session = await factory.create()
    async with session:
        await session.run()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Speak with Hermes using Deepgram and Cara's audio devices."
    )
    parser.add_argument("--config", type=Path, help="path to voice.yml")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(_run(args.config))
    except KeyboardInterrupt:
        pass
    except FileNotFoundError as error:
        parser.exit(1, f"Could not open the configured file or executable: {error}\n")
