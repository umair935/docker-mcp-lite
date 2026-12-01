import sys

from . import __version__
from .server import Server


def main() -> None:
    if "--version" in sys.argv:
        print(__version__)
        return
    try:
        Server().serve()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
