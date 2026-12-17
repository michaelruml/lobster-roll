#!/bin/zsh
# Double-click this file in Finder to start a simulated Robolobster on TCP port 5555, with its
# Simulator window (film, faults, readouts) and its control port on 5556 (docs/SIMULATOR.md).
# Close the window, or press Ctrl-C here, to stop it.
cd "$(dirname "$0")" || exit 1
echo "Simulated Robolobster at socket://localhost:5555. Start Lobster Roll with:"
echo "  .venv/bin/python -m lobster_roll --device socket://localhost:5555"
exec .venv/bin/python -m lobster_roll.sim --gui --tcp 5555
