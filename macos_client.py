import sys

from bridge.gui import main


if __name__ == '__main__':
    if sys.platform != 'darwin' and '--demo' not in sys.argv:
        raise SystemExit('This entry point requires macOS.')
    main()
