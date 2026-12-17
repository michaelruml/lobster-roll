#!/bin/zsh
# Double-click this file in Finder to launch Lobster Roll on the simulated Robolobster and camera:
# no hardware. Simulator › Show Simulator… loads film and injects faults (docs/SIMULATOR.md).
# MallocSpaceEfficient: macOS gives freed picture memory back at once (see main() in dumbconvert/app.py)
unset LOBSTER_ROLL_DEVICE           # a device address would win over the in-process simulator
cd "$(dirname "$0")" && LOBSTER_ROLL_SIMULATE=1 MallocSpaceEfficient=1 .venv/bin/python -m lobster_roll
