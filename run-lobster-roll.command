#!/bin/zsh
# Double-click this file in Finder to launch Lobster Roll.
# MallocSpaceEfficient: macOS gives freed picture memory back at once (see main() in dumbconvert/app.py)
cd "$(dirname "$0")" && MallocSpaceEfficient=1 .venv/bin/python -m lobster_roll
