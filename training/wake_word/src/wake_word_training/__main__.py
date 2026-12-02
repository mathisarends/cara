import argparse
import logging
import os
from pathlib import Path

from wake_word_training.config import PROJECT_DIR, load_recipe


def _default_workers() -> int:
    return max(1, (os.cpu_count() or 2) - 2)


def main() -> None:
    parser = argparse.ArgumentParser(prog="wake-word-training")
    parser.add_argument(
        "--recipe", type=Path, default=PROJECT_DIR / "hey_cara.yaml", help="Training recipe"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("download", help="Fetch voices, impulse responses, negative features")
    for name, help_text in (
        ("synthesize", "Generate TTS clips"),
        ("features", "Augment clips and compute embeddings"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--workers", type=int, default=_default_workers())
    commands.add_parser("train", help="Train the classifier and export ONNX")

    record = commands.add_parser("record", help="Record your own audio")
    record.add_argument("kind", choices=("positive", "negative", "background"))
    record.add_argument("--takes", type=int, default=50, help="Wake-word takes (positive)")
    record.add_argument("--minutes", type=float, default=5, help="Length (negative/background)")
    record.add_argument("--device", help="Input device index or name (see 'devices')")
    commands.add_parser("devices", help="List audio devices")

    listen = commands.add_parser("listen", help="Live microphone test")
    listen.add_argument("--model", type=Path)
    listen.add_argument("--threshold", type=float, default=0.5)
    listen.add_argument("--device")

    score = commands.add_parser("score", help="Peak score for wav files or folders")
    score.add_argument("paths", type=Path, nargs="+")
    score.add_argument("--model", type=Path)
    score.add_argument("--threshold", type=float, default=0.5)

    phrases = commands.add_parser("phrases", help="Fire rate per wake-word and near-miss phrase")
    phrases.add_argument("--model", type=Path)
    phrases.add_argument("--threshold", type=float, default=0.5)
    phrases.add_argument("--takes", type=int, default=8)

    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    recipe = load_recipe(args.recipe)
    default_model = recipe.workspace.runs / f"{recipe.name}.onnx"

    match args.command:
        case "download":
            from wake_word_training.download import download_all

            download_all(recipe)
        case "synthesize":
            from wake_word_training.synthesize import synthesize_all

            synthesize_all(recipe, workers=args.workers)
        case "features":
            from wake_word_training.features import build_features

            build_features(recipe, workers=args.workers)
        case "train":
            from wake_word_training.train import train

            train(recipe)
        case "record":
            from wake_word_training import record as recorder

            if args.kind == "positive":
                recorder.record_positive(recipe.workspace, args.takes, args.device)
            else:
                recorder.record_long(recipe.workspace, args.kind, args.minutes, args.device)
        case "devices":
            from wake_word_training.record import list_devices

            list_devices()
        case "listen":
            from wake_word_training.listen import listen as listen_live

            listen_live(args.model or default_model, args.threshold, args.device)
        case "score":
            from wake_word_training.listen import score_files

            score_files(args.model or default_model, args.paths, args.threshold)
        case "phrases":
            from wake_word_training.phrases import check_phrases

            check_phrases(recipe, args.model or default_model, args.threshold, args.takes)


if __name__ == "__main__":
    main()
