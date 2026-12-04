import sys

from .composition import run_agent, run_chat

if __name__ == "__main__":
    # python -m cara chat [options] talks in the terminal; otherwise Cara listens.
    if sys.argv[1:2] == ["chat"]:
        run_chat(sys.argv[2:])
    else:
        run_agent()
