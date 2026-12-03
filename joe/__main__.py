"""Lets JOE run as `python -m joe <command>`, which works where Windows blocks the joe.exe launcher."""
from .cli import main

raise SystemExit(main())
