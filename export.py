"""Run the exporter from a source checkout: python export.py [options]

This is the same as `python -m canvas_export` or the `canvas-export` command.
"""

from canvas_export.cli import main

if __name__ == "__main__":
    main()
