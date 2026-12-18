"""Entry point of the packaged Lobster Roll app (see packaging/build_lobster_roll.sh): the same launcher
as `python -m lobster_roll`, with its options (`--simulate`, `--device`, `--robolobster-sim`, ...)."""
from lobster_roll.__main__ import main

if __name__ == "__main__":
    main()
